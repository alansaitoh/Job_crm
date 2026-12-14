#!/usr/bin/env python3
"""List jobs in target cities that the TITLE filter rejected, with the reason."""
from __future__ import annotations
import csv, json, pathlib, re, urllib.request

BASE = pathlib.Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
src = (BASE / "fetch_jobs.py").read_text(encoding="utf-8")
end = re.search(r"^GBP_RE\s*=.*$", src, re.M).end()
ns = {"__file__": str(BASE / "fetch_jobs.py")}
exec(compile(src[:end], "consts", "exec"), ns)
INC, EXC = ns["TITLE_INCLUDE"], ns["TITLE_EXCLUDE"]

CITY = re.compile(r"stockholm|copenhagen|k(?:\u00f8|o)benhavn|berlin|amsterdam|"
                  r"dublin|munich|m(?:\u00fc|u)nchen|oslo|helsinki", re.I)
# 明らかに対象外の職種はノイズなので最初から除く
NOISE = re.compile(r"engineer|developer|scientist|designer|researcher|architect|"
                   r"intern\b|student|werkstudent|praktik|recruit|talent|legal|"
                   r"counsel|security|support agent|customer support|warehouse|"
                   r"driver|technician|nurse|clinical|physician|medical", re.I)

def board(ats, slug):
    try:
        if ats == "ashby":
            d = json.loads(urllib.request.urlopen(urllib.request.Request(
                f"https://api.ashbyhq.com/posting-api/job-board/{slug}", headers=UA), timeout=25).read())
            return [(j.get("title",""), j.get("location","")) for j in d.get("jobs",[])]
        if ats == "greenhouse":
            d = json.loads(urllib.request.urlopen(urllib.request.Request(
                f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", headers=UA), timeout=25).read())
            return [(j.get("title",""), (j.get("location") or {}).get("name","")) for j in d.get("jobs",[])]
        if ats == "lever":
            d = json.loads(urllib.request.urlopen(urllib.request.Request(
                f"https://api.lever.co/v0/postings/{slug}?mode=json", headers=UA), timeout=25).read())
            return [(j.get("text",""), (j.get("categories") or {}).get("location","")) for j in d]
        if ats == "recruitee":
            d = json.loads(urllib.request.urlopen(urllib.request.Request(
                f"https://{slug}.recruitee.com/api/offers/", headers=UA), timeout=25).read())
            return [(o.get("title",""), o.get("location","")) for o in d.get("offers",[])]
        if ats == "smartrecruiters":
            d = json.loads(urllib.request.urlopen(urllib.request.Request(
                f"https://api.smartrecruiters.com/v1/companies/{slug}/postings", headers=UA), timeout=25).read())
            return [(p.get("name",""), ((p.get("location") or {}).get("city","") or "")) for p in d.get("content",[])]
        if ats == "workable":
            d = json.loads(urllib.request.urlopen(urllib.request.Request(
                f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true", headers=UA), timeout=25).read())
            return [(j.get("title",""), j.get("location","")) for j in d.get("jobs",[])]
    except Exception:
        return []
    return []

rows = list(csv.DictReader(open(BASE/"data"/"companies_master.csv", encoding="utf-8-sig")))
WANT = ["Spotify","Neko Health","Truecaller","Mentimeter","N26","Catawiki","Lovable",
        "Mollie","bunq","Cognite","Trustly","Intercom","Trustpilot","Epidemic Sound",
        "Pleo","Celonis","Parloa","GetYourGuide","Moss","Adyen","Stripe","Bynder"]

for name in WANT:
    hit = [r for r in rows if r["company"].strip().lower() == name.lower()]
    if not hit: continue
    r = hit[0]
    ats, slug = (r.get("ats") or "").strip(), (r.get("ats_slug") or "").strip()
    if not ats: continue
    out = []
    for t, l in board(ats, slug):
        if not CITY.search(l or ""): continue
        if NOISE.search(t): continue
        if INC.search(t) and not EXC.search(t): continue
        e = EXC.search(t)
        why = f"EXCLUDE '{e.group(0)}'" if e else "INCLUDE なし"
        out.append(f"      {t[:58]:60} | {(l or '')[:24]:26} | {why}")
    if out:
        print(f"\n=== {name} ({len(out)}) ===")
        print("\n".join(out[:25]))
