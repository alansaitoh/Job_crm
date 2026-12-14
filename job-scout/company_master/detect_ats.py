#!/usr/bin/env python3
"""
ATS判定スクリプト（job-scout拡張 Step 2）

companies_master.csv の各社について、求人を取得できる採用管理システム(ATS)と識別子を特定する。

判定の流れ（1社ごと）:
  A. 公式サイトから判定: Wikidataで公式サイトを取得 → トップページと採用ページのリンク先からATSを検出 → APIで実在確認
  B. 社名から推測: 社名から識別子の候補を作り、各ATSのAPIに問い合わせ（Aで見つからない場合のみ）
  C. どちらでも判定できない企業は data/manual_review.csv に理由付きで出力

出力:
  data/companies_master.csv   careers_url / ats / ats_slug / ats_status / ats_checked_at 列を更新
  data/manual_review.csv      手動確認リスト（欧州企業が先頭）
  data/ats_cache.json         途中経過（再実行時に続きから処理）

使い方:
  python3 detect_ats.py --region Europe --limit 50     # まず欧州50社で試す
  python3 detect_ats.py                                # 未判定の全社を処理
  python3 detect_ats.py --recheck-days 30              # 30日以上前に判定した企業も再判定
  python3 detect_ats.py --company "Teya"               # 1社だけ試す（詳細ログ付き）

手動確認の結果は data/ats_manual.csv に書く（次回実行時に反映）:
  company,ats,ats_slug,memo
  Sierra,ashby,Sierra,採用ページで確認
  Apple,skip,,独自サイト。手動で追う
  Acme,workday,acme.wd5/External_Careers,
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from build_company_master import MASTER_CSV, DATA, name_tokens, norm_key

CACHE_JSON = DATA / "ats_cache.json"
MANUAL_CSV = DATA / "ats_manual.csv"   # 手動で確認した結果（company,ats,ats_slug,memo）
REVIEW_CSV = DATA / "manual_review.csv"

UA = "job-scout/1.0 (personal job search tool; contact: owner of this script)"
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
TIMEOUT = 8
VERBOSE = False
_print_lock = threading.Lock()


def log(msg: str):
    if VERBOSE:
        with _print_lock:
            print("   " + msg)


# ---------------------------------------------------------------- HTTP
# PATCH9: サイトごとの同時アクセス制限と、アクセス制限の検知
_host_locks = {}
_host_guard = threading.Lock()
LAST_THROTTLE = [0.0]   # 最後にアクセス制限・通信エラーを受けた時刻
LAST_THROTTLE_URL = [""]


_last_call = {}
SLOW_HOSTS = {"workable.com": 2.0}   # PATCH25: アクセス制限が厳しいサイトは間隔を空ける


def _host_sem(url: str):
    host = urllib.parse.urlparse(url).netloc.lower()
    key = ".".join(host.split(".")[-2:])   # *.recruitee.com などはまとめて数える
    with _host_guard:
        if key not in _host_locks:
            _host_locks[key] = threading.Semaphore(1 if key in SLOW_HOSTS else 2)
        return _host_locks[key]


def _pace(url: str):
    host = urllib.parse.urlparse(url).netloc.lower()
    key = ".".join(host.split(".")[-2:])
    gap = SLOW_HOSTS.get(key)
    if gap:
        wait = _last_call.get(key, 0) + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        _last_call[key] = time.time()


ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com",
             "recruitee.com", "teamtailor.com", "myworkdayjobs.com")


def _is_ats_host(url: str) -> bool:
    host = urllib.parse.urlparse(url).netloc.lower()
    return host.endswith(ATS_HOSTS)


def http(url: str, method: str = "GET", data: dict | None = None,
         browser: bool = False) -> tuple[int, str, str]:
    for attempt in range(2):
        with _host_sem(url):
            _pace(url)
            st, body, final = _http_once(url, method, data, browser)
        if st == 429 and _is_ats_host(url) and "workable.com" not in url:  # PATCH22/25
            LAST_THROTTLE[0] = time.time()
            LAST_THROTTLE_URL[0] = url
            if attempt == 0:
                time.sleep(5)
                continue
        return st, body, final
    return st, body, final


def _http_once(url: str, method: str = "GET", data: dict | None = None,
               browser: bool = False) -> tuple[int, str, str]:
    """(status, body, final_url) を返す。接続失敗は status=0。"""
    headers = {"User-Agent": BROWSER_UA if browser else UA,
               "Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read(50_000_000)  # PATCH23: 大量の求人を持つ会社に対応
            return r.status, raw.decode("utf-8", "replace"), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", url
    except urllib.error.URLError as e:
        # DNSエラー・接続拒否はサイト自体が存在しない扱い（アクセス制限とは区別）
        if isinstance(e.reason, (socket.gaierror, ConnectionRefusedError)):
            return -1, "", url
        return 0, "", url
    except Exception:
        return 0, "", url


def get_json(url: str, **kw):
    status, text, _ = http(url, **kw)
    if status != 200:
        return status, None
    try:
        return status, json.loads(text)
    except ValueError:
        return status, None


# ---------------------------------------------------------------- 名前照合
def name_matches(company: str, other: str) -> bool:
    a, b = norm_key(company), norm_key(other or "")
    if not a or not b:
        return False
    return a == b  # PATCH4: 完全一致のみ（先頭一致は同名の別会社を拾うため）


# ---------------------------------------------------------------- ATSごとの確認
def check_greenhouse(slug, company, eu=False):
    host = "boards-api.eu.greenhouse.io" if eu else "boards-api.greenhouse.io"
    st, js = get_json(f"https://{host}/v1/boards/{slug}")
    if not js:
        return None
    return "high" if name_matches(company, js.get("name", "")) else "medium"


def page_title_matches(url: str, company: str) -> bool:
    st, text, _ = http(url, browser=True)
    if st != 200:
        return False
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    title = (m.group(1) if m else "").replace("&amp;", "&")
    parts = re.split(r"\s[-|–·@]\s|\sjobs\b|\bjobs at\s|\bcareers\b", title, flags=re.I)
    return any(name_matches(company, p.strip()) for p in parts if p.strip())


def check_lever(slug, company, eu=False):
    host = "api.eu.lever.co" if eu else "api.lever.co"
    st, js = get_json(f"https://{host}/v0/postings/{slug}?mode=json&limit=1")
    if st != 200 or not isinstance(js, list) or not js:  # PATCH6: 求人0件は使われていないボードとみなす
        return None
    page = f"https://jobs.{'eu.' if eu else ''}lever.co/{slug}"
    return "high" if page_title_matches(page, company) else "medium"


def check_ashby(slug, company):
    st, js = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    if not isinstance(js, dict) or "jobs" not in js:
        return None
    if page_title_matches(f"https://jobs.ashbyhq.com/{slug}", company):
        return "high"
    return "medium" if js.get("jobs") else None


def check_workable(slug, company):
    st, js = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
    if not isinstance(js, dict) or "jobs" not in js:
        return None
    return "high" if name_matches(company, js.get("name", "")) else "medium"


def check_smartrecruiters(slug, company):
    st, js = get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")
    if not isinstance(js, dict) or not js.get("totalFound"):
        return None
    SR_TOTAL[slug] = js.get("totalFound", 0)
    try:
        name = js["content"][0]["company"]["name"]
    except (KeyError, IndexError, TypeError):
        return "medium"
    return "high" if name_matches(company, name) else "medium"


SR_TOTAL = {}


def check_recruitee(slug, company):
    st, js = get_json(f"https://{slug}.recruitee.com/api/offers/")
    if not isinstance(js, dict) or "offers" not in js:
        return None
    names = {o.get("company_name", "") for o in js["offers"] if isinstance(o, dict)}
    if any(name_matches(company, n) for n in names):
        return "high"
    return "medium"


def check_teamtailor(slug, company):
    base = f"https://{slug}" if "." in slug else f"https://{slug}.teamtailor.com"  # 独自ドメイン対応
    st, text, _ = http(f"{base}/jobs", browser=True)
    if st != 200:
        return None
    m = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    title = m.group(1) if m else ""
    return "high" if any(name_matches(company, part) for part in re.split(r"[-|–·]", title)) else "medium"


def check_personio(slug, company):
    # Personioは機械的なアクセスを429で拒否するため、サイトで検出しても非対応扱い
    return None


def check_workday(slug, company):
    # slug = "tenant.wdN/site"
    try:
        host, site = slug.split("/", 1)
        tenant, wd = host.split(".", 1)
    except ValueError:
        return None
    url = f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    st, js = get_json(url, method="POST", data={"limit": 1, "offset": 0, "searchText": "", "appliedFacets": {}},
                      browser=True)
    if isinstance(js, dict) and "total" in js:
        return "high" if name_matches(company, tenant) else "medium"
    return None


CHECKERS = {
    "greenhouse": check_greenhouse,
    "greenhouse_eu": lambda s, c: check_greenhouse(s, c, eu=True),
    "lever": check_lever,
    "lever_eu": lambda s, c: check_lever(s, c, eu=True),
    "ashby": check_ashby,
    "workable": check_workable,
    "smartrecruiters": check_smartrecruiters,
    "recruitee": check_recruitee,
    "teamtailor": check_teamtailor,
    "personio": check_personio,
    "workday": check_workday,
}

# ---------------------------------------------------------------- サイトからの検出
SITE_PATTERNS = [
    ("greenhouse_eu", r"(?:job-boards|boards)\.eu\.greenhouse\.io/(?:embed/job_board\?for=)?([a-z0-9_-]+)"),
    ("greenhouse", r"(?:job-boards|boards)\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([a-z0-9_-]+)"),
    ("greenhouse", r"greenhouse\.io/embed/job_board(?:/js)?\?for=([a-z0-9_-]+)"),
    ("lever_eu", r"jobs\.eu\.lever\.co/([a-z0-9_.-]+)"),
    ("lever", r"jobs\.lever\.co/([a-z0-9_.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([a-z0-9_.%-]+)"),
    ("workable", r"apply\.workable\.com/([a-z0-9_-]+)"),
    ("smartrecruiters", r"(?:jobs|careers)\.smartrecruiters\.com/([a-z0-9_-]+)"),
    ("recruitee", r"//([a-z0-9-]+)\.recruitee\.com"),
    ("teamtailor", r"//([a-z0-9-]+)\.teamtailor\.com"),
]
WORKDAY_RE = re.compile(
    r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[a-z]{2}/)?([a-z0-9_-]+)", re.I)
UNSUPPORTED = [
    ("successfactors", r"successfactors\.(?:com|eu)|jobs\.sap\.com|sapsf\.(?:com|eu)"),
    ("taleo", r"taleo\.net"),
    ("icims", r"icims\.com"),
    ("oracle_hcm", r"oraclecloud\.com/hcmUI|fa\.[a-z0-9.]*oraclecloud\.com"),
    ("eightfold", r"eightfold\.ai"),
    ("phenom", r"phenompeople\.com|cdn\.phenompeople"),
    ("avature", r"avature\.net"),
    ("jobvite", r"jobs\.jobvite\.com"),
    ("bamboohr", r"\.bamboohr\.com/careers"),
    ("rippling", r"ats\.rippling\.com"),
    ("pinpoint", r"pinpointhq\.com"),
    ("breezy", r"breezy\.hr"),
    ("ukg", r"ultipro\.com|ukg\.net|rec\.pro\.ukg"),
    ("jobylon", r"jobylon\.com"),
    ("join", r"join\.com/companies"),
    ("softgarden", r"softgarden\.io"),
    ("personio", r"\.jobs\.personio\.(?:de|com)"),
]
BAD_SLUGS = {"embed", "js", "v1", "jobs", "job", "api", "www", "careers", "career", "search", "static", "assets",
             "app", "cdn", "widget", "widgets", "script", "scripts", "media", "images", "img"}  # PATCH5
CAREER_PATHS = ["/careers", "/jobs", "/en/careers", "/company/careers", "/about/careers", "/join-us", "/work-with-us"]
CAREER_LINK_RE = re.compile(r'href=["\']([^"\']*(?:career|jobs|join-us|vacanc|work-with-us)[^"\']*)["\']', re.I)


def detect_in_html(html: str) -> tuple[list, list]:
    """(サポート対象の候補[(ats, slug)], 非対応ATS名のリスト)"""
    found, seen = [], set()
    low = html.lower()  # 非対応ATSの検出用
    for m in WORKDAY_RE.finditer(html):
        slug = f"{m.group(1).lower()}.{m.group(2).lower()}/{m.group(3)}"
        if ("workday", slug) not in seen and m.group(3).lower() not in BAD_SLUGS:
            seen.add(("workday", slug)); found.append(("workday", slug))
    for ats, pat in SITE_PATTERNS:
        for m in re.finditer(pat, html, re.I):  # 識別子の大文字小文字は保持（Ashby等は区別する場合がある）
            slug = m.group(1).strip(".-")
            if slug and slug.lower() not in BAD_SLUGS and (ats, slug) not in seen:
                seen.add((ats, slug)); found.append((ats, slug))
    unsupported = [name for name, pat in UNSUPPORTED if re.search(pat, low)]
    return found, unsupported


BIZ_WORDS = re.compile(
    r"compan|business|corporation|startup|enterprise|bank|fintech|software|manufactur|provider|platform|"
    r"\bfirm\b|conglomerate|retailer|airline|insur|brand|developer|operator|holding|technology|payment|"
    r"marketplace|service|group|maker|producer|supplier|utility|broker|lender|exchange|publisher|agency", re.I)
BAD_DOMAIN = re.compile(r"\.(gov|gob|gouv|gc|mil|edu|ac)\.|\.(gov|edu|mil|int)(/|$)|wikipedia\.org", re.I)


def clearbit_domain(company: str) -> str:
    q = urllib.parse.quote(company)
    st, js = get_json(f"https://autocomplete.clearbit.com/v1/companies/suggest?query={q}")
    if isinstance(js, list):
        for c in js[:3]:
            if norm_key(company) == norm_key(c.get("name", "")) and c.get("domain"):  # strict website match
                return "https://" + c["domain"]
    return ""


def company_website(company: str, ticker: str = "") -> str:
    return wikidata_website(company, ticker) or ("" if ticker else clearbit_domain(company))


def wikidata_website(company: str, ticker: str = "") -> str:
    q = urllib.parse.urlencode({"action": "wbsearchentities", "search": company, "language": "en",
                                "format": "json", "limit": 7, "type": "item"})
    st, js = get_json(f"https://www.wikidata.org/w/api.php?{q}")
    if not js or not js.get("search"):
        return ""
    key = norm_key(company)
    name_ids = [s["id"] for s in js["search"]
                if key in {norm_key(s.get("label", "")), norm_key((s.get("match") or {}).get("text", ""))}
                and BIZ_WORDS.search(s.get("description", ""))][:3]
    tick = ticker.upper().split(".")[0].split(":")[-1] if ticker else ""
    ids = [s["id"] for s in js["search"]][:7] if tick else name_ids
    if not ids:
        return ""
    q = urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(ids),
                                "props": "claims", "format": "json"})
    st, js = get_json(f"https://www.wikidata.org/w/api.php?{q}")
    if not js:
        return ""
    ents = js.get("entities", {})

    def ticker_ok(qid):
        for stmt in ents.get(qid, {}).get("claims", {}).get("P414", []):
            for q in (stmt.get("qualifiers") or {}).get("P249", []):
                v = str((q.get("datavalue") or {}).get("value", "")).upper().split(".")[0]
                if v and v == tick:
                    return True
        return False

    order = [q for q in ids if tick and ticker_ok(q)] or ([] if tick and not name_ids else name_ids)
    for qid in order:
        claims = ents.get(qid, {}).get("claims", {})
        for c in claims.get("P856", []):
            try:
                url = c["mainsnak"]["datavalue"]["value"]
            except (KeyError, TypeError):
                continue
            if not BAD_DOMAIN.search(url):
                return url
    return ""


def scan_website(website: str) -> tuple[list, list, str]:
    """公式サイトと採用ページを読み、(候補, 非対応ATS, 採用ページURL) を返す"""
    base = website.rstrip("/")
    pages, candidates, unsupported, careers_url = [base], [], [], ""
    st, html, final = http(base, browser=True)
    if st == 200:
        c, u = detect_in_html(html)
        candidates += c; unsupported += u
        for m in CAREER_LINK_RE.finditer(html):
            link = urllib.parse.urljoin(final, m.group(1))
            if link not in pages:
                pages.append(link)
                break
    for path in CAREER_PATHS:
        if len(pages) >= 5:
            break
        pages.append(base + path)
    for url in pages[1:]:
        if candidates:
            break
        st, html, final = http(url, browser=True)
        if st != 200:
            continue
        careers_url = careers_url or final
        c, u = detect_in_html(html + " " + final)
        candidates += c; unsupported += u
    return candidates, sorted(set(unsupported)), careers_url


# ---------------------------------------------------------------- 社名からの推測
def slug_candidates(company: str) -> list:
    toks = name_tokens(company)
    raw = [w for w in re.split(r"[^a-z0-9]+", company.lower()) if w]
    joined, hyph = "".join(toks), "-".join(toks)
    generic = {"ai", "labs", "lab", "io", "com", "app", "hq", "tech", "technologies", "health",
               "security", "systems", "software", "bank", "energy", "robotics", "bio", "finance"}
    core = [t for t in toks if t not in generic] or toks
    cands = [joined, hyph, "".join(raw), "".join(core), "-".join(core)]
    out = []
    for c in cands:
        if len(c) >= 3 and c not in out:
            out.append(c)
    return out[:4]


LOOSE = set()   # 存在しない識別子にも応答するATS（起動時に検出）


def calibrate():
    fake = "zzqx-notarealco-7431"
    for ats, fn in CHECKERS.items():
        if ats == "workday":
            continue
        if fn(fake, "Zzqx Notarealco") is not None:
            LOOSE.add(ats)
    if LOOSE:
        print(f"[注意] 存在しない識別子にも応答するATS: {sorted(LOOSE)} → 社名が確認できた場合のみ採用")


def probe_by_name(company: str, region: str, cap_medium: bool = False) -> tuple[str, str, str]:
    ats_list = ["ashby", "greenhouse", "lever", "workable", "smartrecruiters"]
    if region == "Europe":
        ats_list += ["recruitee", "teamtailor", "greenhouse_eu", "lever_eu"]
    best = ("", "", "")
    with ThreadPoolExecutor(max_workers=len(ats_list)) as ex:
        for slug in slug_candidates(company):
            results = dict(zip(ats_list, ex.map(lambda a: CHECKERS[a](slug, company), ats_list)))
            for ats in ats_list:
                res = results[ats]
                if ats in LOOSE and res != "high":
                    res = None
                log(f"probe {ats}:{slug} -> {res}")
                if res == "high" and cap_medium and not (ats == "smartrecruiters" and SR_TOTAL.get(slug, 0) >= 20):
                    res = "medium"
                if res == "high":
                    return ats, slug, "high"
                if res == "medium" and not best[0]:
                    best = (ats, slug, res)
    return best


# ---------------------------------------------------------------- 手動確認の結果
def load_manual() -> dict:
    """ats_manual.csv: ats に greenhouse/lever/ashby/workable/smartrecruiters/recruitee/
    teamtailor/personio/workday を書くと自動取得の対象、skip と書くと取得対象外（手動で追う）"""
    out = {}
    if MANUAL_CSV.exists():
        with MANUAL_CSV.open(newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if (r.get("company") or "").strip():
                    out[norm_key(r["company"])] = {"ats": (r.get("ats") or "").strip().lower(),
                                                   "ats_slug": (r.get("ats_slug") or "").strip()}
    return out


MANUAL = {}


# ---------------------------------------------------------------- 1社の判定
def detect(row: dict, cache: dict) -> dict:
    started = time.time()
    res = _detect(row, cache)
    if res["ats_status"] == "not_found" and LAST_THROTTLE[0] >= started:
        res["ats_status"] = "error"
        res["reason"] = "アクセス制限（" + LAST_THROTTLE_URL[0][:60] + "）次回の実行で自動的に再判定"
    return res


def _detect(row: dict, cache: dict) -> dict:
    company, region = row["company"], row["region"]
    key = norm_key(company)
    info = dict(cache.get(key, {}))
    m = MANUAL.get(key)
    if m:
        status = "manual_skip" if m["ats"] == "skip" else "found_manual"
        return {"ats": m["ats"], "ats_slug": m["ats_slug"], "ats_status": status, "careers_url": "",
                "reason": "手動設定", "website": info.get("website", ""), "detected": ""}
    result = {"ats": "", "ats_slug": "", "ats_status": "", "careers_url": "",
              "reason": "", "website": info.get("website", ""), "detected": ""}

    # A. 公式サイトから
    if not result["website"]:
        result["website"] = company_website(company, row.get("ticker", "") if row.get("type") == "public" else "")
        log(f"website: {result['website'] or '-'}")
    unsupported = []
    if result["website"]:
        cands, unsupported, careers = scan_website(result["website"])
        result["careers_url"] = careers
        result["detected"] = ";".join(f"{a}:{s}" for a, s in cands[:5])
        log(f"site candidates: {cands[:5]} unsupported: {unsupported}")
        for ats, slug in cands:
            res = CHECKERS[ats](slug, company)
            log(f"verify {ats}:{slug} -> {res}")
            if res in ("high", "medium"):
                # 公式サイトからのリンクなので社名が返らないATSでも信頼度は高い
                result.update(ats=ats, ats_slug=slug, ats_status="found_high")
                return result
        if cands and not unsupported:
            result["reason"] = "採用ページにATSのリンクはあるがAPIで確認できない"

    # B. 社名から推測
    ats, slug, conf = probe_by_name(company, region, cap_medium=(row.get("type") == "public"))
    if conf == "high":
        result.update(ats=ats, ats_slug=slug, ats_status="found_high", reason="")
        return result
    if unsupported:
        result.update(ats="unsupported:" + "/".join(unsupported), ats_status="unsupported",
                      reason="非対応のATS（" + "/".join(unsupported) + "）")
        return result
    if conf == "medium":
        result.update(ats=ats, ats_slug=slug, ats_status="found_medium",
                      reason="社名から推測した識別子で求人ボードが見つかったが、同名の別会社の可能性あり")
        return result
    result["ats_status"] = "not_found"
    if not result["reason"]:
        result["reason"] = ("公式サイトは見つかったがATSを特定できない（独自サイト・JavaScript描画など）"
                            if result["website"] else "Wikidataで公式サイトが見つからず、社名からの推測も不発")
    return result


# ---------------------------------------------------------------- 入出力
def load_cache() -> dict:
    if CACHE_JSON.exists():
        return json.loads(CACHE_JSON.read_text(encoding="utf-8"))
    return {}


def save_cache(cache: dict):
    tmp = CACHE_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(CACHE_JSON)


def write_outputs(rows: list, fields: list, cache: dict):
    for r in rows:
        c = cache.get(norm_key(r["company"]))
        if c:
            for col in ("careers_url", "ats", "ats_slug", "ats_status", "ats_checked_at"):
                r[col] = c.get(col, "")
    tmp = MASTER_CSV.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(MASTER_CSV)

    review = []
    for r in rows:
        c = cache.get(norm_key(r["company"]))
        if not c or c.get("ats_status") in ("found_high", "found_manual", "manual_skip"):
            continue
        rank = {"not_found": 1, "unsupported": 2, "error": 3, "found_medium": 4}.get(c["ats_status"], 5)
        review.append({
            "region": r["region"], "company": r["company"], "country": r["country"],
            "type": r["type"], "valuation_usd_b": r["valuation_usd_b"],
            "ats_status": c["ats_status"], "reason": c.get("reason", ""),
            "website": c.get("website", ""), "careers_url": c.get("careers_url", ""),
            "guess": (c.get("ats", "") + ":" + c.get("ats_slug", "")).strip(":"),
            "detected_links": c.get("detected", ""),
            "_sort": (r["region"] != "Europe", rank, -float(r["valuation_usd_b"] or 0)),
        })
    review.sort(key=lambda x: x["_sort"])
    cols = ["region", "company", "country", "type", "valuation_usd_b", "ats_status", "reason",
            "website", "careers_url", "guess", "detected_links"]
    with REVIEW_CSV.open("w", newline="", encoding="utf-8-sig") as f:  # Excelで文字化けしないようBOM付き
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(review)


def main():
    global VERBOSE
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", choices=["Europe", "US", "Other"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--company")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--retry", action="store_true", help="判定できず・要確認の企業を再判定")
    ap.add_argument("--type", choices=["unicorn", "public"], help="ユニコーンだけ／上場企業だけを処理")
    ap.add_argument("--recheck-days", type=int, default=0,
                    help="この日数より前に判定した企業も再判定（0=未判定のみ）")
    args = ap.parse_args()
    VERBOSE = bool(args.company)

    with MASTER_CSV.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        rows = list(reader)
    cache = load_cache()
    MANUAL.update(load_manual())
    today = dt.date.today()

    def due(r):
        k = norm_key(r["company"])
        c = cache.get(k)
        if not c:
            return True
        if k in MANUAL and c.get("ats_status") not in ("found_manual", "manual_skip"):
            return True  # 手動設定が追加された企業は反映する
        if c.get("ats_status") == "error":
            return True
        if args.retry and c.get("retried") != "p9" and (c.get("ats_status") in ("not_found", "found_medium")
                                                   or c.get("ats_slug", "").lower() in BAD_SLUGS):
            return True
        if args.recheck_days:
            checked = dt.date.fromisoformat(c.get("ats_checked_at", "2000-01-01"))
            return (today - checked).days >= args.recheck_days
        return False

    targets = [r for r in rows if (not args.region or r["region"] == args.region)
               and (not args.type or r["type"] == args.type)]
    if args.company:
        targets = [r for r in targets if norm_key(r["company"]) == norm_key(args.company)]
        if not targets:
            sys.exit(f"[ERROR] マスターに「{args.company}」がありません")
    else:
        targets = [r for r in targets if due(r)]
    if args.limit:
        targets = targets[:args.limit]
    print(f"判定対象: {len(targets)} 社（並列 {args.workers}）")
    calibrate()

    lock = threading.Lock()
    done = 0
    started = time.time()

    def work(r):
        return r, detect(r, cache)

    with ThreadPoolExecutor(max_workers=1 if args.company else args.workers) as ex:
        futures = [ex.submit(work, r) for r in targets]
        for fut in as_completed(futures):
            r, res = fut.result()
            res["ats_checked_at"] = today.isoformat()
            prev = cache.get(norm_key(r["company"]), {})
            if res["ats_status"] == "error":
                res["errors"] = int(prev.get("errors", 0)) + 1
                if res["errors"] >= 3:
                    res["ats_status"] = "not_found"
                    res["reason"] = "アクセス制限・通信エラーが続いたため判定できず"
            if args.retry:
                res["retried"] = "p9"
            with lock:
                cache[norm_key(r["company"])] = res
                done += 1
                mark = {"found_high": "OK ", "found_manual": "手動", "manual_skip": "手動", "found_medium": "?  ", "unsupported": "非対", "not_found": "-- ",
                        "error": "ERR"}.get(res["ats_status"], "   ")
                print(f"[{done}/{len(targets)}] {mark} {r['company']:<35} "
                      f"{res['ats']}:{res['ats_slug']}".rstrip(":"))
                if done % 25 == 0:
                    save_cache(cache)
                    write_outputs(rows, fields, cache)

    save_cache(cache)
    write_outputs(rows, fields, cache)

    stat = {}
    for r in targets:
        s = cache[norm_key(r["company"])]["ats_status"]
        stat[s] = stat.get(s, 0) + 1
    mins = (time.time() - started) / 60
    print("\n=== ATS判定結果 ===")
    for k, label in [("found_high", "判定済み"), ("found_manual", "手動設定"), ("manual_skip", "手動で追う"),
                     ("found_medium", "推測（要確認）"),
                     ("unsupported", "非対応ATS"), ("not_found", "判定できず"), ("error", "エラー")]:
        print(f"{label:<14}{stat.get(k, 0):>6}")
    print(f"所要時間: {mins:.1f} 分")
    print(f"[OK] 手動確認リスト: {REVIEW_CSV}")


if __name__ == "__main__":
    main()
