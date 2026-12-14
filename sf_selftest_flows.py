#!/usr/bin/env python3
"""Prove the two Flows work in the org, then delete everything the test made.

1. Apply_Creates_Application: a test posting set to Decision = Apply must get
   an Opportunity at Preparing.
2. Interview_Outcome_Updates: an interview Event on that Opportunity set to
   Passed must create a "Confirm next round" Task; a second Event set to
   Rejected must move the Opportunity to Rejected.

All test records carry "ZZ TEST" in their names and are deleted at the end,
even when a check fails.
"""
from __future__ import annotations

import argparse
import datetime
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from sf_load_postings import API, Api, org_credentials  # noqa: E402

TAG = "ZZ TEST email-interviews"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    args = ap.parse_args()
    base, token = org_credentials(args.org, quiet=True)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))
    D = "/services/data/%s/sobjects" % API
    made = []          # (sobject, id) in creation order, deleted in reverse
    results = []

    def create(sobject, rec):
        r = api._request("POST", "%s/%s" % (D, sobject), rec)
        made.append((sobject, r["id"]))
        return r["id"]

    def check(name, ok, detail=""):
        results.append(ok)
        print("  %s  %s %s" % ("OK" if ok else "NG", name, detail))

    try:
        acc = create("Account", {"Name": TAG})
        jp = {"Account__c": acc, "Title__c": TAG, "Decision__c": "Undecided",
              "Posting_External_Id__c": "zztest-%d" % int(time.time())}
        desc = api._request("GET", "%s/Job_Posting__c/describe" % D)
        name_f = [f for f in desc["fields"] if f["name"] == "Name"]
        if name_f and name_f[0]["createable"] and not name_f[0]["autoNumber"]:
            jp["Name"] = TAG
        post = create("Job_Posting__c", jp)
        api._request("PATCH", "%s/Job_Posting__c/%s" % (D, post), {"Decision__c": "Apply"})
        opps = api.query("SELECT Id, StageName, Name FROM Opportunity WHERE Job_Posting__c = '%s'" % post)
        for o in opps:
            made.insert(2, ("Opportunity", o["Id"]))
        check("Decision=Apply で応募が作られる", len(opps) == 1 and opps[0]["StageName"] == "Preparing",
              "(%s)" % (opps[0]["Name"] if opps else "作られていません"))
        if not opps:
            return
        opp = opps[0]["Id"]
        start = datetime.datetime.utcnow().replace(microsecond=0)
        ev = {"Subject": TAG, "WhatId": opp, "Interview_Type__c": "Recruiter Screen",
              "Interview_Outcome__c": "Scheduled", "Interview_Round__c": 1,
              "StartDateTime": start.isoformat() + "Z",
              "EndDateTime": (start + datetime.timedelta(minutes=30)).isoformat() + "Z"}
        e1 = create("Event", ev)
        api._request("PATCH", "%s/Event/%s" % (D, e1), {"Interview_Outcome__c": "Passed"})
        tasks = api.query("SELECT Id, Subject FROM Task WHERE WhatId = '%s'" % opp)
        for t in tasks:
            made.append(("Task", t["Id"]))
        check("面接を Passed にすると次回確認タスクが作られる",
              any("Confirm next round" in (t.get("Subject") or "") for t in tasks))
        ev["Interview_Type__c"] = "Hiring Manager"
        e2 = create("Event", ev)
        api._request("PATCH", "%s/Event/%s" % (D, e2), {"Interview_Outcome__c": "Rejected"})
        stage = api.query("SELECT StageName FROM Opportunity WHERE Id = '%s'" % opp)[0]["StageName"]
        check("面接を Rejected にすると応募が Rejected になる", stage == "Rejected", "(%s)" % stage)
    except SystemExit as e:
        check("テスト実行", False, str(e)[:300])
    finally:
        left = 0
        for sobject, rid in reversed(made):
            try:
                api._request("DELETE", "%s/%s/%s" % (D, sobject, rid))
            except SystemExit:
                left += 1
        print("  テスト用レコードを削除しました%s" % ("（%d 件は削除できず。名前に ZZ TEST）" % left if left else ""))
    sys.exit(0 if results and all(results) else 1)


if __name__ == "__main__":
    main()
