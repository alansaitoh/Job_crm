#!/usr/bin/env python3
"""Push job-scout's company research and job evaluations into Salesforce.

job-scout already produced two things that were never surfaced anywhere:

  company_profiles.json  company standing/growth and AI-nativeness per company,
                         each with the evidence behind the number
  evals.json             per-posting fit, management requirement and level

Without these, a list sorted by Score ranks a great role at a mediocre company
alongside a great role at a top one, because the rule-based score only knows
about the job text plus a small valuation bonus. Loading them splits the two
axes apart.

Everything is upserted on the same external ids as the other loaders, so this
can run repeatedly and after any re-research.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import pathlib
import socket
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from sf_load_postings import (Api, clip, drop_nulls, ext_company,  # noqa: E402
                              org_credentials)

SCOUT = pathlib.Path.home() / "job-scout" / "company_master" / "data"
PROFILES = SCOUT / "company_profiles.json"
EVALS = SCOUT / "evals.json"
MASTER = SCOUT / "companies_master.csv"
# Research done outside job-scout's own pass, kept in this repo so it is
# versioned with the CRM rather than buried in the pipeline's data directory.
# Entries here win on conflict, because they are the newer pass.
EXTRA = pathlib.Path(__file__).resolve().parent / "company_profiles_extra.json"

# Bands, not a continuous scale: the underlying research is not precise enough
# to distinguish 71 from 73, but it is precise enough to separate a tier.
TIERS = [(85, "Tier 1 - Top"), (70, "Tier 2 - Strong"), (55, "Tier 3 - Mid")]
AI_NATIVE_AT = 70

LEVELS = {
    "analyst": "Analyst", "junior": "Analyst",
    "mid": "Manager", "manager": "Manager",
    "senior": "Senior Manager", "senior manager": "Senior Manager",
    "lead": "Lead / Principal", "principal": "Lead / Principal", "staff": "Lead / Principal",
    "director": "Director", "head": "Director",
}


def tier(score):
    if score is None:
        return None
    for cut, label in TIERS:
        if score >= cut:
            return label
    return "Tier 4 - Low"


def resolve_name(key, prof, master_by_squashed):
    """profiles are keyed by a squashed slug ('wiseplc'); the Account is keyed by
    the display name lowercased ('wise plc'). Prefer the name the profile carries,
    fall back to matching the master."""
    name = (prof.get("name") or "").strip()
    if name:
        return name
    return master_by_squashed.get(key, key)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    for p in (PROFILES, EVALS):
        if not p.exists():
            sys.exit("not found: %s" % p)

    profiles = json.loads(PROFILES.read_text(encoding="utf-8"))
    updated_by_key = dict((k, datetime.date.fromtimestamp(PROFILES.stat().st_mtime).isoformat())
                          for k in profiles)
    if EXTRA.exists():
        extra = json.loads(EXTRA.read_text(encoding="utf-8"))
        extra_date = datetime.date.fromtimestamp(EXTRA.stat().st_mtime).isoformat()
        profiles.update(extra)
        for k in extra:
            updated_by_key[k] = extra_date
        print("追加調査: %d 社 (%s)" % (len(extra), extra_date))
    evals = json.loads(EVALS.read_text(encoding="utf-8"))

    master_by_squashed = {}
    if MASTER.exists():
        for r in csv.DictReader(open(MASTER, encoding="utf-8-sig")):
            n = (r.get("company") or "").strip()
            if n:
                master_by_squashed.setdefault(n.lower().replace(" ", ""), n)

    accounts = []
    for key, p in profiles.items():
        display = resolve_name(key, p, master_by_squashed)
        cs, ai = p.get("company_score"), p.get("ai_score")
        accounts.append(drop_nulls({
            "attributes": {"type": "Account"},
            "Company_External_Id__c": ext_company(display),
            "Name": clip(display, 255),
            "Company_Score__c": cs,
            "Company_Score_Reason__c": clip(p.get("company_reason"), 4000),
            "AI_Score__c": ai,
            "AI_Score_Reason__c": clip(p.get("ai_reason"), 4000),
            "Company_Tier__c": tier(cs),
            "AI_Native__c": (ai is not None and ai >= AI_NATIVE_AT),
            "Profile_Updated__c": updated_by_key.get(key),
        }))

    postings = []
    for key, e in evals.items():
        url = key.split("|")[-1].strip()
        if not url:
            continue
        mgmt = e.get("mgmt_required")
        notes = []
        if e.get("summary"):
            notes.append(e["summary"].strip())
        if e.get("fit_reason"):
            notes.append(e["fit_reason"].strip())
        if e.get("engineering_heavy"):
            notes.append("Flagged engineering-heavy.")
        postings.append(drop_nulls({
            "attributes": {"type": "Job_Posting__c"},
            "Posting_External_Id__c": hashlib.sha1(url.encode("utf-8")).hexdigest(),
            "Fit_Score_LLM__c": e.get("fit"),
            "Fit_Notes__c": clip("\n\n".join(notes), 4000),
            "People_Mgmt_Required__c": (None if mgmt is None else ("Yes" if mgmt else "No")),
            "Seniority__c": LEVELS.get(str(e.get("level") or "").strip().lower()),
            "Extraction_Model__c": "job-scout evaluate_and_push",
            "Extracted_At__c": (e.get("evaluated_at") or "").strip() or None,
        }))

    print("企業プロファイル: %d 社 / 求人評価: %d 件" % (len(accounts), len(postings)))

    if args.dry_run:
        for a in sorted(accounts, key=lambda x: -(x.get("Company_Score__c") or 0))[:10]:
            print("  %-24s 企業格 %-4s %-16s AI %-4s native=%s"
                  % (a["Name"][:24], a.get("Company_Score__c"), a.get("Company_Tier__c"),
                     a.get("AI_Score__c"), a.get("AI_Native__c")))
        print("[dry-run] 何も送信していません")
        return

    started = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    run_id = "profiles-%s-%s" % (started.strftime("%Y%m%dT%H%M%SZ"),
                                 socket.gethostname().split(".")[0])
    base, token = org_credentials(args.org)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))

    a_ok, a_err = api.upsert("Account", "Company_External_Id__c", accounts)
    print("企業 upsert: 成功 %d / 失敗 %d" % (a_ok, len(a_err)))
    for e in a_err[:5]:
        print("   ", e)

    # Only postings already in the org get updated. An eval for a posting that
    # has since closed has nothing to attach to, and inventing a stub row for it
    # would put dead jobs back in the live list views.
    ids = [p["Posting_External_Id__c"] for p in postings]
    existing = set()
    for i in range(0, len(ids), 100):
        in_list = ", ".join("'%s'" % x for x in ids[i:i + 100])
        for rec in api.query("SELECT Posting_External_Id__c FROM Job_Posting__c "
                             "WHERE Posting_External_Id__c IN (%s)" % in_list):
            existing.add(rec["Posting_External_Id__c"])
    live = [p for p in postings if p["Posting_External_Id__c"] in existing]
    print("求人評価のうち現在も掲載中: %d / %d" % (len(live), len(postings)))

    p_ok, p_err = (0, [])
    if live:
        p_ok, p_err = api.upsert("Job_Posting__c", "Posting_External_Id__c", live)
        print("求人 upsert: 成功 %d / 失敗 %d" % (p_ok, len(p_err)))
        for e in p_err[:5]:
            print("   ", e)

    finished = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [drop_nulls({
        "attributes": {"type": "Pipeline_Run__c"},
        "Run_External_Id__c": run_id,
        "Loader__c": "company-profiles",
        "Started_At__c": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Finished_At__c": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Duration_Seconds__c": round((finished - started).total_seconds(), 1),
        "Records_Processed__c": len(accounts) + len(postings),
        "Records_Upserted__c": a_ok + p_ok,
        "Records_Failed__c": len(a_err) + len(p_err),
        "Api_Calls_Used__c": api.calls,
        "Api_Calls_Remaining__c": api.limits()[1],
        "Status__c": "Success" if not (a_err or p_err) else "Partial",
        "Model_Version__c": "job-scout evaluate_and_push",
    })])

    print()
    print("完了。API呼び出し %d 回 / 残り %s" % (api.calls, api.limits()[1]))


if __name__ == "__main__":
    main()
