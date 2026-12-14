#!/usr/bin/env python3
"""
企業マスター作成スクリプト（job-scout拡張 Step 1）

入力:
  data/unicorns_cbinsights.tsv   CB Insightsのユニコーン一覧をコピペしたもの（タブ区切り・ヘッダーなしでOK）
                                  列: 企業名, 評価額($B), 追加日, 国, 都市, 業種, 投資家
  data/company_overrides.csv     手動補正（国の修正・除外など）
  CompaniesMarketCap の全上場企業CSV（自動ダウンロード）

出力:
  data/public_companies_raw.csv  ダウンロードした上場企業CSV（そのまま保存）
  data/companies_master.csv      米国・欧州の$1B以上企業（ユニコーン＋上場）

使い方:
  python3 build_company_master.py              # ダウンロードしてから作成
  python3 build_company_master.py --no-download  # 保存済みCSVを使って作成
  python3 build_company_master.py --extra-countries Israel Canada  # 対象国を追加
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
UNICORN_TSV = DATA / "unicorns_cbinsights.tsv"
OVERRIDES_CSV = DATA / "company_overrides.csv"
PUBLIC_RAW = DATA / "public_companies_raw.csv"
MASTER_CSV = DATA / "companies_master.csv"

CMC_URL = "https://companiesmarketcap.com/?download=csv"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

MIN_USD = 1_000_000_000

US = {"United States", "USA", "US"}
EUROPE = {
    "United Kingdom", "UK", "Ireland", "Germany", "France", "Netherlands",
    "Belgium", "Luxembourg", "Switzerland", "Austria", "Italy", "Spain",
    "Portugal", "Sweden", "Norway", "Denmark", "Finland", "Iceland",
    "Estonia", "Latvia", "Lithuania", "Poland", "Czech Republic", "Czechia",
    "Slovakia", "Hungary", "Romania", "Bulgaria", "Greece", "Croatia",
    "Slovenia", "Malta", "Cyprus", "Liechtenstein", "Monaco", "Ukraine",
    "Jersey", "Guernsey", "Isle of Man", "Gibraltar", "Serbia",
}
COUNTRY_ALIASES = {"USA": "United States", "US": "United States",
                   "UK": "United Kingdom", "Czechia": "Czech Republic"}

# 名寄せ用に落とす法人格・一般語
SUFFIXES = [
    "incorporated", "inc", "corporation", "corp", "company", "co",
    "limited", "ltd", "plc", "llc", "lp", "ag", "se", "sa", "nv", "bv",
    "spa", "ab", "asa", "oyj", "as", "gmbh", "holdings", "holding",
    "group", "the", "technologies", "technology", "international",
]
SUFFIX_RE = re.compile(r"\b(" + "|".join(SUFFIXES) + r")\b")


def norm_key(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[.,'’()]", " ", s)
    s = SUFFIX_RE.sub(" ", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    if not s:  # 社名が一般語だけの場合（例: "Labs"）は記号除去のみで返す
        s = re.sub(r"[^a-z0-9]+", "", name.lower())
    return s


def name_tokens(name: str) -> list:
    s = name.lower().replace("&", " and ")
    words = [w for w in re.split(r"[^a-z0-9]+", s) if w]
    kept = [w for w in words if w not in SUFFIXES]
    return kept or words


def norm_country(c: str) -> str:
    c = (c or "").strip()
    return COUNTRY_ALIASES.get(c, c)


def region_of(country: str, extra: set) -> str | None:
    if country in US:
        return "US"
    if country in EUROPE:
        return "Europe"
    if country in extra:
        return "Other"
    return None


def parse_usd_billions(text: str) -> float | None:
    m = re.search(r"[\d.]+", (text or "").replace(",", ""))
    return float(m.group()) if m else None


# ---------- 手動補正 ----------
def load_overrides() -> dict:
    """name(正規化キー) -> {field: value}"""
    ov = {}
    if not OVERRIDES_CSV.exists():
        return ov
    with OVERRIDES_CSV.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            name = (row.get("company") or "").strip()
            if not name or name.startswith("#"):
                continue
            ov.setdefault(norm_key(name), {})[row["field"].strip()] = row["value"].strip()
    return ov


def apply_overrides(rec: dict, ov: dict) -> dict | None:
    o = ov.get(rec["key"])
    if not o:
        return rec
    if o.get("exclude", "").lower() in {"1", "true", "yes"}:
        return None
    if o.get("distinct", "").lower() in {"1", "true", "yes"}:
        rec["distinct"] = True
    for field in ("country", "city", "valuation_usd_b", "status", "note"):
        if field in o:
            rec[field] = o[field]
    return rec


# ---------- ユニコーン ----------
def load_unicorns(extra: set, ov: dict) -> tuple[list, dict]:
    stats = {"rows": 0, "dup": 0, "out_of_region": 0, "below_1b": 0,
             "excluded": 0, "bad_rows": 0}
    if not UNICORN_TSV.exists():
        sys.exit(f"[ERROR] {UNICORN_TSV} がありません。README の手順で作成してください。")
    seen, out = set(), []
    with UNICORN_TSV.open(encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            cols = [c.strip() for c in line.rstrip("\n").split("\t")]
            if cols[0].lower() in {"company", "name"}:
                continue  # ヘッダー行
            stats["rows"] += 1
            if len(cols) < 4:
                stats["bad_rows"] += 1
                continue
            cols += [""] * (7 - len(cols))
            name, val, joined, country, city, industry, investors = cols[:7]
            rec = {
                "company": name, "key": norm_key(name), "tokens": name_tokens(name), "type": "unicorn",
                "country": norm_country(country), "city": city,
                "valuation_usd_b": parse_usd_billions(val),
                "as_of": joined, "industry": industry, "ticker": "",
                "investors": investors, "status": "active", "note": "",
            }
            if rec["key"] in seen:
                stats["dup"] += 1
                continue
            seen.add(rec["key"])
            rec = apply_overrides(rec, ov)
            if rec is None:
                stats["excluded"] += 1
                continue
            rec["country"] = norm_country(rec["country"])
            v = rec["valuation_usd_b"]
            v = float(v) if v not in (None, "") else None
            rec["valuation_usd_b"] = v
            if v is None or v < 1:
                stats["below_1b"] += 1
                continue
            reg = region_of(rec["country"], extra)
            if not reg:
                stats["out_of_region"] += 1
                continue
            rec["region"] = reg
            out.append(rec)
    return out, stats


# ---------- 上場企業 ----------
def download_public():
    DATA.mkdir(exist_ok=True)
    req = urllib.request.Request(CMC_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
    if b"," not in body[:200]:
        sys.exit("[ERROR] CSVではない応答でした。ブラウザで CMC_URL を開いて手動保存してください。")
    PUBLIC_RAW.write_bytes(body)
    print(f"[OK] 上場企業CSVを保存: {PUBLIC_RAW} ({len(body):,} bytes)")


def pick(header: list, *cands) -> int:
    low = [h.lower().strip() for h in header]
    for c in cands:
        for i, h in enumerate(low):
            if h == c:
                return i
    for c in cands:
        for i, h in enumerate(low):
            if c in h:
                return i
    raise KeyError(f"列が見つかりません: {cands} / header={header}")


def load_public(extra: set, ov: dict) -> tuple[list, dict]:
    stats = {"rows": 0, "out_of_region": 0, "below_1b": 0, "excluded": 0, "dup": 0}
    with PUBLIC_RAW.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = next(reader)
        i_name = pick(header, "name")
        i_sym = pick(header, "symbol", "ticker")
        i_cap = pick(header, "marketcap", "market cap")
        i_cty = pick(header, "country")
        as_of = dt.date.fromtimestamp(PUBLIC_RAW.stat().st_mtime).isoformat()
        seen, out = set(), []
        for row in reader:
            if len(row) <= max(i_name, i_sym, i_cap, i_cty):
                continue
            stats["rows"] += 1
            try:
                cap = float(row[i_cap])
            except ValueError:
                continue
            if cap < MIN_USD:
                stats["below_1b"] += 1
                continue
            name = row[i_name].strip()
            rec = {
                "company": name, "key": norm_key(name), "tokens": name_tokens(name), "type": "public",
                "country": norm_country(row[i_cty]), "city": "",
                "valuation_usd_b": round(cap / 1e9, 2), "as_of": as_of,
                "industry": "", "ticker": row[i_sym].strip(),
                "investors": "", "status": "active", "note": "",
            }
            if rec["key"] in seen:   # 同一企業の複数銘柄（例: GOOG/GOOGL）
                stats["dup"] += 1
                continue
            seen.add(rec["key"])
            rec = apply_overrides(rec, ov)
            if rec is None:
                stats["excluded"] += 1
                continue
            reg = region_of(rec["country"], extra)
            if not reg:
                stats["out_of_region"] += 1
                continue
            rec["region"] = reg
            out.append(rec)
    return out, stats


# ---------- 統合 ----------
FIELDS = [
    "company", "type", "region", "europe_priority", "country", "city",
    "valuation_usd_b", "as_of", "industry", "ticker", "investors",
    "status", "note",
    # 以下は Step 2（ATS判定）で埋める列
    "careers_url", "ats", "ats_slug", "ats_status", "ats_checked_at",
]


def add_note(rec: dict, text: str):
    rec["note"] = (rec["note"] + " / " if rec["note"] else "") + text


def merge(unicorns: list, public: list) -> tuple[list, int, int]:
    by_key = {p["key"]: p for p in public}
    merged = list(public)
    overlap = maybe = 0
    for u in unicorns:
        if u["key"] in by_key:
            # 上場済みのユニコーン → 上場側を採用し、メモだけ残す
            add_note(by_key[u["key"]], "CB Insightsのユニコーン一覧にも掲載（上場済みの可能性）")
            overlap += 1
            continue
        # 表記ゆれ（例: Circle / Circle Internet Group）は自動削除せず要確認にする
        if len(u["key"]) >= 4 and not u.get("distinct"):
            ut = u["tokens"]
            hits = [p for p in public if p["region"] == u["region"]
                    and ut[:len(p["tokens"])] == p["tokens"][:len(ut)]]
            if hits:
                add_note(u, "要確認: 上場企業「" + hits[0]["company"] + "」と同一の可能性")
                maybe += 1
        merged.append(u)
    for r in merged:
        r["europe_priority"] = "1" if r["region"] == "Europe" else ""
    merged.sort(key=lambda r: (r["region"] != "Europe", -(r["valuation_usd_b"] or 0)))
    return merged, overlap, maybe


def write_master(rows: list):
    # 既存マスターのATS列は引き継ぐ（再実行してもStep 2の結果を消さない）
    keep = {}
    if MASTER_CSV.exists():
        with MASTER_CSV.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                keep[norm_key(r["company"])] = r
    with MASTER_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            old = keep.get(r["key"], {})
            for c in ("careers_url", "ats", "ats_slug", "ats_status", "ats_checked_at"):
                r.setdefault(c, old.get(c, ""))
            w.writerow(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-download", action="store_true")
    ap.add_argument("--extra-countries", nargs="*", default=[])
    args = ap.parse_args()
    extra = {norm_country(c) for c in args.extra_countries}

    DATA.mkdir(exist_ok=True)
    if not args.no_download:
        download_public()
    elif not PUBLIC_RAW.exists():
        sys.exit(f"[ERROR] {PUBLIC_RAW} がありません。--no-download を外して実行してください。")

    ov = load_overrides()
    unicorns, us = load_unicorns(extra, ov)
    public, ps = load_public(extra, ov)
    rows, overlap, maybe = merge(unicorns, public)
    write_master(rows)

    def count(t, reg):
        return sum(1 for r in rows if r["type"] == t and r["region"] == reg)

    print("\n=== 企業マスター作成結果 ===")
    print(f"ユニコーン: 読込 {us['rows']} / 重複 {us['dup']} / 除外 {us['excluded']} / "
          f"$1B未満・評価額不明 {us['below_1b']} / 対象外地域 {us['out_of_region']} / 不正行 {us['bad_rows']}")
    print(f"上場企業  : 読込 {ps['rows']} / $1B未満 {ps['below_1b']} / 同一企業の別銘柄 {ps['dup']} / "
          f"除外 {ps['excluded']} / 対象外地域 {ps['out_of_region']}")
    print(f"ユニコーンと上場の重複（上場側を採用）: {overlap} / 表記ゆれの要確認: {maybe}")
    print()
    regions = ["Europe", "US"] + (["Other"] if extra else [])
    print(f"{'':10}{'ユニコーン':>10}{'上場':>8}{'合計':>8}")
    for reg in regions:
        u, p = count("unicorn", reg), count("public", reg)
        print(f"{reg:10}{u:>10}{p:>8}{u + p:>8}")
    print(f"{'合計':10}{sum(count('unicorn', r) for r in regions):>10}"
          f"{sum(count('public', r) for r in regions):>8}{len(rows):>8}")
    print(f"\n[OK] 出力: {MASTER_CSV}")


if __name__ == "__main__":
    main()
