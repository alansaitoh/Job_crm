#!/usr/bin/env python3
"""Send every current matching role in the chosen cities (not just new ones)."""
from __future__ import annotations
import argparse, csv, html as htmllib, json, pathlib, re, smtplib, ssl, sys, time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

BASE = pathlib.Path(__file__).resolve().parent
CURRENT_CSV = BASE / "data" / "jobs_current.csv"
CONFIG = BASE / "config.json"

CITY_PATTERNS = {
    "Copenhagen": r"copenhagen|k(?:\u00f8|o)benhavn",
    "Stockholm":  r"stockholm",
    "Berlin":     r"berlin",
    "Dublin":     r"dublin",
    "Amsterdam":  r"amsterdam",
    "Munich":     r"munich|m(?:\u00fc|u)nchen",
    "Oslo":       r"\boslo\b",
    "Helsinki":   r"helsinki",
    "Paris":      r"\bparis\b",
    "Barcelona":  r"barcelona",
    "Madrid":     r"madrid",
    "London":     r"\blondon\b",
}

ALL_KEY = "All locations"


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
        print(f"     465 blocked ({e}) - falling back to 587")
        s = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
        s.ehlo(); s.starttls(context=ssl.create_default_context()); s.ehlo()
        return s


def send(cfg, subject, body_html, text, attach_bytes, attach_name):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"Job Scout <{cfg['gmail_user']}>"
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
                print(f"[WARN] send failed ({e}). Retry {i}/4 in {wait}s")
                time.sleep(wait)
    raise last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cities", default="Copenhagen,Stockholm,Berlin,Dublin,Amsterdam",
                    help="comma-separated; see CITY_PATTERNS. 'all' = no location filter")
    ap.add_argument("--min-score", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    patterns = dict(CITY_PATTERNS)
    if args.cities.strip().lower() == "all":
        cities = [ALL_KEY]
        patterns[ALL_KEY] = r""
    else:
        cities = [c.strip() for c in args.cities.split(",") if c.strip()]
        unknown = [c for c in cities if c not in patterns]
        if unknown:
            sys.exit(f"unknown city: {unknown} (available: {', '.join(CITY_PATTERNS)})")

    if not CURRENT_CSV.exists():
        sys.exit("data/jobs_current.csv not found - run fetch_jobs.py first")

    rows = list(csv.DictReader(open(CURRENT_CSV, encoding="utf-8-sig")))
    print(f"jobs_current.csv: {len(rows)} roles")

    buckets, seen = {}, set()
    for city in cities:
        pat = re.compile(patterns[city], re.I)
        hits = []
        for r in rows:
            loc = pick(r, "location")
            if not pat.search(loc):
                continue
            try:
                sc = int(pick(r, "score") or 0)
            except ValueError:
                sc = 0
            if sc < args.min_score:
                continue
            key = (pick(r, "company"), pick(r, "title"))
            hits.append((sc, r))
            seen.add(key)
        hits.sort(key=lambda x: -x[0])
        buckets[city] = hits
        print(f"  {city:12} {len(hits)}")

    total = sum(len(v) for v in buckets.values())
    if total == 0:
        print("no roles matched - nothing sent")
        return

    parts = [
        "<div style='font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;"
        "max-width:860px;margin:0 auto;color:#1a1a1a'>",
        f"<h2 style='margin:0 0 4px'>All current roles &mdash; {', '.join(cities)}</h2>",
        f"<p style='color:#666;margin:0 0 20px;font-size:13px'>"
        f"{total} roles from {len(rows)} matching postings. "
        f"This is a full list, not a daily diff.</p>",
    ]
    text_lines = [f"All current roles - {', '.join(cities)}", ""]

    for city in cities:
        hits = buckets[city]
        if not hits:
            continue
        parts.append(
            f"<h3 style='margin:26px 0 8px;padding-bottom:6px;"
            f"border-bottom:2px solid #e5e5e5'>{htmllib.escape(city)} "
            f"<span style='color:#888;font-weight:400;font-size:14px'>"
            f"({len(hits)})</span></h3>")
        parts.append("<table style='width:100%;border-collapse:collapse;font-size:14px'>")
        text_lines.append(f"== {city} ({len(hits)}) ==")
        for sc, r in hits:
            comp = pick(r, "company")
            title = pick(r, "title")
            loc = pick(r, "location")
            url = pick(r, "url", "link", "job_url", "absolute_url")
            val = pick(r, "valuation_usd_b")
            why = pick(r, "why", "reason", "score_reason", "notes")
            titlehtml = (f"<a href='{htmllib.escape(url)}' "
                         f"style='color:#0b5cad;text-decoration:none'>"
                         f"{htmllib.escape(title)}</a>") if url else htmllib.escape(title)
            parts.append(
                "<tr style='border-bottom:1px solid #f0f0f0'>"
                f"<td style='padding:8px 10px 8px 0;width:44px;vertical-align:top;"
                f"font-weight:600;color:#0b5cad'>{sc}</td>"
                f"<td style='padding:8px 0;vertical-align:top'>"
                f"<div style='font-weight:600'>{htmllib.escape(comp)}"
                + (f" <span style='color:#999;font-weight:400;font-size:12px'>"
                   f"${val}B</span>" if val else "")
                + f"</div><div>{titlehtml}</div>"
                f"<div style='color:#777;font-size:12px;margin-top:2px'>"
                f"{htmllib.escape(loc[:90])}</div>"
                + (f"<div style='color:#999;font-size:11px;margin-top:2px'>"
                   f"{htmllib.escape(why[:140])}</div>" if why else "")
                + "</td></tr>")
            text_lines.append(f"  [{sc:>3}] {comp} - {title} ({loc[:50]})")
            if url:
                text_lines.append(f"        {url}")
        parts.append("</table>")
        text_lines.append("")

    parts.append("</div>")
    body_html = "\n".join(parts)
    text = "\n".join(text_lines)

    # attachment: the filtered rows only
    out = BASE / "data" / "jobs_cities.csv"
    hdr = list(rows[0].keys())
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=hdr); w.writeheader()
        for city in cities:
            for _, r in buckets[city]:
                w.writerow(r)
    print(f"wrote {out}")

    if args.dry_run:
        print(text)
        print("\n[dry-run] not sent")
        return

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    subject = f"[Job Scout] ALL roles - {', '.join(cities)} - {total} roles"
    send(cfg, subject, body_html, text, out.read_bytes(), out.name)
    print(f"[OK] Email sent to {cfg['mail_to']}  ({total} roles)")


if __name__ == "__main__":
    main()
