#!/usr/bin/env python3
"""1) ats_status の内訳  2) 未取得企業が実際に使っているATSを判定"""
from __future__ import annotations
import argparse, collections, csv, pathlib, re, urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = pathlib.Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
OK = ("found_high", "found_manual", "found_medium")

# 既に対応しているもの / していないもの
SUPPORTED = {"greenhouse", "ashby", "lever", "smartrecruiters", "workable",
             "recruitee", "teamtailor", "workday"}
SIGS = [
    ("greenhouse",      r"greenhouse\.io|job-boards\.greenhouse"),
    ("ashby",           r"ashbyhq\.com"),
    ("lever",           r"lever\.co"),
    ("smartrecruiters", r"smartrecruiters\.com"),
    ("workable",        r"workable\.com"),
    ("recruitee",       r"recruitee\.com"),
    ("teamtailor",      r"teamtailor\.com"),
    ("workday",         r"myworkdayjobs\.com|wd\d+\.myworkday"),
    # --- 未対応 ---
    ("successfactors",  r"successfactors\.com|career\d?\.sap|jobs\.sap\.com"),
    ("phenom",          r"phenompeople\.com|/api/apply/v2/jobs|cdn\.phenom"),
    ("icims",           r"icims\.com"),
    ("taleo",           r"taleo\.net"),
    ("oraclecloud",     r"oraclecloud\.com/hcmUI|fa-[a-z0-9]+\.oraclecloud"),
    ("avature",         r"avature\.net"),
    ("eightfold",       r"eightfold\.ai"),
    ("personio",        r"jobs\.personio\.(?:de|com)"),
    ("csod",            r"csod\.com"),
    ("jobvite",         r"jobvite\.com"),
    ("bamboohr",        r"bamboohr\.com"),
    ("pinpoint",        r"pinpointhq\.com"),
    ("rippling",        r"ats\.rippling\.com"),
    ("dayforce",        r"dayforcehcm\.com"),
    ("paylocity",       r"paylocity\.com/recruiting"),
    ("ultipro",         r"ultipro\.com"),
    ("breezy",          r"breezy\.hr"),
    ("jazzhr",          r"applytojob\.com|jazz\.co"),
    ("join",            r"join\.com"),
    ("heyjobs",         r"heyjobs\.co"),
]


def fetch(url):
    try:
        req = urllib.request.Request(url, headers=UA)
        return urllib.request.urlopen(req, timeout=12).read(400_000).decode("utf-8", "replace")
    except Exception:
        return ""


def classify(row):
    name = row["company"]
    urls = []
    cu = (row.get("careers_url") or "").strip()
    if cu.startswith("http"):
        urls.append(cu)
        m = re.match(r"(https?://[^/]+)", cu)
        if m:
            root = m.group(1)
            urls += [root + p for p in ("/careers", "/en/careers", "/jobs", "/careers/jobs")]
    if not urls:
        return name, "no-url", ""
    html = ""
    for u in urls[:3]:
        html += fetch(u)
        if len(html) > 50_000:
            break
    if not html:
        return name, "fetch-fail", ""
    for key, pat in SIGS:
        m = re.search(pat, html, re.I)
        if m:
            return name, key, m.group(0)[:40]
    return name, "unknown", ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=150)
    ap.add_argument("--status", default="error,not_found,")
    ap.add_argument("--region", default="")
    args = ap.parse_args()

    rows = list(csv.DictReader(open(BASE/"data"/"companies_master.csv", encoding="utf-8-sig")))

    cnt = collections.Counter((r.get("ats_status") or "(empty)").strip() or "(empty)" for r in rows)
    print(f"=== ats_status の内訳（全{len(rows)}社）===")
    for k, v in cnt.most_common():
        mark = " <- 取得できている" if k in OK else ""
        print(f"  {k:16} {v:5}{mark}")
    fetched = sum(v for k, v in cnt.items() if k in OK)
    print(f"  取得できている合計: {fetched} / {len(rows)} = {fetched/len(rows)*100:.1f}%")

    want = {s.strip() or "(empty)" for s in args.status.split(",")}
    pool = [r for r in rows
            if ((r.get("ats_status") or "").strip() or "(empty)") in want
            and (not args.region or (r.get("region") or "") == args.region)]
    has_url = [r for r in pool if (r.get("careers_url") or "").startswith("http")]
    print(f"\n対象 {len(pool)} 社 / うち careers_url あり {len(has_url)} 社")
    sample = has_url[:args.limit]
    print(f"{len(sample)} 社を判定中...\n")

    res = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for name, key, ev in ex.map(classify, sample):
            res.append((name, key, ev))

    tally = collections.Counter(k for _, k, _ in res)
    print("=== 実際に使っているATS ===")
    for k, v in tally.most_common():
        tag = "対応済み" if k in SUPPORTED else ("—" if k in ("unknown","no-url","fetch-fail") else "★未対応")
        print(f"  {k:16} {v:4}  {tag}")

    print("\n=== ★未対応の内訳（例）===")
    for k, _ in tally.most_common():
        if k in SUPPORTED or k in ("unknown", "no-url", "fetch-fail"):
            continue
        names = [n for n, kk, _ in res if kk == k][:8]
        print(f"  {k:16} {', '.join(names)}")


if __name__ == "__main__":
    main()
