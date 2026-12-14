#!/usr/bin/env python3
"""Write guarded jd-extract results to Job_Posting__c.

    python3 sf_load_extractions.py --dry-run
    python3 sf_load_extractions.py

Rules
* Only results with ok=true (passed jd_checks) are written. Blocked results are
  counted in the run log and left for a human to look at.
* Updates existing postings only, matched on Posting_External_Id__c. A posting
  the collector never loaded is not created here.
* Decision__c is a human field and is never written. The model's Apply/Skip goes
  into Fit_Notes__c and Fit_Score_LLM__c, next to the rule score, so the two can
  disagree in a report instead of one silently overwriting the other.
* Extraction_Model__c records model + skill version + prompt hash, so every value
  in the CRM can be traced to the exact prompt that produced it.
* The Pipeline_Run__c row is written first as Failed and updated at the end,
  same as the other loaders.
"""
from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import socket
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from sf_load_postings import Api, clip, drop_nulls, org_credentials  # noqa: E402

SRC_DIR = HERE / "extractions"
JOBS_JSON = pathlib.Path.home() / "job-scout" / "company_master" / "data" / "jobs_current.json"
CURRENCIES = {"GBP", "EUR", "USD", "SEK", "DKK", "CHF", "Other"}


def fields_for(rec, jd_text):
    o = rec["output"]
    sal = o["salary"]
    notes = ["%s (fit %d)%s" % (o["decision"], o["fit_score"],
                                 "  -  " + ", ".join(o["skip_reasons"]) if o["skip_reasons"] else ""),
             "", o["fit_notes"]]
    if rec["guard"]["warnings"]:
        notes += ["", "Guard warnings: " + "; ".join(rec["guard"]["warnings"])]
    ev = o["evidence"]
    quotes = ["%s: \"%s\"" % (k, v) for k, v in ev.items() if v]
    if quotes:
        notes += ["", "Evidence: " + " | ".join(quotes)]
    return drop_nulls({
        "attributes": {"type": "Job_Posting__c"},
        "Posting_External_Id__c": rec["ext_id"],
        "Core_Function__c": o["core_function"],
        "Seniority__c": o["seniority"],
        "People_Mgmt_Required__c": o["people_mgmt_required"],
        "Work_Model__c": o["work_model"],
        "Office_Days__c": o["office_days"],
        "Primary_City__c": clip(o.get("primary_city"), 80),
        "Salary_Min__c": sal["min"],
        "Salary_Max__c": sal["max"],
        "Salary_Currency__c": sal["currency"] if sal["currency"] in CURRENCIES else None,
        "Role_Scope__c": clip("\n".join("%d. %s" % (i + 1, s) for i, s in enumerate(o["role_scope"])), 2000),
        "Fit_Score_LLM__c": o["fit_score"],
        "Fit_Notes__c": clip("\n".join(notes), 4000),
        "JD_Text__c": clip(jd_text, 131072) if jd_text else None,
        "Extraction_Model__c": clip("%s | jd-extract v%s | %s" % (
            rec["model"], rec["skill_version"], rec["prompt_hash"]), 255),
        "Extracted_At__c": rec["extracted_at"],
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    ap.add_argument("--src", default=str(SRC_DIR))
    ap.add_argument("--jobs", default=str(JOBS_JSON), help="to copy the full JD text into JD_Text__c")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(pathlib.Path(args.src).glob("*.json"))]
    if not recs:
        sys.exit("no extractions in %s. Run jd_extract.py first." % args.src)
    good = [r for r in recs if r.get("ok")]
    blocked = [r for r in recs if not r.get("ok")]
    print("extractions: %d   passed guard: %d   blocked: %d" % (len(recs), len(good), len(blocked)))
    for r in blocked:
        print("  blocked  %s - %s: %s" % (r["company"], r["title"], "; ".join(r["guard"]["errors"][:2])))

    jd_by_id = {}
    jp = pathlib.Path(args.jobs)
    if jp.exists():
        import hashlib
        for j in json.loads(jp.read_text(encoding="utf-8")):
            u = (j.get("url") or "").strip()
            if u:
                jd_by_id[hashlib.sha1(u.encode("utf-8")).hexdigest()] = j.get("description") or ""

    if args.dry_run:
        for r in good[:3]:
            print(json.dumps(fields_for(r, jd_by_id.get(r["ext_id"])), ensure_ascii=False, indent=1)[:1200])
        print("[dry-run] nothing sent")
        return

    started = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    run_id = "jd-extract-%s-%s" % (started.strftime("%Y%m%dT%H%M%SZ"), socket.gethostname().split(".")[0])
    base, token = org_credentials(args.org)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))
    models = sorted(set("%s | v%s" % (r["model"], r["skill_version"]) for r in recs))
    run = {"attributes": {"type": "Pipeline_Run__c"}, "Run_External_Id__c": run_id,
           "Loader__c": "jd-extract", "Status__c": "Failed",
           "Started_At__c": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
           "Model_Version__c": clip(", ".join(models), 255)}
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [run])

    # Only postings that already exist. Query in chunks to stay under the URL limit.
    ids = [r["ext_id"] for r in good]
    existing = set()
    for i in range(0, len(ids), 150):
        chunk = ", ".join("'%s'" % x for x in ids[i:i + 150])
        for row in api.query("SELECT Posting_External_Id__c FROM Job_Posting__c "
                             "WHERE Posting_External_Id__c IN (%s)" % chunk):
            existing.add(row["Posting_External_Id__c"])
    rows = [fields_for(r, jd_by_id.get(r["ext_id"])) for r in good if r["ext_id"] in existing]
    missing = len(good) - len(rows)
    ok, errs = api.upsert("Job_Posting__c", "Posting_External_Id__c", rows) if rows else (0, [])
    print("Job_Posting__c updated: %d   failed: %d   not in CRM (skipped): %d" % (ok, len(errs), missing))
    for e in errs[:5]:
        print("   ", e)

    finished = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    run.update(drop_nulls({
        "Finished_At__c": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Duration_Seconds__c": round((finished - started).total_seconds(), 1),
        "Records_Processed__c": len(recs),
        "Records_Upserted__c": ok,
        "Records_Failed__c": len(errs) + len(blocked),
        "Api_Calls_Used__c": api.calls,
        "Api_Calls_Remaining__c": api.limits()[1],
        "Status__c": "Success" if not errs and not blocked else "Partial",
    }))
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [run])
    print("run logged: %s (%s)" % (run_id, run["Status__c"]))


if __name__ == "__main__":
    main()
