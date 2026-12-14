#!/usr/bin/env python3
"""Probe ATS boards for a candidate list, print hits, optionally add to master."""
from __future__ import annotations
import argparse, csv, datetime, json, pathlib, urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

CANDIDATES = {
 # --- Denmark / Copenhagen ---
 "Templafy": ("Europe","Denmark",["templafy"]),
 "Corti": ("Europe","Denmark",["corti"]),
 "Podimo": ("Europe","Denmark",["podimo"]),
 "Dixa": ("Europe","Denmark",["dixa"]),
 "Famly": ("Europe","Denmark",["famly"]),
 "Siteimprove": ("Europe","Denmark",["siteimprove"]),
 "Monta": ("Europe","Denmark",["monta"]),
 "Ageras": ("Europe","Denmark",["ageras"]),
 "Trustpilot": ("Europe","Denmark",["trustpilot","trustpilotgroup"]),
 "Lunar": ("Europe","Denmark",["lunarway","lunar-way","lunargroup"]),
 # --- Sweden / Stockholm ---
 "Truecaller": ("Europe","Sweden",["truecaller"]),
 "Tink": ("Europe","Sweden",["tink","tinkab"]),
 "Einride": ("Europe","Sweden",["einride"]),
 "Northvolt": ("Europe","Sweden",["northvolt"]),
 "Mentimeter": ("Europe","Sweden",["mentimeter"]),
 "Instabee": ("Europe","Sweden",["instabee","budbee"]),
 "Anyfin": ("Europe","Sweden",["anyfin"]),
 "Doconomy": ("Europe","Sweden",["doconomy"]),
 "Sinch": ("Europe","Sweden",["sinch"]),
 "Storytel": ("Europe","Sweden",["storytel"]),
 "Funnel": ("Europe","Sweden",["funnel","funnelio"]),
 "Quinyx": ("Europe","Sweden",["quinyx"]),
 "Oneflow": ("Europe","Sweden",["oneflow"]),
 "Detectify": ("Europe","Sweden",["detectify"]),
 "Trustly": ("Europe","Sweden",["trustly"]),
 "Kivra": ("Europe","Sweden",["kivra"]),
 "Klarna": ("Europe","Sweden",["klarna","klarnagroup","klarnaab"]),
 "VOI Technology": ("Europe","Sweden",["voitechnology","voi-technology","voiscooters","voitech"]),
 "Kry": ("Europe","Sweden",["kryinternational","kry-international","livihealth"]),
 # --- Norway ---
 "Tibber": ("Europe","Norway",["tibber"]),
 "Cognite": ("Europe","Norway",["cognite"]),
 # --- Netherlands / Amsterdam ---
 "Picnic": ("Europe","Netherlands",["picnic","picnicsupermarket"]),
 "Otrium": ("Europe","Netherlands",["otrium"]),
 "Bitvavo": ("Europe","Netherlands",["bitvavo"]),
 "Silverflow": ("Europe","Netherlands",["silverflow"]),
 "Catawiki": ("Europe","Netherlands",["catawiki"]),
 "Bynder": ("Europe","Netherlands",["bynder"]),
 "Tiqets": ("Europe","Netherlands",["tiqets"]),
 "Just Eat Takeaway": ("Europe","Netherlands",["justeattakeaway","takeaway","justeat"]),
 "Framer": ("Europe","Netherlands",["framerhq","framer-com","framercom"]),
 "Backbase": ("Europe","Netherlands",["backbasebv","backbase-com"]),
 # --- Ireland / Dublin ---
 "Stripe": ("US","Ireland",["stripe"]),
 "Intercom": ("US","Ireland",["intercom"]),
 "Workhuman": ("Europe","Ireland",["workhuman"]),
 "Wayflyer": ("Europe","Ireland",["wayflyer"]),
 "Tines": ("Europe","Ireland",["tines"]),
 "Fenergo": ("Europe","Ireland",["fenergo"]),
 "Flipdish": ("Europe","Ireland",["flipdish"]),
}

ENDPOINTS = [
 ("ashby",           "https://api.ashbyhq.com/posting-api/job-board/{s}",            "jobs",   "title"),
 ("greenhouse",      "https://boards-api.greenhouse.io/v1/boards/{s}/jobs",          "jobs",   "title"),
 ("lever",           "https://api.lever.co/v0/postings/{s}?mode=json",               None,     "text"),
 ("teamtailor",      "https://{s}.teamtailor.com/jobs.json",                         "jobs",   "title"),
 ("recruitee",       "https://{s}.recruitee.com/api/offers/",                        "offers", "title"),
 ("smartrecruiters", "https://api.smartrecruiters.com/v1/companies/{s}/postings",    "content","name"),
 ("workable",        "https://apply.workable.com/api/v1/widget/accounts/{s}?details=true","jobs","title"),
]


def probe(slug):
    out = []
    for ats, tmpl, key, tkey in ENDPOINTS:
        try:
            raw = urllib.request.urlopen(
                urllib.request.Request(tmpl.format(s=slug), headers=UA), timeout=12).read()
            d = json.loads(raw)
            jobs = d if isinstance(d, list) else (d.get(key) or [])
            if len(jobs) >= 3:
                titles = [str(j.get(tkey, ""))[:40] for j in jobs[:3]]
                out.append((ats, slug, len(jobs), titles))
        except Exception:
            pass
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write hits into companies_master.csv")
    args = ap.parse_args()

    base = pathlib.Path(__file__).resolve().parent
    mp = base / "data" / "companies_master.csv"
    rows = list(csv.DictReader(open(mp, encoding="utf-8-sig")))
    hdr = list(rows[0].keys())
    have = {r["company"].strip().lower(): r for r in rows}

    chosen = {}
    for name, (region, country, slugs) in CANDIDATES.items():
        hits = []
        for s in slugs:
            hits += probe(s)
        if not hits:
            print(f"--  {name:22} なし")
            continue
        hits.sort(key=lambda h: -h[2])
        ats, slug, n, titles = hits[0]
        chosen[name] = (region, country, ats, slug)
        extra = f"  (+{len(hits)-1} 他候補)" if len(hits) > 1 else ""
        print(f"OK  {name:22} {ats}:{slug:22} {n:4}件{extra}")
        print(f"        例: {' / '.join(titles)}")

    if not args.apply:
        print(f"\n{len(chosen)} 社ヒット。中身を確認して問題なければ --apply で追加。")
        return

    today = datetime.date.today().isoformat()
    added = updated = 0
    for name, (region, country, ats, slug) in chosen.items():
        r = have.get(name.strip().lower())
        if r is None:
            r = {k: "" for k in hdr}
            r["company"], r["region"], r["country"] = name, region, country
            r["type"] = "unicorn"
            rows.append(r); added += 1
        else:
            updated += 1
        r["ats"], r["ats_slug"] = ats, slug
        r["ats_status"], r["ats_checked_at"] = "found_manual", today

    with open(mp, "w", newline="", encoding="utf-8") as f:   # BOMなし
        w = csv.DictWriter(f, fieldnames=hdr); w.writeheader(); w.writerows(rows)
    print(f"\n新規追加 {added} / 既存更新 {updated} / 合計 {len(rows)} 社")


if __name__ == "__main__":
    main()
