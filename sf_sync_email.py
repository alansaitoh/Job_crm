#!/usr/bin/env python3
"""Log job-search email into Salesforce and flag applications waiting on a reply.

What it does, every morning after the postings load:

1. Reads only the headers (from, to, cc, date, subject, message-id) of the last
   N days of Gmail over IMAP. Message bodies are never downloaded.
2. Matches each email to an open application (Opportunity):
     a. the other person is already a Contact  -> that Contact's company
     b. their domain matches a company         -> Account.Email_Domain__c, the
                                                 website, or the company name
     c. it comes from an ATS (Greenhouse, Ashby, ...) -> company name in the
                                                 sender name or subject
3. Writes what it found, the CRM way:
     - Contact for each person at the company (created once, never overwritten)
     - EmailMessage on the application, so it shows on the activity timeline
     - Last_Email_Sent__c / Last_Email_Received__c on the application
   Automated mail (ATS, no-reply) is logged but never counts as a reply.
4. Creates a follow-up Task for every application with no human reply for
   7+ days, and an "record the outcome" Task for interviews that have ended
   without an outcome. One open task per application, never duplicates.
5. Emails a short digest of what needs attention, only when there is any.

Same rules as the other loaders: a Pipeline_Run__c row is written first as
Failed, every write is idempotent, and --dry-run sends nothing.
"""
from __future__ import annotations

import argparse
import datetime
import email.header
import email.utils
import imaplib
import json
import os
import pathlib
import re
import smtplib
import socket
import sys
from email.mime.text import MIMEText

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from sf_load_postings import API, Api, clip, drop_nulls, org_credentials  # noqa: E402

CONFIG = pathlib.Path(os.environ.get(
    "JOB_SCOUT_CONFIG",
    str(pathlib.Path.home() / "job-scout" / "company_master" / "config.json")))

FOLLOW_UP_DAYS = 7
ATS_DOMAINS = (
    "greenhouse.io", "greenhouse-mail.io", "ashbyhq.com", "lever.co", "workable.com",
    "workablemail.com", "smartrecruiters.com", "myworkday.com", "myworkdayjobs.com",
    "teamtailor.com", "teamtailor-mail.com", "recruitee.com", "personio.com", "personio.de",
    "bamboohr.com", "icims.com", "successfactors.com", "gem.com", "goodtime.io",
    "rippling.com", "jobvite.com", "pinpointhq.com", "dover.com", "calendly.com",
)
IGNORE_DOMAINS = ("linkedin.com", "google.com", "accounts.google.com", "indeed.com", "glassdoor.com")
CONSUMER_DOMAINS = ("gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com",
                    "icloud.com", "me.com", "live.com", "proton.me", "protonmail.com")
# Companies I apply to are often also vendors (Salesforce, Stripe, Databricks):
# their product, billing and marketing mail must not count as the application.
RECRUITING = re.compile(r"applica|applying|applied|interview|candida|recruit|hiring|talent|career|"
                        r"\bjobs?\b|\brole\b|position|offer|screen|assessment|next steps|your profile", re.I)
TRANSACTIONAL = re.compile(r"receipt|invoice|verif|password|security code|sign[ -]?in|log[ -]?in|"
                           r"\btrial\b|webinar|newsletter|subscription|payment|your order|"
                           r"action (may be )?required|event|summit|digital teammates|product update", re.I)
ROLE_LOCAL = re.compile(r"^(billing|receipts?|invoices?|statements?|support|help|security|accounts?|"
                        r"info|hello|hi|marketing|news|newsletters?|team|sales|events?|community|"
                        r"updates?|feedback|customer|success|orders?|payments?|admin)\b", re.I)
RECRUITING_LOCAL = re.compile(r"^(careers?|talent|recruit\w*|jobs?|hiring|people|hr)\b", re.I)
MARKETING_SUBDOMAIN = ("mail", "email", "e", "em", "info", "news", "go", "marketing", "comms", "mkt",
                       "engage", "t", "reply", "notifications", "notify", "updates", "hello", "community")
AUTOMATED_LOCAL = re.compile(r"^(no-?reply|do-?not-?reply|notifications?|mailer|alerts?|bounce)", re.I)
DOMAIN_SUFFIXES = ("hq", "app", "inc", "jobs", "careers", "group", "labs", "tech", "io", "ai", "mail", "team")
TWO_LEVEL_SUFFIX = ("co.uk", "org.uk", "ac.uk", "com.au", "co.jp", "com.br", "co.in")


# ----------------------------------------------------------------- helpers

def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def decode(s):
    if not s:
        return ""
    out = []
    for part, enc in email.header.decode_header(s):
        if isinstance(part, bytes):
            out.append(part.decode(enc or "utf-8", "replace"))
        else:
            out.append(part)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def domain_of(addr):
    return addr.rsplit("@", 1)[-1].lower() if "@" in (addr or "") else ""


def company_label(domain):
    """multiverse.io -> multiverse ; careers.wise.co.uk -> wise"""
    parts = [p for p in domain.split(".") if p]
    if len(parts) >= 3 and ".".join(parts[-2:]) in TWO_LEVEL_SUFFIX:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")


def is_ats(domain):
    return any(domain == d or domain.endswith("." + d) for d in ATS_DOMAINS)


def is_ignored(domain):
    return any(domain == d or domain.endswith("." + d) for d in IGNORE_DOMAINS)


def website_domain(url):
    m = re.search(r"^(?:https?://)?(?:www\.)?([^/:?#]+)", (url or "").strip().lower())
    return m.group(1) if m else ""


def split_name(display, addr):
    name = (display or "").strip().strip('"')
    if not name or "@" in name:
        name = re.sub(r"[._-]+", " ", addr.split("@")[0]).title()
    bits = name.split()
    if len(bits) == 1:
        return None, bits[0]
    return " ".join(bits[:-1]), bits[-1]


# ----------------------------------------------------------------- gmail

def all_mail_folder(imap):
    """The 'All Mail' folder's name depends on the Gmail UI language, so find it
    by its \\All flag rather than by name."""
    typ, lines = imap.list()
    for raw in lines or []:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        if "\\All" in line:
            m = re.search(r'"([^"]+)"\s*$', line) or re.search(r"(\S+)\s*$", line)
            if m:
                return m.group(1)
    return "[Gmail]/All Mail"


def read_headers(cfg, days):
    imap = imaplib.IMAP4_SSL("imap.gmail.com")
    imap.login(cfg["gmail_user"], cfg["gmail_app_password"])
    folder = all_mail_folder(imap)
    imap.select('"%s"' % folder, readonly=True)
    since = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%d-%b-%Y")
    typ, data = imap.search(None, "SINCE", since)
    ids = (data[0] or b"").split()
    msgs = []
    for i in range(0, len(ids), 100):
        chunk = b",".join(ids[i:i + 100])
        typ, resp = imap.fetch(chunk, "(BODY.PEEK[HEADER.FIELDS (FROM TO CC DATE SUBJECT MESSAGE-ID)])")
        for item in resp or []:
            if isinstance(item, tuple):
                msgs.append(email.message_from_bytes(item[1]))
    imap.logout()
    return msgs


def parse(msgs, me):
    out = []
    for m in msgs:
        mid = (m.get("Message-ID") or "").strip()
        if not mid:
            continue
        try:
            dt = email.utils.parsedate_to_datetime(m.get("Date"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            dt = dt.astimezone(datetime.timezone.utc)
        except Exception:
            continue
        frm = email.utils.getaddresses([decode(m.get("From"))])
        to = email.utils.getaddresses([decode(m.get("To")), decode(m.get("Cc"))])
        from_name, from_addr = (frm[0] if frm else ("", ""))
        from_addr = (from_addr or "").lower()
        outgoing = from_addr in me
        if outgoing:
            others = [(n, a.lower()) for n, a in to if a and a.lower() not in me]
        else:
            others = [(from_name, from_addr)] if from_addr else []
        if not others:
            continue
        out.append({
            "id": mid[:255], "date": dt, "subject": decode(m.get("Subject"))[:255],
            "outgoing": outgoing, "from_name": decode(from_name), "from": from_addr,
            "to": ", ".join(a for n, a in to if a)[:4000], "others": others,
        })
    return out


# ----------------------------------------------------------------- matching

class Matcher(object):
    def __init__(self, opps, contacts):
        self.by_account = {}
        for o in opps:
            self.by_account.setdefault(o["AccountId"], []).append(o)
        # newest application first, so a company's latest application wins
        for v in self.by_account.values():
            v.sort(key=lambda o: o.get("CreatedDate") or "", reverse=True)
        self.accounts = {}
        for o in opps:
            a = o.get("Account") or {}
            self.accounts[o["AccountId"]] = {
                "name": norm(a.get("Name")),
                "domains": set(filter(None, [(a.get("Email_Domain__c") or "").lower().strip(),
                                             website_domain(a.get("Website"))])),
            }
        self.contact_account = dict((c["Email"].lower(), c["AccountId"]) for c in contacts
                                    if c.get("Email") and c.get("AccountId"))

    def by_domain(self, domain):
        if not domain or domain in CONSUMER_DOMAINS:
            return None
        label = company_label(domain)
        for acc_id, a in self.accounts.items():
            if any(domain == d or domain.endswith("." + d) for d in a["domains"]):
                return acc_id
        for acc_id, a in self.accounts.items():
            n = a["name"]
            # "rippling" vs "Rippling Inc", "wise" vs "wisehq"; never "wise" vs "wiser"
            if label == n or (len(label) >= 5 and n.startswith(label)) or \
                    (len(n) >= 3 and label.startswith(n) and label[len(n):] in DOMAIN_SUFFIXES):
                return acc_id
        return None

    def by_text(self, text):
        t = norm(text)
        best = None
        for acc_id, a in self.accounts.items():
            n = a["name"]
            if len(n) >= 4 and n in t and (best is None or len(n) > len(self.accounts[best]["name"])):
                best = acc_id
        return best

    def match(self, msg):
        """Returns (opportunity, automated, person_or_None)."""
        for name, addr in msg["others"]:
            dom = domain_of(addr)
            if is_ignored(dom):
                continue
            kind = classify(msg, name, addr, dom, addr in self.contact_account)
            if kind == "skip":
                continue
            automated = kind == "auto"
            acc = self.contact_account.get(addr)
            if not acc and is_ats(dom):
                acc = self.by_text(name + " " + msg["subject"])
            if not acc:
                acc = self.by_domain(dom)
            if acc and acc in self.by_account:
                person = None if (automated or dom in CONSUMER_DOMAINS and addr not in self.contact_account) else (name, addr)
                return self.by_account[acc][0], automated, person
        return None, False, None


def classify(msg, name, addr, dom, known_contact):
    """'human' counts as a reply, 'auto' is logged but never counts as a reply,
    'skip' is vendor mail (product, billing, marketing) that is not about the
    application at all."""
    if known_contact:
        return "human"
    local = addr.split("@")[0]
    recruiting = bool(RECRUITING.search(msg["subject"]))
    if TRANSACTIONAL.search(msg["subject"]) and not recruiting:
        return "skip"
    if is_ats(dom) or RECRUITING_LOCAL.match(local):
        return "auto"
    sub = dom.split(".")[0]
    marketing_sub = dom.count(".") >= 2 and sub in MARKETING_SUBDOMAIN and company_label(dom) != sub
    if AUTOMATED_LOCAL.match(local) or ROLE_LOCAL.match(local) or marketing_sub:
        return "auto" if recruiting else "skip"
    if msg["outgoing"]:
        return "human"
    # A person writes from name-like address; a vendor from a brand address.
    # Without a recruiting subject, only a name-like sender counts.
    person_like = "." in local or "_" in local or (name and len(name.split()) >= 2
                                                    and norm(name.split()[0]) in norm(local))
    return "human" if (recruiting or person_like) else "skip"


def reset(api):
    """Undo everything this script has written so the next run rebuilds it.
    Deleted records go to the Salesforce Recycle Bin (restorable for 15 days)."""
    em = api.query("SELECT Id FROM EmailMessage WHERE MessageIdentifier != null AND RelatedToId != null")
    co = api.query("SELECT Id FROM Contact WHERE Contact_External_Id__c != null")
    op = api.query("SELECT Id FROM Opportunity WHERE Last_Email_Sent__c != null OR Last_Email_Received__c != null")
    tk = api.query("SELECT Id FROM Task WHERE IsClosed = false AND Subject LIKE 'Follow up: no reply%'")
    for label, rows in (("EmailMessage", em), ("Contact", co), ("Task", tk)):
        for i in range(0, len(rows), 200):
            ids = ",".join(r["Id"] for r in rows[i:i + 200])
            api._request("DELETE", "/services/data/%s/composite/sobjects?ids=%s&allOrNone=false" % (API, ids))
        print("  削除 %s: %d 件" % (label, len(rows)))
    recs = [{"attributes": {"type": "Opportunity"}, "Id": r["Id"],
             "Last_Email_Sent__c": None, "Last_Email_Received__c": None} for r in op]
    for i in range(0, len(recs), 200):
        api._request("PATCH", "/services/data/%s/composite/sobjects" % API,
                     {"allOrNone": False, "records": recs[i:i + 200]})
    print("  応募のメール日付をクリア: %d 件" % len(recs))


# ----------------------------------------------------------------- main

def safe(api, method, path, payload=None):
    try:
        return api._request(method, path, payload), None
    except SystemExit as e:
        return None, str(e)[:300]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    ap.add_argument("--days", type=int, default=21, help="how far back to read Gmail")
    ap.add_argument("--dry-run", action="store_true", help="read and match, write nothing, send nothing")
    ap.add_argument("--no-digest", action="store_true")
    ap.add_argument("--reset", action="store_true",
                    help="delete what earlier runs wrote (emails, contacts, follow-up tasks, dates), then run")
    args = ap.parse_args()

    if not CONFIG.exists():
        sys.exit("not found: %s" % CONFIG)
    cfg = json.load(open(CONFIG, encoding="utf-8"))
    me = set(a.strip().lower() for a in [cfg.get("gmail_user"), cfg.get("mail_to")]
             + list(cfg.get("my_addresses") or []) if a)

    started = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    run_id = "email-%s-%s" % (started.strftime("%Y%m%dT%H%M%SZ"), socket.gethostname().split(".")[0])

    base, token = org_credentials(args.org)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))

    if args.reset and not args.dry_run:
        print("前回までの記録を消して作り直します")
        reset(api)

    opps = api.query(
        "SELECT Id, Name, AccountId, Account.Name, Account.Website, Account.Email_Domain__c, "
        "Recruiter__c, CreatedDate, Last_Email_Sent__c, Last_Email_Received__c "
        "FROM Opportunity WHERE IsClosed = false AND AccountId != null")
    contacts = api.query("SELECT Id, Email, AccountId FROM Contact WHERE Email != null")
    contact_id = dict((c["Email"].lower(), c["Id"]) for c in contacts)
    matcher = Matcher(opps, contacts)
    print("進行中の応募: %d 件 / 登録済みContact: %d 人" % (len(opps), len(contacts)))

    msgs = parse(read_headers(cfg, args.days), me)
    print("直近%d日のメール: %d 通" % (args.days, len(msgs)))

    matched = []
    for m in msgs:
        opp, automated, person = matcher.match(m)
        if opp:
            matched.append((m, opp, automated, person))
    print("応募に結びついたメール: %d 通（うち自動送信 %d 通）"
          % (len(matched), sum(1 for x in matched if x[2])))
    for m, opp, automated, person in sorted(matched, key=lambda x: x[0]["date"])[-15:]:
        print("   %s %s %-28s %s%s" % (m["date"].strftime("%m-%d"), "送" if m["outgoing"] else "受",
                                     opp["Name"][:28], m["subject"][:50], " (auto)" if automated else ""))

    if args.dry_run:
        print("\n[dry-run] 何も書き込んでいません")
        return

    api_max, api_left = api.limits()
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [{
        "attributes": {"type": "Pipeline_Run__c"}, "Run_External_Id__c": run_id,
        "Loader__c": "email-sync", "Started_At__c": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Status__c": "Failed", "Records_Processed__c": len(msgs)}])

    errors = []

    # ---- contacts: create missing people once; never overwrite edits
    new_people = {}
    for m, opp, automated, person in matched:
        if person and person[1] not in contact_id and person[1] not in new_people:
            first, last = split_name(person[0], person[1])
            new_people[person[1]] = drop_nulls({
                "attributes": {"type": "Contact"}, "Contact_External_Id__c": person[1],
                "Email": person[1], "FirstName": clip(first, 40), "LastName": clip(last, 80) or person[1],
                "AccountId": opp["AccountId"]})
    if new_people:
        ok, err = api.upsert("Contact", "Contact_External_Id__c", list(new_people.values()))
        errors += err
        for c in api.query("SELECT Id, Email FROM Contact WHERE Contact_External_Id__c IN (%s)"
                           % ", ".join("'%s'" % e.replace("'", "\\'") for e in new_people)):
            contact_id[c["Email"].lower()] = c["Id"]
    print("Contact 新規: %d 人" % len(new_people))

    # ---- email messages: one per Message-ID, attached to the application
    can_log = True
    desc, err = safe(api, "GET", "/services/data/%s/sobjects/EmailMessage/describe" % API)
    if err or not (desc or {}).get("createable") or "RelatedToId" not in [f["name"] for f in desc.get("fields", [])]:
        can_log = False
        print("  注意: EmailMessage に書き込めないため、メール本体の記録は省略します（日付の更新は続けます）")
    logged = 0
    if can_log and matched:
        ids = list(set(m["id"] for m, *_ in matched))
        have = set()
        try:
            for i in range(0, len(ids), 50):
                inl = ", ".join("'%s'" % x.replace("\\", "\\\\").replace("'", "\\'") for x in ids[i:i + 50])
                for r in api.query("SELECT MessageIdentifier FROM EmailMessage WHERE MessageIdentifier IN (%s)" % inl):
                    have.add(r["MessageIdentifier"])
        except SystemExit as e:
            can_log = False
            errors.append("EmailMessage lookup -> %s" % str(e)[:300])
        fails = 0
        for m, opp, automated, person in (matched if can_log else []):
            if fails >= 3:
                errors.append("EmailMessage: 3 failures in a row, stopped logging for this run")
                break
            if m["id"] in have:
                continue
            have.add(m["id"])
            res, err = safe(api, "POST", "/services/data/%s/sobjects/EmailMessage" % API, drop_nulls({
                "Subject": m["subject"] or "(no subject)", "MessageDate": m["date"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                "FromAddress": m["from"], "FromName": clip(m["from_name"], 1000), "ToAddress": m["to"],
                "Incoming": not m["outgoing"], "Status": "3" if m["outgoing"] else "1",
                "RelatedToId": opp["Id"], "MessageIdentifier": m["id"]}))
            if err:
                errors.append("EmailMessage %s -> %s" % (m["subject"][:40], err))
                fails += 1
                continue
            fails = 0
            logged += 1
            if person and person[1] in contact_id:
                safe(api, "POST", "/services/data/%s/sobjects/EmailMessageRelation" % API, {
                    "EmailMessageId": res["id"], "RelationId": contact_id[person[1]],
                    "RelationType": "ToAddress" if m["outgoing"] else "FromAddress",
                    "RelationAddress": person[1]})
    print("メール記録: %d 通" % logged)

    # ---- dates on the application
    latest = {}
    for m, opp, automated, person in matched:
        d = latest.setdefault(opp["Id"], {"sent": None, "recv": None, "opp": opp, "person": None})
        day = m["date"].date().isoformat()
        if m["outgoing"]:
            d["sent"] = max(filter(None, [d["sent"], day]))
        elif not automated:
            d["recv"] = max(filter(None, [d["recv"], day]))
        if person and not automated:
            d["person"] = d["person"] or person
    updates = []
    for opp_id, d in latest.items():
        o = d["opp"]
        rec = {"attributes": {"type": "Opportunity"}, "Id": opp_id}
        if d["sent"] and d["sent"] > (o.get("Last_Email_Sent__c") or ""):
            rec["Last_Email_Sent__c"] = d["sent"]
        if d["recv"] and d["recv"] > (o.get("Last_Email_Received__c") or ""):
            rec["Last_Email_Received__c"] = d["recv"]
        if not o.get("Recruiter__c") and d["person"] and d["person"][1] in contact_id:
            rec["Recruiter__c"] = contact_id[d["person"][1]]
        if len(rec) > 2:
            updates.append(rec)
    if updates:
        res, err = safe(api, "PATCH", "/services/data/%s/composite/sobjects" % API,
                        {"allOrNone": False, "records": updates})
        if err:
            errors.append("Opportunity update -> %s" % err)
        else:
            errors += ["Opportunity %s -> %s" % (u["Id"], r.get("errors")) for u, r in zip(updates, res or [])
                       if not r.get("success")]
    print("応募の日付を更新: %d 件" % len(updates))

    # ---- tasks: one open task per application and kind
    today = datetime.date.today().isoformat()
    need = api.query("SELECT Id, Name, Recruiter__c, Days_Waiting__c FROM Opportunity "
                     "WHERE Needs_Follow_Up__c = true ORDER BY Days_Waiting__c DESC")
    try:
        ended = api.query("SELECT Id, WhatId, What.Name, Subject, Interview_Type__c, EndDateTime FROM Event "
                      "WHERE Interview_Type__c != null AND (Interview_Outcome__c = null OR "
                      "Interview_Outcome__c = 'Scheduled') AND EndDateTime < %s"
                          % datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    except SystemExit as e:
        ended = []
        errors.append("Event query -> %s" % str(e)[:300])
    what_ids = [o["Id"] for o in need] + [e["WhatId"] for e in ended if e.get("WhatId")]
    open_tasks = set()
    if what_ids:
        inl = ", ".join("'%s'" % w for w in set(what_ids))
        for t in api.query("SELECT WhatId, Subject FROM Task WHERE IsClosed = false AND WhatId IN (%s)" % inl):
            open_tasks.add((t["WhatId"], (t.get("Subject") or "").split(":")[0]))
    new_tasks = []
    for o in need:
        if (o["Id"], "Follow up") not in open_tasks:
            new_tasks.append(drop_nulls({"Subject": "Follow up: no reply for %d days" % (o.get("Days_Waiting__c") or FOLLOW_UP_DAYS),
                                         "WhatId": o["Id"], "WhoId": o.get("Recruiter__c"), "ActivityDate": today,
                                         "Status": "Not Started", "Priority": "Normal"}))
    for e in ended:
        if e.get("WhatId") and (e["WhatId"], "Record interview outcome") not in open_tasks:
            new_tasks.append({"Subject": "Record interview outcome: %s" % (e.get("Subject") or e.get("Interview_Type__c")),
                              "WhatId": e["WhatId"], "ActivityDate": today, "Status": "Not Started", "Priority": "Normal"})
            open_tasks.add((e["WhatId"], "Record interview outcome"))
    for t in new_tasks:
        t["attributes"] = {"type": "Task"}
    if new_tasks:
        res, err = safe(api, "POST", "/services/data/%s/composite/sobjects" % API,
                        {"allOrNone": False, "records": new_tasks})
        if err:
            errors.append("Task create -> %s" % err)
    print("フォローが必要: %d 件 / 結果の未記入の面接: %d 件 / 新しいタスク: %d 件"
          % (len(need), len(ended), len(new_tasks)))

    # ---- digest, only when something needs attention
    if (need or ended) and not args.no_digest and cfg.get("mail_to"):
        lines = ["Job search follow-ups", ""]
        if need:
            lines.append("No reply for %d+ days:" % FOLLOW_UP_DAYS)
            lines += ["  - %s (%d days)  %s/%s" % (o["Name"], o.get("Days_Waiting__c") or 0, base, o["Id"]) for o in need]
            lines.append("")
        if ended:
            lines.append("Interviews without an outcome:")
            lines += ["  - %s, %s  %s/%s" % ((e.get("What") or {}).get("Name") or "", e.get("Subject") or "",
                                             base, e["Id"]) for e in ended]
        msg = MIMEText("\n".join(lines), "plain", "utf-8")
        msg["Subject"] = "Job search follow-ups: %d" % (len(need) + len(ended))
        msg["From"], msg["To"] = cfg["gmail_user"], cfg["mail_to"]
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
                s.login(cfg["gmail_user"], cfg["gmail_app_password"])
                s.send_message(msg)
            print("[OK] まとめメールを送信しました")
        except Exception as e:
            errors.append("digest email -> %s" % e)

    # ---- close the run record
    finished = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [drop_nulls({
        "attributes": {"type": "Pipeline_Run__c"}, "Run_External_Id__c": run_id,
        "Finished_At__c": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Duration_Seconds__c": round((finished - started).total_seconds(), 1),
        "Records_Processed__c": len(msgs), "Records_Upserted__c": logged + len(updates) + len(new_tasks),
        "Records_Failed__c": len(errors), "Api_Calls_Used__c": api.calls,
        "Api_Calls_Remaining__c": api.limits()[1],
        "Status__c": "Success" if not errors else "Partial",
        "Error_Summary__c": clip("\n".join(errors[:10]), 4000)})])
    for e in errors[:5]:
        print("   ", e)
    print("完了: %s" % ("Success" if not errors else "Partial (%d errors)" % len(errors)))


if __name__ == "__main__":
    main()
