#!/usr/bin/env python3
"""Show, per company, how many jobs survive each filter stage."""
from __future__ import annotations
import csv, json, pathlib, re, urllib.request

BASE = pathlib.Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

src = (BASE / "fetch_jobs.py").read_text(encoding="utf-8")
end = re.search(r"^GBP_RE\s*=.*$", src, re.M).end()
ns = {"__file__": str(BASE / "fetch_jobs.py")}
exec(compile(src[:end], "consts", "exec"), ns)
INC, EXC, LOC = ns["TITLE_INCLUDE"], ns["TITLE_EXCLUDE"], ns["LOCATION_RE"]

NORDIC = re.compile(r"stockholm|k(?:\u00f8|o)benhavn|copenhagen|oslo|helsinki|"
                    r"g(?:\u00f6|o)teborg|malm(?:\u00f6|o)|aarhus|sweden|denmark|"
                    r"norway|finland", re.I)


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
        if ats == "teamtailor":
            d = json.loads(urllib.request.urlopen(urllib.request.Request(
                f"https://{slug}.teamtailor.com/jobs.json", headers=UA), timeout=25).read())
            return [(j.get("title",""), str(j.get("locations",""))) for j in d.get("jobs",[])]
    except Exception as e:
        return f"ERROR {type(e).__name__}"
    return f"unsupported:{ats}"


rows = list(csv.DictReader(open(BASE/"data"/"companies_master.csv", encoding="utf-8-sig")))
WANT = ["Spotify","Legora","Lovable","Epidemic Sound","Neko Health","Pleo","Mollie",
        "bunq","Adyen","Celonis","Parloa","GetYourGuide","Moss","N26","Trustpilot",
        "Truecaller","Trustly","Cognite","Mentimeter","Stripe","Intercom","Tines",
        "Catawiki","Bynder","Enpal","Taxfix","Forto"]

print(f"{'company':20} {'ATS':26} {'total':>6} {'title':>6} {'loc':>5} {'both':>5} {'nordic':>7}")
print("-" * 82)
for name in WANT:
    hit = [r for r in rows if r["company"].strip().lower() == name.lower()]
    if not hit:
        print(f"{name:20} (not in master)"); continue
    r = hit[0]
    ats, slug = (r.get("ats") or "").strip(), (r.get("ats_slug") or "").strip()
    if not ats:
        print(f"{name:20} (no ATS, status={r.get('ats_status')})"); continue
    jobs = board(ats, slug)
    if isinstance(jobs, str):
        print(f"{name:20} {ats+':'+slug:26} {jobs}"); continue
    t_ok = [(t,l) for t,l in jobs if INC.search(t) and not EXC.search(t)]
    l_ok = [(t,l) for t,l in jobs if LOC.search(l or "")]
    both = [(t,l) for t,l in t_ok if LOC.search(l or "")]
    nord = [(t,l) for t,l in jobs if NORDIC.search(l or "")]
    print(f"{name:20} {ats+':'+slug:26} {len(jobs):6} {len(t_ok):6} {len(l_ok):5} {len(both):5} {len(nord):7}")
    for t,l in both[:3]:
        print(f"      -> {t[:54]:56} | {l[:28]}")
