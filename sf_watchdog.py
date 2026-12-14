#!/usr/bin/env python3
"""Watchdog: email me when the daily pipeline failed, or when it never ran.

    python3 sf_watchdog.py              # check, email only if something is wrong
    python3 sf_watchdog.py --dry-run    # check and print, never email
    python3 sf_watchdog.py --test       # send a test email, to prove the alert path works

Runs on its own schedule (10:00, see install_watchdog.sh), separate from the
morning job, so a morning job that hangs can't take its own alert down with it.

It raises an alert when any of these is true:
1. A run in the last 24 hours ended Failed or Partial.
2. A daily loader has no Success run in the last 26 hours. This is the
   dead man's switch: a job that never started leaves no Failed row, so
   "no success" is the only way to notice it.
3. Salesforce itself can't be reached or the login doesn't work.

Limit: it runs on the same Mac. If the Mac is off all day, nothing alerts.
The next step would be to run this check off the machine (a scheduled
Salesforce Flow, or GitHub Actions).

Mail goes through the same Gmail app password job-scout already uses
(read from its config file; never printed).
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import io
import json
import os
import pathlib
import smtplib
import sys
from email.mime.text import MIMEText

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

CONFIG = pathlib.Path(os.environ.get(
    "JOB_SCOUT_CONFIG", str(pathlib.Path.home() / "job-scout" / "company_master" / "config.json")))
DAILY_LOADERS = {"postings": 26, "email-sync": 26}  # loader -> max hours since last Success
LOOKBACK_H = 24


def utc(s):
    return datetime.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)


def check(org):
    """Return (issues, base_url, runs). Never raises."""
    issues = []
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            from sf_load_postings import Api, org_credentials
            base, token = org_credentials(org, quiet=True)
            api = Api(base, token, refresh=lambda: org_credentials(org, quiet=True))
            rows = api.query(
                "SELECT Run_External_Id__c, Loader__c, Status__c, Started_At__c, Finished_At__c, "
                "Records_Failed__c, Error_Summary__c FROM Pipeline_Run__c "
                "WHERE Started_At__c = LAST_N_DAYS:3 ORDER BY Started_At__c DESC")
    except SystemExit as e:
        return ["Salesforce could not be reached or the login failed: %s %s"
                % (e, buf.getvalue().strip()[-300:])], "", []
    except Exception as e:  # noqa: BLE001
        return ["Salesforce check crashed: %s: %s" % (type(e).__name__, e)], "", []

    now = datetime.datetime.now(datetime.timezone.utc)
    recent = [r for r in rows if r.get("Started_At__c") and now - utc(r["Started_At__c"])
              <= datetime.timedelta(hours=LOOKBACK_H)]
    for r in recent:
        if r.get("Status__c") in ("Failed", "Partial"):
            unfinished = not r.get("Finished_At__c")
            issues.append("%s run %s at %s%s%s" % (
                r.get("Loader__c"), r.get("Status__c"), r["Started_At__c"][:16].replace("T", " "),
                " (never finished: it crashed or hung)" if unfinished else "",
                (": " + (r.get("Error_Summary__c") or "").splitlines()[0][:200]) if r.get("Error_Summary__c") else ""))
    for loader, max_h in DAILY_LOADERS.items():
        ok = [r for r in rows if r.get("Loader__c") == loader and r.get("Status__c") == "Success"
              and r.get("Started_At__c")]
        last = max((utc(r["Started_At__c"]) for r in ok), default=None)
        if last is None or now - last > datetime.timedelta(hours=max_h):
            ran = any(r.get("Loader__c") == loader and r.get("Started_At__c")
                      and now - utc(r["Started_At__c"]) <= datetime.timedelta(hours=max_h) for r in rows)
            issues.append("%s has no successful run in the last %d hours (last success: %s).%s"
                          % (loader, max_h, last.strftime("%Y-%m-%d %H:%M UTC") if last else "none in 3 days",
                             "" if ran else " It did not run at all, so the morning job may not have started."))
    return issues, base, recent


def send(subject, body):
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    if not cfg.get("mail_to"):
        sys.exit("no mail_to in the job-scout config, so there is nowhere to send the alert")
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, cfg["gmail_user"], cfg["mail_to"]
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
        s.login(cfg["gmail_user"], cfg["gmail_app_password"])
        s.send_message(msg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test", action="store_true", help="send a test alert and exit")
    args = ap.parse_args()
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    if args.test:
        send("Pipeline watchdog: test", "This is a test from sf_watchdog.py at %s. "
             "If you can read this, alerts reach you." % stamp)
        print("[OK] test email sent")
        return

    issues, base, recent = check(args.org)
    if not issues:
        print("[OK] %s  %d runs in the last %dh, all fine" % (stamp, len(recent), LOOKBACK_H))
        return
    body = ["The job pipeline needs a look (%s)." % stamp, ""]
    body += ["- " + i for i in issues]
    body += ["", "Runs in the last %d hours:" % LOOKBACK_H]
    body += ["  %s  %-16s %s" % (r["Started_At__c"][:16].replace("T", " "), r.get("Loader__c"), r.get("Status__c"))
             for r in recent] or ["  none"]
    if base:
        body += ["", "Run log: %s/lightning/o/Pipeline_Run__c/list" % base]
    body += ["", "Logs on the Mac: ~/job-scout/company_master/logs/"]
    text = "\n".join(body)
    print(text)
    if args.dry_run:
        print("[dry-run] no email sent")
        return
    try:
        send("Pipeline alert: %d issue%s" % (len(issues), "" if len(issues) == 1 else "s"), text)
        print("[OK] alert email sent")
    except Exception as e:  # noqa: BLE001
        print("[ERROR] could not send the alert email: %s" % e)
        sys.exit(1)
    sys.exit(2)  # non-zero so launchd's log shows the check found problems


if __name__ == "__main__":
    main()
