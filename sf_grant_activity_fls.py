#!/usr/bin/env python3
"""Open field-level security for the custom Activity fields (interview fields).

Why a script and not the permission set file: custom Activity fields are shared
by Task and Event, and Salesforce keeps a separate FieldPermissions row for each.
Writing those rows through the data API is exact and can be checked, so this
step does not depend on how the Metadata API spells activity fields.

Idempotent: rows that already exist are updated, missing ones are created.
"""
from __future__ import annotations

import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from sf_load_postings import API, Api, org_credentials  # noqa: E402

PERMSET = "Job_Search_CRM"
FIELDS = ["Interview_Type__c", "Interview_Round__c", "Interview_Outcome__c", "Prep_Link__c"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    args = ap.parse_args()

    base, token = org_credentials(args.org)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))

    ps = api.query("SELECT Id FROM PermissionSet WHERE Name = '%s'" % PERMSET)
    if not ps:
        sys.exit("権限セット %s が見つかりません（先にデプロイしてください）" % PERMSET)
    ps_id = ps[0]["Id"]

    done = 0
    for sobj in ("Task", "Event"):
        names = ", ".join("'%s.%s'" % (sobj, f) for f in FIELDS)
        rows = api.query(
            "SELECT Id, Field FROM FieldPermissions WHERE ParentId = '%s' AND Field IN (%s)"
            % (ps_id, names))
        have = dict((r["Field"], r["Id"]) for r in rows)
        for f in FIELDS:
            full = "%s.%s" % (sobj, f)
            body = {"PermissionsRead": True, "PermissionsEdit": True}
            try:
                if full in have:
                    api._request("PATCH", "/services/data/%s/sobjects/FieldPermissions/%s" % (API, have[full]), body)
                else:
                    body.update({"ParentId": ps_id, "SobjectType": sobj, "Field": full})
                    api._request("POST", "/services/data/%s/sobjects/FieldPermissions" % API, body)
                done += 1
            except SystemExit as e:
                # Task and Event share these fields: writing one can create the
                # other's row too, so a duplicate here is expected and harmless.
                if "DUPLICATE" in str(e).upper():
                    done += 1
                    continue
                print("  NG  %s: %s" % (full, str(e)[:200]))
    print("面接項目の表示権限: %d / %d 件 OK" % (done, len(FIELDS) * 2))


if __name__ == "__main__":
    main()
