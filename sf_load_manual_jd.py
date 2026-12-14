#!/usr/bin/env python3
"""Add a job posting by hand, with its JD text and the extracted fields.

Why this exists: not every posting arrives through job-scout. Some come from a
recruiter, a referral, or a company whose ATS the collector cannot read - which
is exactly the case for Multiverse, whose master row points at the wrong ATS
slug. Those postings still belong in the CRM, with the same shape as the
collected ones, so a report does not quietly exclude them.

The extracted fields (core function, role scope, work model, fit) are filled in
the JSON by hand for now. When the LLM extraction is automated it writes the
same fields, so nothing downstream changes.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import pathlib
import socket
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from sf_load_postings import (Api, clip, drop_nulls, ext_company,  # noqa: E402
                              org_credentials)

HERE = pathlib.Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    ap.add_argument("--file", default=str(HERE / "manual_postings.json"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    recs = json.loads(pathlib.Path(args.file).read_text(encoding="utf-8"))
    started = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    run_id = "manual-jd-%s-%s" % (started.strftime("%Y%m%dT%H%M%SZ"),
                                  socket.gethostname().split(".")[0])
    today = datetime.date.today().isoformat()

    for r in recs:
        jd_path = HERE / r["jd_file"]
        if not jd_path.exists():
            sys.exit("JD file not found: %s" % jd_path)
        r["_jd_text"] = jd_path.read_text(encoding="utf-8")

    print("手動求人: %d 件" % len(recs))
    for r in recs:
        print("  %s - %s  (JD %d 文字)" % (r["company"], r["title"], len(r["_jd_text"])))

    if args.dry_run:
        print("[dry-run] 何も送信していません")
        return

    base, token = org_credentials(args.org)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))

    accounts = []
    for r in recs:
        key = ext_company(r["company"])
        if key not in [a["Company_External_Id__c"] for a in accounts]:
            accounts.append({"attributes": {"type": "Account"},
                             "Company_External_Id__c": key,
                             "Name": clip(r["company"], 255)})
    a_ok, a_err = api.upsert("Account", "Company_External_Id__c", accounts)
    print("企業 upsert: 成功 %d / 失敗 %d" % (a_ok, len(a_err)))

    keys = [a["Company_External_Id__c"] for a in accounts]
    in_list = ", ".join("'" + k.replace("'", "\\'") + "'" for k in keys)
    id_by_key = {rec["Company_External_Id__c"]: rec["Id"] for rec in api.query(
        "SELECT Id, Company_External_Id__c FROM Account "
        "WHERE Company_External_Id__c IN (%s)" % in_list)}

    rows = []
    for r in recs:
        url = (r.get("job_url") or "").strip()
        # No URL yet for a hand-entered posting, so the external id is derived
        # from a stable string instead. Same hashing rule, different input.
        seed = url or ("manual:" + r["ext_id"])
        rows.append(drop_nulls({
            "attributes": {"type": "Job_Posting__c"},
            "Posting_External_Id__c": hashlib.sha1(seed.encode("utf-8")).hexdigest(),
            "Account__c": id_by_key.get(ext_company(r["company"])),
            "Title__c": clip(r["title"], 255),
            "Location__c": clip(r.get("location"), 255),
            "Job_URL__c": clip(url, 255) or None,
            "Source__c": clip(r.get("source") or "manual", 60),
            "Status__c": r.get("status") or "Open",
            "Decision__c": r.get("decision") or "Undecided",
            "First_Seen__c": r.get("first_seen") or today,
            "Last_Seen__c": today,
            # A hand-entered posting has no rule-based run behind it. Leaving Score__c
            # null hides the record from every score-sorted list view, so the JSON
            # supplies a value and Score_Reasons__c records that it is not rule-derived.
            "Score__c": r.get("score"),
            "Score_Reasons__c": clip(r.get("score_reasons"), 4000),
            "Salary_Text__c": clip(r.get("salary_text"), 255),
            "Salary_Min__c": r.get("salary_min"),
            "Salary_Max__c": r.get("salary_max"),
            "Salary_Currency__c": r.get("salary_currency"),
            "JD_Text__c": clip(r["_jd_text"], 131072),
            "Core_Function__c": r.get("core_function"),
            "Seniority__c": r.get("seniority"),
            "Work_Model__c": r.get("work_model"),
            "Primary_City__c": clip(r.get("primary_city"), 80),
            "Office_Days__c": r.get("office_days"),
            "People_Mgmt_Required__c": r.get("people_mgmt_required"),
            "Role_Scope__c": clip(r.get("role_scope"), 2000),
            "Fit_Score_LLM__c": r.get("fit_score_llm"),
            "Total_Score_Override__c": r.get("total_score_override"),
            "Total_Score_Override_Reason__c": clip(r.get("total_score_override_reason"), 255),
            "Fit_Notes__c": clip(r.get("fit_notes"), 4000),
            "Extraction_Model__c": r.get("extraction_model") or "manual (claude-opus-5)",
            "Extracted_At__c": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }))

    p_ok, p_err = api.upsert("Job_Posting__c", "Posting_External_Id__c", rows)
    print("求人 upsert: 成功 %d / 失敗 %d" % (p_ok, len(p_err)))
    for e in p_err[:5]:
        print("   ", e)

    # ---- link the posting to the application it belongs to
    linked = 0
    link_rows = []
    for r, row in zip(recs, rows):
        app_ext = (r.get("link_to_application") or "").strip()
        if not app_ext:
            continue
        found = api.query(
            "SELECT Id FROM Job_Posting__c WHERE Posting_External_Id__c = '%s'"
            % row["Posting_External_Id__c"])
        if not found:
            continue
        link_rows.append({"attributes": {"type": "Opportunity"},
                          "Application_External_Id__c": app_ext,
                          "Job_Posting__c": found[0]["Id"]})
    if link_rows:
        linked, l_err = api.upsert("Opportunity", "Application_External_Id__c", link_rows)
        print("応募への紐付け: 成功 %d / 失敗 %d" % (linked, len(l_err)))
        for e in l_err[:5]:
            print("   ", e)

    finished = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [drop_nulls({
        "attributes": {"type": "Pipeline_Run__c"},
        "Run_External_Id__c": run_id,
        "Loader__c": "manual-jd",
        "Started_At__c": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Finished_At__c": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Duration_Seconds__c": round((finished - started).total_seconds(), 1),
        "Records_Processed__c": len(recs),
        "Records_Upserted__c": p_ok,
        "Records_Failed__c": len(p_err),
        "Api_Calls_Used__c": api.calls,
        "Api_Calls_Remaining__c": api.limits()[1],
        "Status__c": "Success" if not p_err else "Partial",
        "Model_Version__c": "manual (claude-opus-5)",
    })])

    print()
    print("完了。API呼び出し %d 回 / 残り %s" % (api.calls, api.limits()[1]))


if __name__ == "__main__":
    main()
