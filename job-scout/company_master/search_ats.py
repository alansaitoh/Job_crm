#!/usr/bin/env python3
"""
検索によるATS追加判定（job-scout拡張 Step 2b）

detect_ats.py で「判定できず」になった企業について、人が検索するのと同じように
検索エンジンで「社名 careers」を調べ、検索結果に出てくるATSのURLや採用ページからATSを特定する。

使い方:
  python3 search_ats.py --company "Legora"     # 1社だけ試す（詳細ログ付き）
  python3 search_ats.py                        # ユニコーンの「判定できず」を処理
  python3 search_ats.py --type public          # 上場企業の「判定できず」を処理
  python3 search_ats.py --force                # 検索済みの企業も再検索

検索エンジンに負荷をかけないよう、数秒に1回のペースで検索する。
検索エンジンにブロックされたら自動で停止するので、時間をおいて再実行すれば続きから処理する。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sys
import time
import urllib.parse

import detect_ats as d
from build_company_master import MASTER_CSV, name_tokens, norm_key

SLEEP = 4          # 検索と検索の間隔（秒）
MAX_PAGES = 3      # 検索結果から開く採用ページの最大数
BLOCK_MARKERS = ("anomaly-modal", "bots use DuckDuckGo", "unusual traffic", "captcha")


class Blocked(Exception):
    pass


# ------------------------------------------------------------------ 検索
def _unwrap(href: str) -> str:
    href = htmllib_unescape(href)
    if href.startswith("//"):
        href = "https:" + href
    q = urllib.parse.urlparse(href)
    if "duckduckgo.com" in q.netloc and q.path.startswith("/l/"):
        return urllib.parse.unquote(urllib.parse.parse_qs(q.query).get("uddg", [""])[0])
    if "bing.com" in q.netloc and q.path.startswith("/ck/"):
        return href  # Bingのリダイレクトは解決しない（ATSのURLはタイトル・表示URLから拾う）
    return href


def htmllib_unescape(s: str) -> str:
    import html
    return html.unescape(s or "")


def _strip(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", htmllib_unescape(s))).strip()


def search_ddg(query: str) -> list:
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query, "kl": "uk-en"})
    st, text, _ = d.http(url, browser=True)
    if st in (202, 403, 429) or any(m in (text or "") for m in BLOCK_MARKERS):
        raise Blocked(f"DuckDuckGo HTTP {st}")
    if st != 200:
        return []
    out = []
    for m in re.finditer(r'<a([^>]*class="result__a"[^>]*)>(.*?)</a>', text, re.S):
        h = re.search(r'href="([^"]+)"', m.group(1))
        if h:
            out.append((_unwrap(h.group(1)), _strip(m.group(2))))
    return out


def search_bing(query: str) -> list:
    url = "https://www.bing.com/search?" + urllib.parse.urlencode({"q": query, "setlang": "en-GB", "cc": "GB"})
    st, text, _ = d.http(url, browser=True)
    if st in (403, 429) or any(m in (text or "") for m in BLOCK_MARKERS):
        raise Blocked(f"Bing HTTP {st}")
    if st != 200:
        return []
    out = []
    for block in re.findall(r'<li class="b_algo".*?</li>', text, re.S):
        a = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not a:
            continue
        cite = re.search(r"<cite[^>]*>(.*?)</cite>", block, re.S)
        href = _unwrap(a.group(1))
        shown = _strip(cite.group(1)) if cite else ""
        if "bing.com/ck/" in href and shown:
            href = "https://" + re.sub(r"^https?://", "", shown).replace(" › ", "/").replace("›", "/").replace(" ", "")
        out.append((href, _strip(a.group(2))))
    return out


ENGINES = [("ddg", search_ddg), ("bing", search_bing)]
_dead = set()


def search(query: str) -> list:
    for name, fn in ENGINES:
        if name in _dead:
            continue
        try:
            res = fn(query)
            time.sleep(SLEEP)
            return res
        except Blocked as e:
            print(f"   [注意] {e}：この検索エンジンは今回の実行では使いません")
            _dead.add(name)
    raise Blocked("すべての検索エンジンにブロックされました")


# ------------------------------------------------------------------ 判定
def relevant(company: str, url: str, title: str) -> bool:
    toks = [t for t in name_tokens(company) if len(t) >= 3] or name_tokens(company)
    hay = (url + " " + title).lower()
    hay_compact = re.sub(r"[^a-z0-9]", "", hay)
    return bool(toks) and (toks[0] in hay or "".join(toks) in hay_compact)


def is_careers_page(url: str, title: str) -> bool:
    return bool(re.search(r"career|jobs|join|vacanc|work-with-us|opportunit", url + " " + title, re.I))


def verify(cands: list, company: str) -> tuple[str, str]:
    for ats, slug in cands:
        res = d.CHECKERS[ats](slug, company)
        d.log(f"verify {ats}:{slug} -> {res}")
        if res in ("high", "medium"):
            return ats, slug
    return "", ""


def search_company(company: str) -> dict:
    tried_pages = 0
    unsupported = set()
    careers_url = ""
    for query in (f"{company} careers", f"{company} jobs London"):
        results = search(query)
        d.log(f"search '{query}': {len(results)} 件")
        rel = [(u, t) for u, t in results if relevant(company, u, t)]
        for u, t in rel[:6]:
            d.log(f"  {u[:90]} | {t[:50]}")

        # 1) 検索結果のURLそのものがATSのURL
        cands, uns = d.detect_in_html(" ".join("href=//" + u.split("//", 1)[-1] for u, _ in rel))
        unsupported |= set(uns)
        ats, slug = verify(cands, company)
        if ats:
            return {"ats": ats, "ats_slug": slug, "careers_url": "", "via": "search_url"}

        # 2) 採用ページらしい結果を開いて、中のリンクからATSを探す
        for u, t in rel:
            if tried_pages >= MAX_PAGES or not is_careers_page(u, t) or not u.startswith("http"):
                continue
            tried_pages += 1
            st, html, final = d.http(u, browser=True)
            d.log(f"  open {u[:80]} -> {st}")
            if st != 200:
                continue
            careers_url = careers_url or final
            cands, uns = d.detect_in_html(html + " href=//" + final.split("//", 1)[-1])
            if "teamtailor" in html.lower():   # Teamtailorの独自ドメイン（例: careers.example.com）
                cands.append(("teamtailor", urllib.parse.urlparse(final).netloc))
            unsupported |= set(uns)
            ats, slug = verify(cands, company)
            if ats:
                return {"ats": ats, "ats_slug": slug, "careers_url": final, "via": "search_page"}
    return {"ats": "", "ats_slug": "", "careers_url": careers_url, "unsupported": sorted(unsupported)}


# ------------------------------------------------------------------ 実行
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--company")
    ap.add_argument("--type", choices=["unicorn", "public"], default="unicorn")
    ap.add_argument("--region", choices=["Europe", "US", "Other"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true", help="検索済みの企業も再検索")
    args = ap.parse_args()
    d.VERBOSE = bool(args.company)

    with MASTER_CSV.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        rows = list(reader)
    cache = d.load_cache()
    d.MANUAL.update(d.load_manual())
    today = dt.date.today().isoformat()

    if args.company:
        targets = [r for r in rows if norm_key(r["company"]) == norm_key(args.company)]
        if not targets:
            sys.exit(f"[ERROR] マスターに「{args.company}」がありません")
    else:
        targets = []
        for r in rows:
            c = cache.get(norm_key(r["company"]), {})
            if r["type"] != args.type or (args.region and r["region"] != args.region):
                continue
            if c.get("ats_status") not in ("not_found", "unsupported"):
                continue
            if c.get("searched") and not args.force:
                continue
            targets.append(r)
        targets.sort(key=lambda r: (r["region"] != "Europe", -float(r["valuation_usd_b"] or 0)))
    if args.limit:
        targets = targets[:args.limit]
    print(f"検索対象: {len(targets)} 社（1社あたり約{SLEEP * 2}〜{SLEEP * 2 + 10}秒）")

    found = 0
    try:
        for i, r in enumerate(targets, 1):
            key = norm_key(r["company"])
            started = time.time()
            res = search_company(r["company"])
            c = dict(cache.get(key, {}))
            if res["ats"] or d.LAST_THROTTLE[0] < started:  # アクセス制限を受けた企業は次回も検索する
                c["searched"] = today
            if res["ats"]:
                c.update(ats=res["ats"], ats_slug=res["ats_slug"], ats_status="found_high",
                         reason=f"検索で判定（{res['via']}）", ats_checked_at=today)
                if res["careers_url"]:
                    c["careers_url"] = res["careers_url"]
                found += 1
                mark = "OK "
            else:
                if res.get("careers_url") and not c.get("careers_url"):
                    c["careers_url"] = res["careers_url"]
                if res.get("unsupported") and c.get("ats_status") == "not_found":
                    c.update(ats="unsupported:" + "/".join(res["unsupported"]), ats_status="unsupported",
                             reason="非対応のATS（" + "/".join(res["unsupported"]) + "）※検索で検出")
                mark = "-- "
            cache[key] = c
            print(f"[{i}/{len(targets)}] {mark} {r['company']:<35} "
                  f"{(res['ats'] + ':' + res['ats_slug']) if res['ats'] else ''}")
            if i % 10 == 0:
                d.save_cache(cache)
                d.write_outputs(rows, fields, cache)
    except Blocked as e:
        print(f"\n[停止] {e}。数時間おいてから同じコマンドを再実行すると、続きから処理します。")
    except KeyboardInterrupt:
        print("\n[中断] 途中までの結果を保存します。")
    finally:
        d.save_cache(cache)
        d.write_outputs(rows, fields, cache)
        print(f"\n検索で判定できた企業: {found} 社")
        print(f"[OK] 手動確認リスト: {d.REVIEW_CSV}")


if __name__ == "__main__":
    main()
