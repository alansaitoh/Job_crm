#!/usr/bin/env python3
"""Turn job descriptions into structured CRM fields with an LLM, behind a code guard.

    python3 jd_extract.py --top 20                 # 20 best-scored job-scout postings
    python3 jd_extract.py --file jd/x.txt --company Acme --title "RevOps Lead"
    python3 jd_extract.py --top 5 --model haiku --force

How it works

* The prompt is a versioned Agent Skill (skills/jd-extract/SKILL.md) plus the
  decision rules (criteria.md). The output contract is schema.json.
* The model runs through Claude Code in headless mode (`claude -p`), on the
  Claude subscription that is already logged in. No API key is stored anywhere.
  `--json-schema` makes Claude Code return structured output; `--tools ""`
  removes every tool, so the model can only read the JD and answer.
* jd_checks.check() is the online guard: schema, salary grounded in the text,
  evidence quotes verbatim, internal consistency, and the pay rule in code.
  On failure the errors go back to the model once ("fix these"). A second
  failure is saved with ok=false and sf_load_extractions.py will not write it.
* Every result is saved to extractions/<posting id>.json with the model, skill
  version, cost, latency and both attempts, so any CRM value can be traced back
  to the exact prompt version and model that produced it.

Standard library only (macOS system Python 3.9 is fine).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import jd_checks  # noqa: E402

SKILL_DIR = HERE / "skills" / "jd-extract"
OUT_DIR = HERE / "extractions"
JOBS_JSON = pathlib.Path.home() / "job-scout" / "company_master" / "data" / "jobs_current.json"
JD_MAX = 8000
DEFAULT_MODEL = "haiku"  # chosen by eval: see evals/jd-extract/RESULTS.md


# --------------------------------------------------------------- the skill

def load_skill():
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    front, body = (m.group(1), m.group(2)) if m else ("", text)
    version = (re.search(r"^version:\s*(\S+)", front, re.M) or [None, "0"])[1]
    criteria = (SKILL_DIR / "criteria.md").read_text(encoding="utf-8")
    schema = (SKILL_DIR / "schema.json").read_text(encoding="utf-8")
    system = body.strip() + "\n\n# CRITERIA\n\n" + criteria.strip()
    digest = hashlib.sha1((system + schema).encode("utf-8")).hexdigest()[:10]
    return {"version": version, "system": system, "schema": schema,
            "schema_compact": json.dumps(json.loads(schema), separators=(",", ":")),
            "prompt_hash": digest}


def user_message(job, feedback=None):
    lines = ["JOB",
             "company: %s" % job.get("company", ""),
             "title: %s" % job.get("title", ""),
             "location: %s" % job.get("location", ""),
             "salary_field: %s" % (job.get("salary") or ""),
             "", "JD", job.get("jd", "")[:JD_MAX]]
    if feedback:
        lines += ["", "YOUR PREVIOUS ANSWER", json.dumps(feedback["previous"], ensure_ascii=False),
                  "", "IT FAILED THESE CHECKS. Return a corrected JSON object.",
                  *("- " + e for e in feedback["errors"])]
    return "\n".join(lines)


# --------------------------------------------------------------- the runner

def find_claude():
    for c in (os.environ.get("CLAUDE_BIN"), shutil.which("claude"),
              str(pathlib.Path.home() / ".claude/local/claude"),
              str(pathlib.Path.home() / ".local/bin/claude"),
              "/opt/homebrew/bin/claude", "/usr/local/bin/claude"):
        if c and pathlib.Path(c).exists():
            return c
    sys.exit("claude command not found. Install Claude Code and log in once with `claude`.")


class ClaudeRunner(object):
    """One headless Claude Code call per JD. Uses the logged-in subscription."""

    def __init__(self, model=DEFAULT_MODEL, timeout=240):
        self.bin = find_claude()
        self.model = model
        self.timeout = timeout
        self.json_schema_ok = True
        self.workdir = tempfile.mkdtemp(prefix="jd-extract-")  # empty cwd: no CLAUDE.md, no .mcp.json

    def call(self, system, user, schema_compact):
        sys_file = pathlib.Path(self.workdir) / (
            "system-%s.md" % hashlib.sha1(system.encode("utf-8")).hexdigest()[:10])
        if not sys_file.exists():  # threads share it; write once, atomically
            tmp = sys_file.with_suffix(".tmp%d" % threading.get_ident())
            tmp.write_text(system, encoding="utf-8")
            tmp.replace(sys_file)
        cmd = [self.bin, "-p", "Extract the job posting given on stdin. Follow the system prompt.",
               "--output-format", "json", "--model", self.model,
               "--system-prompt-file", str(sys_file),
               "--tools", "", "--strict-mcp-config", "--no-session-persistence",
               "--max-turns", "3"]
        if self.json_schema_ok:
            cmd += ["--json-schema", schema_compact]
        t0 = time.time()
        try:
            r = subprocess.run(cmd, input=user, capture_output=True, text=True,
                               timeout=self.timeout, cwd=self.workdir)
        except subprocess.TimeoutExpired:
            return None, {"error": "timeout after %ss" % self.timeout}
        wall = round(time.time() - t0, 2)
        if r.returncode != 0 and "json-schema" in (r.stderr or "") and self.json_schema_ok:
            # Older Claude Code without --json-schema: fall back to parsing text.
            self.json_schema_ok = False
            return self.call(system, user, schema_compact)
        try:
            env = json.loads(r.stdout)
        except ValueError:
            return None, {"error": "non-JSON reply (exit %s): %s" % (r.returncode, (r.stderr or r.stdout)[:300]),
                          "wall_s": wall}
        meta = {"wall_s": wall, "duration_ms": env.get("duration_ms"),
                "cost_usd": env.get("total_cost_usd"),
                "input_tokens": (env.get("usage") or {}).get("input_tokens"),
                "output_tokens": (env.get("usage") or {}).get("output_tokens"),
                "models": list((env.get("modelUsage") or {}).keys()),
                "is_error": env.get("is_error")}
        out = env.get("structured_output")
        if out is None:
            m = re.search(r"\{.*\}", env.get("result") or "", re.S)
            if m:
                try:
                    out = json.loads(m.group(0))
                except ValueError:
                    out = None
        if out is None:
            meta["error"] = "no structured output: %s" % (env.get("result") or "")[:300]
        return out, meta


AUTH_ERRORS = ("authenticate", "oauth", "not logged in", "login", "api key")


def preflight(runner):
    """One tiny real call before the batch. A logged-out Claude Code would
    otherwise fail every job one by one and write a file of errors."""
    out, meta = runner.call("Reply with JSON only.", "ping",
                            '{"type":"object","properties":{"ok":{"type":"boolean"}},"required":["ok"]}')
    if out is None:
        err = meta.get("error", "")
        if any(k in err.lower() for k in AUTH_ERRORS):
            sys.exit("Claude Code is not logged in (%s).\nRun `claude`, type /login, then rerun." % err[:160])
        sys.exit("Claude Code preflight failed: %s" % err[:300])


def extract(job, runner, skill, retries=1):
    """Extract one job. Returns a record with output, guard result and both attempts."""
    attempts = []
    feedback = None
    out, guard = None, {"ok": False, "errors": ["not run"], "warnings": []}
    for n in range(retries + 1):
        out, meta = runner.call(skill["system"], user_message(job, feedback), skill["schema_compact"])
        if out is None:
            guard = {"ok": False, "errors": [meta.get("error", "no output")], "warnings": []}
        else:
            guard = jd_checks.check(out, job.get("jd", "")[:JD_MAX], job.get("salary") or "",
                                   job.get("title") or "")
        attempts.append({"n": n + 1, "meta": meta, "guard": guard, "output": out})
        if guard["ok"] or out is None:
            break
        feedback = {"previous": out, "errors": guard["errors"]}
    return {
        "ext_id": job["ext_id"],
        "company": job.get("company"), "title": job.get("title"),
        "location": job.get("location"), "url": job.get("url"),
        "salary_field": job.get("salary") or "",
        "jd_chars": len(job.get("jd", "")),
        "model": runner.model, "skill_version": skill["version"],
        "prompt_hash": skill["prompt_hash"],
        "extracted_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ok": guard["ok"], "guard": guard, "output": out,
        "attempts": attempts,
        "cost_usd": round(sum((a["meta"].get("cost_usd") or 0) for a in attempts), 5),
        "latency_s": round(sum((a["meta"].get("wall_s") or 0) for a in attempts), 2),
    }


# --------------------------------------------------------------- inputs

def posting_id(url, fallback):
    seed = (url or "").strip() or ("manual:" + fallback)
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()  # same rule as sf_load_postings.py


def jobs_from_scout(path, min_score, top):
    jobs = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    jobs = [j for j in jobs if len(j.get("description") or "") >= 400
            and (j.get("score") or 0) >= min_score]
    jobs.sort(key=lambda j: -(j.get("score") or 0))
    out = []
    for j in jobs[:top] if top else jobs:
        out.append({"ext_id": posting_id(j.get("url"), ""), "company": j.get("company"),
                    "title": j.get("title"), "location": j.get("location"), "url": j.get("url"),
                    "salary": j.get("salary") or "", "jd": j.get("description") or ""})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--jobs", default=str(JOBS_JSON), help="job-scout jobs_current.json")
    ap.add_argument("--top", type=int, default=20, help="best-scored N postings (0 = all)")
    ap.add_argument("--min-score", type=int, default=55)
    ap.add_argument("--file", help="extract one JD from a text file instead")
    ap.add_argument("--company"); ap.add_argument("--title"); ap.add_argument("--location", default="")
    ap.add_argument("--url", default="")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="sonnet, haiku, opus or a full model name")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--force", action="store_true", help="re-extract even if a result exists")
    ap.add_argument("--out", default=str(OUT_DIR))
    args = ap.parse_args()

    skill = load_skill()
    if args.file:
        if not (args.company and args.title):
            sys.exit("--file needs --company and --title")
        jd = pathlib.Path(args.file).read_text(encoding="utf-8")
        jobs = [{"ext_id": posting_id(args.url, pathlib.Path(args.file).stem), "company": args.company,
                 "title": args.title, "location": args.location, "url": args.url, "salary": "", "jd": jd}]
    else:
        jobs = jobs_from_scout(args.jobs, args.min_score, args.top)

    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    todo = []
    for j in jobs:
        p = out_dir / ("%s.json" % j["ext_id"])
        if p.exists() and not args.force:
            prev = json.loads(p.read_text(encoding="utf-8"))
            if (prev.get("ok") and prev.get("prompt_hash") == skill["prompt_hash"]
                    and prev.get("model") == args.model):
                continue  # passed before with the same prompt and model: nothing would change
        todo.append(j)

    print("jd-extract v%s (prompt %s), model %s: %d to extract, %d already current"
          % (skill["version"], skill["prompt_hash"], args.model, len(todo), len(jobs) - len(todo)))
    runner = ClaudeRunner(args.model)
    preflight(runner)
    ok = bad = 0
    cost = 0.0
    with cf.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(extract, j, runner, skill): j for j in todo}
        for f in cf.as_completed(futs):
            rec = f.result()
            (out_dir / ("%s.json" % rec["ext_id"])).write_text(
                json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            cost += rec["cost_usd"]
            o = rec["output"] or {}
            tag = "OK " if rec["ok"] else "BLOCKED"
            ok += rec["ok"]; bad += (not rec["ok"])
            print("  %s %-22s %-48s %s %s (try %d, %.0fs)" % (
                tag, (rec["company"] or "")[:22], (rec["title"] or "")[:48],
                o.get("decision", "-"), o.get("fit_score", "-"), len(rec["attempts"]), rec["latency_s"]))
            if not rec["ok"]:
                for e in rec["guard"]["errors"][:3]:
                    print("       guard: %s" % e)
    print("done: %d passed the guard, %d blocked, est. cost $%.3f (subscription, not billed per call)"
          % (ok, bad, cost))
    print("next: python3 sf_load_extractions.py   (writes guarded results to Salesforce)")


if __name__ == "__main__":
    main()
