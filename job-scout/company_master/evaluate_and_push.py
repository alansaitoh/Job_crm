#!/usr/bin/env python3
"""
Evaluate roles with Claude Code and push them to the n8n Job Pipeline.

Reads data/jobs_current.json (written by fetch_jobs.py) and:
  1. Evaluates the highest rule-scored roles with Claude Code in headless mode
     (role fit, compensation likelihood, reasons)
  2. Researches companies not yet profiled with Claude Code + web search
     (market standing & growth, AI-nativeness)
  3. Sends roles, evaluations and company profiles to the n8n Ingest webhook
Results are cached in data/evals.json and data/company_profiles.json, so nothing is evaluated twice.

Usage:
  python3 evaluate_and_push.py              # normal run
  python3 evaluate_and_push.py --dry-run    # no Claude Code calls; show the payload only
  python3 evaluate_and_push.py --limit 3    # evaluate only a few roles
Requires "n8n_ingest_url" in config.json.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
JOBS_JSON = DATA / "jobs_current.json"
EVALS_JSON = DATA / "evals.json"
PROFILES_JSON = DATA / "company_profiles.json"
PROFILE_TXT = BASE / "candidate_profile.txt"
CONFIG = BASE / "config.json"

DEFAULT_PROFILE = """- About 10 years in GTM planning, revenue operations and quantitative analytics at global B2B SaaS
  (currently GTM Planning Manager at a well-known collaboration SaaS; previously regional RevOps lead and GTM planning lead).
- Core strengths: quota, capacity, territory and headcount planning; forecasting (owns a global analytical forecast);
  opportunity/account scoring; financial and scenario modelling; AI-native analytics tooling (Claude, Cursor, Snowflake, SQL, Python).
- Background in a stock exchange (quantitative risk) and a financial engineering degree. Bilingual English/Japanese.
- No people-management experience.
- Wants: individual-contributor roles where quantitative output drives decisions; based in London (or UK remote) or a
  major European hub (e.g. Berlin, Amsterdam, Stockholm, Copenhagen, Dublin, Paris) - all of these locations are equally acceptable,
  so do not adjust the fit score for location; Europe-headquartered companies preferred;
  interested in GTM Finance / Strategic Finance / RevOps / GTM Strategy & Ops / GTM & revenue analytics.
- Avoids: roles that require managing a team, engineering-heavy roles (production code), enablement/training, CRM administration,
  quota-carrying sales roles, junior analyst levels, narrative-heavy chief-of-staff style roles."""

JOB_PROMPT = """You are evaluating one job posting for one specific candidate. Read the posting carefully and judge the fit.

CANDIDATE:
{profile}

JOB:
Company: {company} (valuation / market cap ~${valuation}B, region: {region})
Title: {title}
Location: {location}
Description:
{description}

Respond with ONLY one JSON object, no other text:
{{"fit": <0-100 role fit>, "fit_reason": "<why, max 60 words>",
  "mgmt_required": <true|false>, "engineering_heavy": <true|false>,
  "level": "<junior|mid|senior|lead|director>", "summary": "<one-sentence verdict, max 30 words>"}}
Do not score or comment on salary or compensation anywhere (PATCH36).
Write the reason fields in {lang}."""

COMPANY_PROMPT = """Research the company "{company}" (listed/valued at about ${valuation}B, region: {region}) using web search.
Assess, as of today:
1. company_score (0-100): market standing and growth momentum — valuation level, recent funding or share-price trend,
   revenue/ARR growth, layoffs or other red flags.
2. ai_score (0-100): how AI-native the company is — AI at the core of the product and in internal operations.

Respond with ONLY one JSON object, no other text:
{{"company_score": <0-100>, "company_reason": "<key facts with dates, max 50 words>",
  "ai_score": <0-100>, "ai_reason": "<key facts, max 40 words>"}}
Write the reason fields in {lang}."""


def load_json(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def save_json(p: Path, data):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def job_id(j: dict) -> str:
    return f"{j.get('company', '')}|{j.get('title', '')}|{j.get('url', '')}".lower()[:250]


def company_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def find_claude(cfg: dict) -> str | None:
    cands = [cfg.get("claude_path"), shutil.which("claude"),
             str(Path.home() / ".claude/local/claude"), str(Path.home() / ".local/bin/claude"),
             "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
    for c in cands:
        if c and Path(c).exists():
            return c
    return None


def ask_claude(claude: str, prompt: str, web: bool = False, timeout: int = 300) -> dict | None:
    cmd = [claude, "-p", prompt, "--output-format", "json", "--max-turns", "10" if web else "2"]
    if web:
        cmd += ["--allowedTools", "WebSearch,WebFetch"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(BASE))
    except subprocess.TimeoutExpired:
        print("   [timeout]")
        return None
    if r.returncode != 0:
        print(f"   [claude error] {r.stderr.strip()[:200]}")
        return None
    try:
        text = json.loads(r.stdout).get("result", "")
    except ValueError:
        text = r.stdout
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        print(f"   [no JSON in reply] {text[:120]}")
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        print(f"   [bad JSON] {m.group(0)[:120]}")
        return None


def post(url: str, payload: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode() or "{}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--push-only", action="store_true", help="do not call Claude Code; push cached results only")
    args = ap.parse_args()

    cfg = load_json(CONFIG, {})
    url = cfg.get("n8n_ingest_url")
    if not url and not args.dry_run:
        sys.exit('[ERROR] "n8n_ingest_url" is missing in config.json')
    per_day = args.limit or int(cfg.get("eval_per_day", 15))
    research_per_day = args.limit or int(cfg.get("company_research_per_day", 10))
    min_score = int(cfg.get("eval_min_score", 55))
    lang = cfg.get("reason_language", "English")
    profile = PROFILE_TXT.read_text(encoding="utf-8") if PROFILE_TXT.exists() else DEFAULT_PROFILE

    if not JOBS_JSON.exists():
        sys.exit("[ERROR] data/jobs_current.json not found. Run fetch_jobs.py first")
    jobs = json.loads(JOBS_JSON.read_text(encoding="utf-8"))
    evals = load_json(EVALS_JSON, {})
    profiles = load_json(PROFILES_JSON, {})
    claude = None if (args.dry_run or args.push_only) else find_claude(cfg)
    if args.push_only:
        print("[push-only] Claude Code is not used; sending cached evaluations only")
    elif not claude and not args.dry_run:
        print("[WARN] Claude Code (claude command) not found - skipping evaluation, pushing roles only")

    # 1. Evaluate roles
    todo = sorted([j for j in jobs if job_id(j) not in evals and (j.get("score") or 0) >= min_score],
                  key=lambda j: -(j.get("score") or 0))[:per_day]
    print(f"Roles to evaluate: {len(todo)} (rule score >= {min_score}, not yet evaluated, max {per_day})")
    for i, j in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {j['company']} — {j['title']}")
        if not claude:
            continue
        res = ask_claude(claude, JOB_PROMPT.format(
            profile=profile, company=j["company"], valuation=j.get("valuation_usd_b"), region=j.get("region"),
            title=j["title"], location=j.get("location"), salary=j.get("salary") or "not stated",
            description=(j.get("description") or "Not available - judge from the title and company only.")[:8000],
            lang=lang))
        if res:
            res["evaluated_at"] = __import__("datetime").date.today().isoformat()
            evals[job_id(j)] = res
            save_json(EVALS_JSON, evals)
            print(f"   fit {res.get('fit')} — {res.get('summary', '')[:70]}")

    # 2. Research companies (companies of evaluated roles first, then by rule score)
    ranked = sorted(jobs, key=lambda j: -(j.get("score") or 0))
    need = []
    for j in todo + ranked:
        k = company_key(j["company"])
        if k and k not in profiles and j["company"] not in [n["company"] for n in need] and (j.get("score") or 0) >= min_score:
            need.append(j)
    need = need[:research_per_day]
    print(f"Companies to research: {len(need)}")
    for j in need:
        print(f" - {j['company']}")
        if not claude:
            continue
        res = ask_claude(claude, COMPANY_PROMPT.format(company=j["company"], valuation=j.get("valuation_usd_b"),
                                                       region=j.get("region"), lang=lang), web=True, timeout=600)
        if res:
            res.update(name=j["company"], region=j.get("region"), valuation_usd_b=j.get("valuation_usd_b"))
            profiles[company_key(j["company"])] = res
            save_json(PROFILES_JSON, profiles)
            print(f"   company {res.get('company_score')} / AI {res.get('ai_score')}")

    # 3. Push to n8n
    payload = {
        "jobs": [{"id": job_id(j), "company": j["company"], "title": j["title"], "url": j.get("url"),
                  "location": j.get("location"), "salary": j.get("salary"), "rule_score": j.get("score"),
                  "region": j.get("region"), "valuation_usd_b": j.get("valuation_usd_b"),
                  "source": j.get("source") or "auto", "eval": evals.get(job_id(j))} for j in jobs],
        "companies": [p for p in profiles.values() if p.get("name")],
    }
    print(f"Pushing {len(payload['jobs'])} roles and {len(payload['companies'])} company profiles")
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False)[:600])
        return
    res = post(url, payload)
    print(f"[OK] n8n: added {res.get('added')} / updated {res.get('updated')} / companies {res.get('companies')} / total roles {res.get('total_jobs')}")


if __name__ == "__main__":
    main()
