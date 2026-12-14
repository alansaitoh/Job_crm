#!/usr/bin/env python3
"""Keep only the applications listed in applications.csv; remove every other
application and what hangs off it, so the org can be shown in an interview.

Removed (after a full JSON backup to backup/<timestamp>/):
  - Opportunities whose Application_External_Id__c is not in applications.csv
  - their Tasks, Events and EmailMessages
  - Contacts at companies that no longer have an application
Kept: Accounts, Job Postings, Pipeline Runs.

Deleted records go to the Salesforce Recycle Bin (restorable for 15 days).
The removed applications stay in applications_archive.csv; loading that file
with sf_load_applications.py --file applications_archive.csv brings them back.

  python3 sf_demo_cleanup.py            # show what would be removed
  python3 sf_demo_cleanup.py --yes      # back up, then remove
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from sf_load_postings import API, Api, org_credentials  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent


def ids_in(ids):
    return ", ".join("'%s'" % i for i in ids)


def chunks(xs, n=150):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    ap.add_argument("--yes", action="store_true", help="actually delete (default: show only)")
    args = ap.parse_args()

    keep = set(r["ext_id"].strip() for r in csv.DictReader(open(HERE / "applications.csv", encoding="utf-8-sig"))
               if (r.get("ext_id") or "").strip())
    if not keep:
        sys.exit("applications.csv に残す応募がありません。中止します。")

    base, token = org_credentials(args.org)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))

    opps = api.query("SELECT Id, Name, StageName, AccountId, Application_External_Id__c, Job_Posting__c, "
                     "Applied_Date__c, CloseDate, Next_Action__c, Description FROM Opportunity")
    kept = [o for o in opps if o.get("Application_External_Id__c") in keep]
    drop = [o for o in opps if o.get("Application_External_Id__c") not in keep]
    kept_accounts = set(o["AccountId"] for o in kept if o.get("AccountId"))

    print("残す応募: %d 件" % len(kept))
    for o in kept:
        print("   + %-16s %s" % (o["StageName"], o["Name"]))
    missing = keep - set(o.get("Application_External_Id__c") for o in kept)
    if missing:
        print("  注意: CSV にあるのに Salesforce にない応募: %s" % ", ".join(sorted(missing)))
        print("        先に python3 sf_load_applications.py を実行してください。")
    print("消す応募: %d 件" % len(drop))
    for o in drop:
        print("   - %-16s %s" % (o["StageName"], o["Name"]))

    drop_ids = [o["Id"] for o in drop]
    tasks, events, mails = [], [], []
    for part in chunks(drop_ids):
        tasks += api.query("SELECT Id, Subject, WhatId, ActivityDate, Status FROM Task WHERE WhatId IN (%s)" % ids_in(part))
        events += api.query("SELECT Id, Subject, WhatId, StartDateTime FROM Event WHERE WhatId IN (%s)" % ids_in(part))
        try:
            mails += api.query("SELECT Id, Subject, MessageDate, FromAddress, ToAddress, RelatedToId, MessageIdentifier "
                               "FROM EmailMessage WHERE RelatedToId IN (%s)" % ids_in(part))
        except SystemExit:
            pass
    contacts = [c for c in api.query("SELECT Id, Name, Email, AccountId, Contact_External_Id__c FROM Contact")
                if c.get("AccountId") not in kept_accounts]
    print("あわせて消すもの: タスク %d / 予定 %d / メール %d / Contact %d"
          % (len(tasks), len(events), len(mails), len(contacts)))

    if not args.yes:
        print("\n[確認のみ] 何も消していません。消すときは --yes を付けて実行してください。")
        return
    if missing:
        sys.exit("CSV の応募がまだ Salesforce にないため中止しました。")

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bdir = HERE / "backup" / ("demo-cleanup-" + stamp)
    bdir.mkdir(parents=True, exist_ok=True)
    for name, rows in (("opportunities", drop), ("tasks", tasks), ("events", events),
                       ("email_messages", mails), ("contacts", contacts)):
        (bdir / (name + ".json")).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print("バックアップ: %s" % bdir)

    failed = 0
    for label, rows in (("メール", mails), ("タスク", tasks), ("予定", events),
                        ("応募", drop), ("Contact", contacts)):
        ok = 0
        for part in chunks([r["Id"] for r in rows], 200):
            res = api._request("DELETE", "/services/data/%s/composite/sobjects?ids=%s&allOrNone=false"
                               % (API, ",".join(part))) or []
            for r in res:
                if r.get("success"):
                    ok += 1
                elif any(e.get("statusCode") == "ENTITY_IS_DELETED" for e in r.get("errors") or []):
                    ok += 1   # already removed together with its application
                else:
                    failed += 1
                    print("   失敗 %s %s" % (r.get("id"), r.get("errors")))
        print("  削除 %s: %d 件" % (label, ok))
    print("完了%s" % ("" if not failed else "（%d 件失敗）" % failed))


if __name__ == "__main__":
    main()
