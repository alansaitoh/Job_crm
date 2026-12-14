#!/usr/bin/env python3
"""Seed Alan's real job applications into Salesforce as Opportunities.

Why Opportunity and not a custom object: a job search IS a pipeline. Stages,
probability, close dates, forecast categories, reports and the mobile app all
come free on the standard object. A custom Application__c would mean
rebuilding every one of those by hand.

The auth and HTTP layer is imported from sf_load_postings rather than copied,
so there is one place where token handling and retries live.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import pathlib
import socket
import sys

# Make the import work however the script is invoked.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from sf_load_postings import (Api, clip, drop_nulls, ext_company,  # noqa: E402
                              org_credentials)

HERE = pathlib.Path(__file__).resolve().parent
APPS_CSV = HERE / "applications.csv"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    ap.add_argument("--file", default=str(APPS_CSV))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    path = pathlib.Path(args.file)
    if not path.exists():
        sys.exit("not found: %s" % path)

    rows = [r for r in csv.DictReader(open(path, encoding="utf-8-sig"))
            if (r.get("ext_id") or "").strip()]
    started = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    run_id = "applications-%s-%s" % (started.strftime("%Y%m%dT%H%M%SZ"),
                                     socket.gethostname().split(".")[0])

    companies = []
    for r in rows:
        key = ext_company(r["company"])
        if key and key not in [c["Company_External_Id__c"] for c in companies]:
            companies.append({
                "attributes": {"type": "Account"},
                "Company_External_Id__c": key,
                "Name": clip(r["company"], 255),
            })

    print("応募: %d 件 / 企業: %d 社" % (len(rows), len(companies)))

    if args.dry_run:
        for r in rows[:5]:
            print("  [%-16s] %-16s %s" % (r["stage"], r["company"], r["role"][:60]))
        print("  ...")
        print("[dry-run] 何も送信していません")
        return

    base, token = org_credentials(args.org)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))
    api_max, _ = api.limits()

    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [{
        "attributes": {"type": "Pipeline_Run__c"},
        "Run_External_Id__c": run_id,
        "Loader__c": "applications",
        "Started_At__c": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Status__c": "Failed",
        "Records_Processed__c": len(rows),
    }])

    # Companies first. Most already exist from the postings loader; upsert by the
    # same external id so this adds the few that have no live posting instead of
    # creating a second Account for the same company.
    c_ok, c_err = api.upsert("Account", "Company_External_Id__c", companies)
    print("企業 upsert: 成功 %d / 失敗 %d" % (c_ok, len(c_err)))
    for e in c_err[:5]:
        print("   ", e)

    keys = [c["Company_External_Id__c"] for c in companies]
    id_by_key = {}
    for i in range(0, len(keys), 150):
        in_list = ", ".join("'" + k.replace("'", "\\'") + "'" for k in keys[i:i + 150])
        for rec in api.query("SELECT Id, Company_External_Id__c FROM Account "
                             "WHERE Company_External_Id__c IN (%s)" % in_list):
            id_by_key[rec["Company_External_Id__c"]] = rec["Id"]
    print("企業ID解決: %d / %d" % (len(id_by_key), len(keys)))

    opps, unmatched = [], 0
    for r in rows:
        aid = id_by_key.get(ext_company(r["company"]))
        if not aid:
            unmatched += 1
        notes = []
        if (r.get("contact") or "").strip():
            notes.append("Contact: " + r["contact"].strip())
        if (r.get("outcome") or "").strip():
            notes.append(r["outcome"].strip())
        opps.append(drop_nulls({
            "attributes": {"type": "Opportunity"},
            "Application_External_Id__c": r["ext_id"].strip(),
            "Name": clip("%s - %s" % (r["company"].strip(), r["role"].strip()), 120),
            "AccountId": aid,
            "StageName": r["stage"].strip(),
            "CloseDate": (r.get("close_date") or "").strip() or None,
            # Left blank for Preparing rows on purpose: nothing has been applied
            # to yet, so Stale__c must not start counting.
            "Applied_Date__c": (r.get("applied_date") or "").strip() or None,
            "Source_Channel__c": (r.get("source") or "").strip() or None,
            "Next_Action__c": clip(r.get("next_action"), 255),
            "Next_Action_Date__c": (r.get("next_action_date") or "").strip() or None,
            "Outcome_Reason__c": clip(r.get("outcome"), 255),
            "Description": clip(" | ".join(notes), 30000),
        }))

    o_ok, o_err = api.upsert("Opportunity", "Application_External_Id__c", opps)
    print("応募 upsert: 成功 %d / 失敗 %d / 企業未紐付け %d" % (o_ok, len(o_err), unmatched))
    for e in o_err[:8]:
        print("   ", e)

    finished = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    failed = len(c_err) + len(o_err)
    status = "Success" if failed == 0 else ("Partial" if o_ok else "Failed")
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [drop_nulls({
        "attributes": {"type": "Pipeline_Run__c"},
        "Run_External_Id__c": run_id,
        "Finished_At__c": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Duration_Seconds__c": round((finished - started).total_seconds(), 1),
        "Records_Processed__c": len(rows),
        "Records_Upserted__c": o_ok,
        "Records_Failed__c": failed,
        "Api_Calls_Used__c": api.calls,
        "Api_Calls_Remaining__c": api.limits()[1],
        "Status__c": status,
        "Error_Summary__c": clip("\n".join((c_err + o_err)[:10]), 4000),
    })])

    print()
    print("結果: %s" % status)
    print("API呼び出し: %d 回 / 残り %s / %s" % (api.calls, api.limits()[1], api_max))


if __name__ == "__main__":
    main()
