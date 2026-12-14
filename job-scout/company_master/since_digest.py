#!/usr/bin/env python3
"""Send every role first seen on/after a given date (catch-up for missed days)."""
from __future__ import annotations
import argparse, csv, html as htmllib, json, pathlib, smtplib, ssl, sys, time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

BASE = pathlib.Path(__file__).resolve().parent
CURRENT_CSV = BASE / "data" / "jobs_current.csv"
SEEN_JSON = BASE / "data" / "jobs_seen.json"
CONFIG = BASE / "config.json"


def pick(row, *names):
    for n in names:
        for k in row:
            if k.strip().lower() == n:
                return (row[k] or "").strip()
    return ""


def smtp_connect():
    try:
        return smtplib.SMTP_SSL("smtp.gmail.com", 465,
                                context=ssl.create_default_context(), timeout=30)
    except OSError as e:
        print("     465 blocked (%s) - falling back to 587" % e)
        s = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
        s.ehlo(); s.starttls(context=ssl.create_default_context()); s.ehlo()
        return s


def send(cfg, subject, body_html, text, attach_bytes, attach_name):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = "Job Scout <%s>" % cfg["gmail_user"]
    msg["To"] = cfg["mail_to"]
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=cfg["gmail_user"].split("@")[-1])
    msg.set_content(text[:50000])
    msg.add_alternative(body_html, subtype="html")
    if attach_bytes:
        msg.add_attachment(attach_bytes, maintype="text", subtype="csv",
                           filename=attach_name)
    last = None
    for i in range(1, 5):
        try:
            with smtp_connect() as s:
                s.login(cfg["gmail_user"], cfg["gmail_app_password"])
                s.send_message(msg)
            return True
        except OSError as e:
            last = e
            if i < 4:
                wait = 60 * i
                print("[WARN] send failed (%s). Retry %d/4 in %ds" % (e, i, wait))
                time.sleep(wait)
    raise last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="YYYY-MM-DD (inclusive)")
    ap.add_argument("--min-score", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not CURRENT_CSV.exists():
        sys.exit("data/jobs_current.csv not found - run fetch_jobs.py first")
    if not SEEN_JSON.exists():
        sys.exit("data/jobs_seen.json not found")

    seen = json.loads(SEEN_JSON.read_text(encoding="utf-8"))
    by_url = {}
    for k, v in seen.items():
        u = k.split("|", 1)[1] if "|" in k else k
        by_url[u] = str(v)[:10]

    rows = list(csv.DictReader(open(CURRENT_CSV, encoding="utf-8-sig")))
    hdr = list(rows[0].keys())

    hits, nodate = [], 0
    for r in rows:
        url = pick(r, "url", "link", "job_url", "absolute_url")
        d = by_url.get(url)
        if not d:
            nodate += 1
            continue
        if d < args.since:
            continue
        try:
            sc = int(pick(r, "score") or 0)
        except ValueError:
            sc = 0
        if sc < args.min_score:
            continue
        hits.append((sc, d, r))

    hits.sort(key=lambda x: (-x[0], x[1]))
    print("jobs_current.csv: %d roles / since %s: %d / 日付不明で除外: %d"
          % (len(rows), args.since, len(hits), nodate))

    if not hits:
        print("nothing to send")
        return

    parts = [
        "<div style='font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;"
        "max-width:860px;margin:0 auto;color:#1a1a1a'>",
        "<h2 style='margin:0 0 4px'>Roles first seen since %s</h2>" % htmllib.escape(args.since),
        "<p style='color:#666;margin:0 0 20px;font-size:13px'>%d roles. "
        "Catch-up for the days the daily run was down.</p>" % len(hits),
        "<table style='width:100%;border-collapse:collapse;font-size:14px'>",
    ]
    text_lines = ["Roles first seen since %s  (%d)" % (args.since, len(hits)), ""]

    for sc, d, r in hits:
        comp = pick(r, "company")
        title = pick(r, "title")
        loc = pick(r, "location")
        url = pick(r, "url", "link", "job_url", "absolute_url")
        val = pick(r, "valuation_usd_b")
        why = pick(r, "reasons", "why", "reason", "score_reason", "notes")
        titlehtml = ("<a href='%s' style='color:#0b5cad;text-decoration:none'>%s</a>"
                     % (htmllib.escape(url), htmllib.escape(title))) if url else htmllib.escape(title)
        parts.append(
            "<tr style='border-bottom:1px solid #f0f0f0'>"
            "<td style='padding:8px 10px 8px 0;width:44px;vertical-align:top;"
            "font-weight:600;color:#0b5cad'>%s</td>"
            "<td style='padding:8px 0;vertical-align:top'>"
            "<div style='font-weight:600'>%s%s</div><div>%s</div>"
            "<div style='color:#777;font-size:12px;margin-top:2px'>%s"
            "<span style='color:#aaa'> &middot; 初検知 %s</span></div>%s</td></tr>"
            % (sc, htmllib.escape(comp),
               (" <span style='color:#999;font-weight:400;font-size:12px'>$%sB</span>" % val) if val else "",
               titlehtml, htmllib.escape(loc[:90]), d,
               ("<div style='color:#999;font-size:11px;margin-top:2px'>%s</div>"
                % htmllib.escape(why[:140])) if why else ""))
        text_lines.append("  [%3d] %s - %s (%s)  初検知 %s" % (sc, comp, title, loc[:50], d))
        if url:
            text_lines.append("        %s" % url)

    parts.append("</table></div>")
    body_html = "\n".join(parts)
    text = "\n".join(text_lines)

    out = BASE / "data" / "jobs_since.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["first_seen"] + hdr)
        w.writeheader()
        for sc, d, r in hits:
            row = dict(r); row["first_seen"] = d
            w.writerow(row)
    print("wrote %s" % out)

    if args.dry_run:
        print(text)
        print("\n[dry-run] not sent")
        return

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    subject = "[Job Scout] Catch-up since %s - %d roles" % (args.since, len(hits))
    send(cfg, subject, body_html, text, out.read_bytes(), out.name)
    print("[OK] Email sent to %s  (%d roles)" % (cfg["mail_to"], len(hits)))


if __name__ == "__main__":
    main()
