#!/usr/bin/env python3
"""
LinkedIn検索リンクの作成（job-scout拡張 Step 4）

自動取得（ATS・採用サイト）でカバーできていない企業について、
「GTM系の職種 × 会社名」のLinkedIn求人検索リンクを作る。
リンクを開いて「アラートを設定」すれば、LinkedInが新着をメールで知らせてくれる。

使い方:
  python3 linkedin_queries.py                      # ユニコーン全部 + 上場企業の上位300社
  python3 linkedin_queries.py --public-top 100     # 上場企業は時価総額の上位100社まで
  python3 linkedin_queries.py --region Europe      # 欧州企業だけ
  open data/linkedin_searches.html                 # リンク集を開く

出力:
  data/linkedin_searches.html   クリックで開ける検索リンク集
  data/linkedin_searches.csv    検索条件の一覧（コピペ用）
  data/not_covered.csv          自動取得でカバーできていない企業の一覧
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import urllib.parse

from build_company_master import DATA, MASTER_CSV, norm_key

CACHE_JSON = DATA / "ats_cache.json"
TARGETS_CSV = DATA / "site_targets.csv"
OUT_HTML = DATA / "linkedin_searches.html"
OUT_CSV = DATA / "linkedin_searches.csv"
NOT_COVERED_CSV = DATA / "not_covered.csv"

COVERED = {"found_high", "found_manual", "found_medium"}

ROLE_TERMS = [
    '"GTM"', '"go-to-market"', '"revenue operations"', '"RevOps"', '"sales operations"',
    '"sales strategy"', '"revenue strategy"', '"commercial planning"', '"business operations"',
    '"BizOps"', '"strategy and operations"', '"strategic finance"', '"sales planning"',
    '"capacity planning"', '"commercial strategy"',
]
EXCLUDE_TERMS = ['engineer', 'intern', '"account executive"', 'recruiter']

LOCATION = "London, England, United Kingdom"
PERIODS = {"day": "r86400", "week": "r604800", "month": "r2592000"}


def role_clause() -> str:
    return "(" + " OR ".join(ROLE_TERMS) + ")"


def company_clause(names: list) -> str:
    quoted = ['"' + n.replace('"', "") + '"' for n in names]
    return "(" + " OR ".join(quoted) + ")"


def build_query(names: list) -> str:
    return f"{role_clause()} AND {company_clause(names)} NOT ({' OR '.join(EXCLUDE_TERMS)})"


def search_url(query: str, period: str) -> str:
    params = {"keywords": query, "location": LOCATION, "f_TPR": PERIODS[period], "sortBy": "DD"}
    return "https://www.linkedin.com/jobs/search/?" + urllib.parse.urlencode(params)


def chunk(names: list, max_chars: int, max_names: int) -> list:
    """会社名のリストを、検索条件の文字数・社数の上限に収まるように分割する"""
    base = len(build_query([]))
    out, cur, cur_len = [], [], base
    for n in names:
        add = len(n) + 6
        if cur and (cur_len + add > max_chars or len(cur) >= max_names):
            out.append(cur)
            cur, cur_len = [], base
        cur.append(n)
        cur_len += add
    if cur:
        out.append(cur)
    return out


def load_active_site_targets() -> set:
    if not TARGETS_CSV.exists():
        return set()
    with TARGETS_CSV.open(newline="", encoding="utf-8-sig") as f:
        return {norm_key(r["company"]) for r in csv.DictReader(f)
                if (r.get("company") or "").strip() and not r["company"].startswith("#")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", choices=["Europe", "US"])
    ap.add_argument("--public-top", type=int, default=300, help="上場企業は時価総額の上位何社まで（0で除外）")
    ap.add_argument("--max-chars", type=int, default=900, help="1検索あたりの最大文字数")
    ap.add_argument("--max-names", type=int, default=20, help="1検索あたりの最大社数")
    ap.add_argument("--period", choices=list(PERIODS), default="week")
    args = ap.parse_args()

    with MASTER_CSV.open(newline="", encoding="utf-8") as f:
        master = list(csv.DictReader(f))
    cache = json.loads(CACHE_JSON.read_text(encoding="utf-8")) if CACHE_JSON.exists() else {}
    site = load_active_site_targets()

    def covered(r):
        k = norm_key(r["company"])
        return cache.get(k, {}).get("ats_status") in COVERED or k in site

    rows = [r for r in master if not covered(r) and (not args.region or r["region"] == args.region)]
    uni = [r for r in rows if r["type"] == "unicorn"]
    pub = sorted([r for r in rows if r["type"] == "public"],
                 key=lambda r: -float(r["valuation_usd_b"] or 0))[:args.public_top]
    groups = []
    for label, lst in [("欧州ユニコーン", [r for r in uni if r["region"] == "Europe"]),
                       ("欧州上場企業", [r for r in pub if r["region"] == "Europe"]),
                       ("米国ユニコーン", [r for r in uni if r["region"] == "US"]),
                       ("米国上場企業", [r for r in pub if r["region"] == "US"])]:
        lst = sorted(lst, key=lambda r: -float(r["valuation_usd_b"] or 0))
        names = list(dict.fromkeys(r["company"] for r in lst))
        if names:
            groups.append((label, names))

    with NOT_COVERED_CSV.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["group", "company", "country", "valuation_usd_b", "ats_status", "reason"])
        for label, names in groups:
            by = {r["company"]: r for r in rows}
            for n in names:
                r = by[n]
                c = cache.get(norm_key(n), {})
                w.writerow([label, n, r["country"], r["valuation_usd_b"], c.get("ats_status", "未判定"),
                            c.get("reason", "")])

    searches = []
    for label, names in groups:
        for i, part in enumerate(chunk(names, args.max_chars, args.max_names), 1):
            q = build_query(part)
            searches.append({"group": label, "no": i, "companies": part, "query": q,
                             "url": search_url(q, args.period)})

    with OUT_CSV.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["group", "no", "companies", "query", "url"])
        for s in searches:
            w.writerow([s["group"], s["no"], " / ".join(s["companies"]), s["query"], s["url"]])

    parts = []
    current = None
    for s in searches:
        if s["group"] != current:
            current = s["group"]
            n = sum(len(x["companies"]) for x in searches if x["group"] == current)
            parts.append(f"<h3>{html.escape(current)}（{n}社）</h3>")
        parts.append(
            f"<p><a href='{html.escape(s['url'])}' target='_blank'>{html.escape(current)} #{s['no']}</a>"
            f"<br><span style='color:#666;font-size:12px'>{html.escape(' / '.join(s['companies']))}</span></p>")
    OUT_HTML.write_text(
        "<html><head><meta charset='utf-8'><title>LinkedIn検索リンク</title></head>"
        "<body style='font-family:Arial;max-width:900px'>"
        f"<h2>LinkedIn検索リンク（ロンドン × GTM系 × 自動取得できない企業）</h2>"
        f"<p>期間: {args.period} ／ 検索 {len(searches)} 件。各リンクを開いて「アラートを設定」すると、"
        f"新着がLinkedInからメールで届きます。</p>" + "".join(parts) + "</body></html>",
        encoding="utf-8")

    total = sum(len(n) for _, n in groups)
    print(f"自動取得でカバーできていない企業: {total} 社 → LinkedIn検索 {len(searches)} 件")
    for label, names in groups:
        print(f"  {label}: {len(names)} 社")
    print(f"[OK] リンク集: {OUT_HTML}")
    print(f"[OK] 対象企業の一覧: {NOT_COVERED_CSV}")


if __name__ == "__main__":
    main()
