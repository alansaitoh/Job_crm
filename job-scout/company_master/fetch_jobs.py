#!/usr/bin/env python3
"""
Job fetching, scoring and email digest (PATCH34: English output)

Fetches postings from companies whose ATS is known (companies_master.csv),
keeps London / UK / Europe GTM roles, scores them with rules and emails new ones.

Usage:
  python3 fetch_jobs.py --dry-run          # no email; writes data/digest_preview.html
  python3 fetch_jobs.py                    # fetch -> score -> email new roles
  python3 fetch_jobs.py --company "Teya"   # one company only (no email)

Settings: config.json (same folder)
Output:
  data/jobs_current.csv   all matching live roles, by score
  data/jobs_seen.json     already-notified roles
  logs/fetch_jobs.log     log of scheduled runs
"""
from __future__ import annotations  # PATCH34

import argparse
import csv
import datetime as dt
import html as htmllib
import json
import re
import smtplib
import ssl
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from build_company_master import MASTER_CSV, DATA, norm_key
from detect_ats import get_json, http

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "config.json"
CURRENT_CSV = DATA / "jobs_current.csv"
SEEN_JSON = DATA / "jobs_seen.json"
USE_SITE_SCRAPE = True  # PATCH15: 自社採用サイトからの直接取得（site_targets.csv）
FAIL_JSON = DATA / "fetch_failures.json"  # PATCH13: 連続取得失敗の回数
PREVIEW_HTML = DATA / "digest_preview.html"
REVIEW_CSV = DATA / "manual_review.csv"

USE_STATUSES = {"found_high", "found_manual"}
INCLUDE_GUESS = True  # PATCH8: 「要確認」（ATS推測）の企業も取得する（不要なら False）

# ------------------------------------------------------------------ フィルタ
LONDON_RE = re.compile(r"\blondon\b", re.I)
UK_RE = re.compile(r"\b(?:united kingdom|uk|u\.k\.|england|great britain|gb)\b", re.I)
UK_OTHER_CITIES = re.compile(
    r"\b(?:manchester|edinburgh|glasgow|birmingham|leeds|bristol|cardiff|belfast|cambridge|oxford|newcastle|"
    r"reading|southampton|nottingham|sheffield|liverpool|brighton|newbury|milton keynes|bracknell|warrington|"
    r"leicester|york|aberdeen|swansea|exeter|norwich|coventry|guildford|slough|crawley)\b", re.I)


EUROPE_RE = re.compile(  # PATCH30: 欧州勤務も対象にする（英国のロンドン以外の都市は引き続き除外）
    r"\b(?:berlin|munich|m[uü]nchen|hamburg|frankfurt|cologne|k[oö]ln|d[uü]sseldorf|stuttgart|"
    r"amsterdam|rotterdam|utrecht|eindhoven|the hague|stockholm|gothenburg|malm[oö]|copenhagen|"
    r"oslo|helsinki|dublin|paris|lyon|madrid|barcelona|valencia|lisbon|porto|milan|rome|turin|"
    r"zurich|z[uü]rich|geneva|lausanne|basel|vienna|wien|brussels|antwerp|ghent|luxembourg|"
    r"prague|warsaw|krak[oó]w|wroc[lł]aw|budapest|bucharest|sofia|athens|tallinn|riga|vilnius|"
    r"zagreb|belgrade|ljubljana|bratislava|limassol|nicosia|valletta|reykjavik|"
    r"germany|deutschland|netherlands|holland|sweden|denmark|norway|finland|ireland|france|spain|"
    r"portugal|italy|switzerland|austria|belgium|poland|czech(?:ia| republic)?|hungary|romania|"
    r"bulgaria|greece|estonia|latvia|lithuania|croatia|serbia|slovenia|slovakia|cyprus|malta|"
    r"iceland|europe|european union|emea|dach|nordics|benelux)\b", re.I)


class _LocationMatcher:
    """ロンドン、UK（ロンドン以外の都市の明記なし）、または欧州の都市・国を対象にする"""
    def search(self, text):
        text = text or ""
        if LONDON_RE.search(text):
            return True
        if UK_RE.search(text) and not UK_OTHER_CITIES.search(text):
            return True
        return bool(EUROPE_RE.search(text))


LOCATION_RE = _LocationMatcher()


# PATCH47: 現地表記とEUリモート表記を追加
EUROPE_EXTRA = re.compile(
    r"\b(?:k(?:\u00f8|o)benhavn|aarhus|\u00e5rhus|odense|aalborg"
    r"|g(?:\u00f6|o)teborg|gothenburg|uppsala|link(?:\u00f6|o)ping|v(?:\u00e4|a)ster(?:\u00e5|a)s"
    r"|espoo|tampere|turku|trondheim|bergen|stavanger|reykjav(?:\u00ed|i)k"
    r"|warszawa|krak(?:\u00f3|o)w|wroc(?:\u0142|l)aw|pozna(?:\u0144|n)|gda(?:\u0144|n)sk"
    r"|praha|brno|bratislava|ljubljana|zagreb|beograd|sofia|bucure(?:\u015f|s)ti"
    r"|lisboa|porto|milano|torino|bologna|firenze|napoli|roma"
    r"|gen(?:\u00e8|e)ve|lausanne|bern|basel|z(?:\u00fc|u)rich"
    r"|bruxelles|brussel|antwerpen|gent|li(?:\u00e8|e)ge"
    r"|den haag|the hague|'s-hertogenbosch|groningen|nijmegen"
    r"|luxembourg|athina|thessaloniki|nicosia|valletta|riga|vilnius|kaunas)\b"
    r"|\beu[\s\-/]?remote\b|\bremote[\s\-/]+eu\b|\bremote[\s\-/]+europe\b"
    r"|\beurope[\s\-/]+remote\b",
    re.I)


class _LocationMatcherPlus:
    """既存の判定に現地表記・EUリモート表記をORで足す"""

    def __init__(self, base, extra):
        self._base, self._extra = base, extra

    def search(self, text):
        return bool(self._base.search(text)) or bool(self._extra.search(text))


LOCATION_RE = _LocationMatcherPlus(LOCATION_RE, EUROPE_EXTRA)

TITLE_INCLUDE = re.compile(
    r"\bgtm\b|go[- ]to[- ]market|revops|rev ops|"
    r"revenue (?:operations|ops|strategy|planning|finance)|"
    r"sales (?:operations|ops|strategy|planning|finance)|"
    r"commercial (?:planning|strategy|operations|ops|finance|excellence)|"
    r"business (?:operations|planning|strategy)|bizops|biz ops|"
    r"strategy (?:&|and) (?:operations|ops|planning)|\bs&o\b|"
    r"strategic finance|gtm finance|capacity planning|"
    r"territory (?:planning|design|strategy|operations)|quota (?:planning|setting)|"  # PATCH12
    r"(?:sales|revenue|gtm|commercial|business) planning|planning (?:manager|lead)|"
    r"field operations|pipeline (?:strategy|operations)|"
    r"(?:gtm|go[- ]to[- ]market|revenue|sales|commercial|pipeline) (?:data )?analy(?:tics|st)",  # PATCH28
    re.I)

TITLE_EXCLUDE = re.compile(
    r"engineer|developer|(?<!gtm )(?<!data )(?<!sales )(?<!revenue )(?<!commercial )\banalyst\b|intern\b|internship|graduate|apprentice|"
    r"enablement|specialist|coordinator|representative|\bsdr\b|\bbdr\b|"
    r"account executive|account manager|recruit|designer|sales executive|sales manager|"
    r"broker|talent|crm (?:&|and)|hubspot|product manager|product marketing|partner manager|customer success|solutions? (?:engineer|consultant)|"
    r"marketing operations|crm (?:admin|administrator|manager)|salesforce (?:admin|administrator|developer)|"
    r"\bassociate\b(?! director)|assistant|contract|fixed[- ]term|\bftc\b|part[- ]time",
    re.I)

# 本文キーワード（重み, パターン, 表示ラベル）
# PATCH43: GTM隣接タイトルの取りこぼしを減らす（再現率優先）
TITLE_EXTRA = re.compile(
    r"\b(?:sales|commercial|revenue|gtm|go[- ]?to[- ]?market|field|business)\s+finance\b"
    r"|\bfinance\s+business\s+partner\b"
    r"|\b(?:sales|revenue|commercial|gtm|go[- ]?to[- ]?market|growth|pricing|marketing|customer)"
    r"\s+(?:insights?|intelligence|analytics|analysis)\b"
    r"|\b(?:insights?|analytics)\s*(?:&|and)?\s*(?:manager|lead|director|head|partner)\b"
    r"|\bpricing\b",
    re.I)

GTM_CONTEXT = re.compile(
    r"\b(?:sales|revenue|commercial|gtm|go[- ]?to[- ]?market|growth|pricing|quota|territory"
    r"|revops|bizops|business operations|sales operations|planning|strategy)\b",
    re.I)


class _TitleInclude:
    """既存の TITLE_INCLUDE に追加パターンを OR で足す"""

    def __init__(self, base, extra):
        self._base, self._extra = base, extra

    def search(self, text):
        return self._base.search(text) or self._extra.search(text)


class _TitleExclude:
    """GTM文脈のあるタイトルでは、素の 'analyst' による除外を無効化する"""

    def __init__(self, base):
        self._base = base

    def search(self, text):
        m = self._base.search(text)
        if m and m.group(0).lower() == "analyst" and GTM_CONTEXT.search(text):
            return self._base.search(text[m.end():])
        return m


TITLE_INCLUDE = _TitleInclude(TITLE_INCLUDE, TITLE_EXTRA)
TITLE_EXCLUDE = _TitleExclude(TITLE_EXCLUDE)



# PATCH50: FP&A / Deal Desk / Strategy Manager / Business Partner を追加
TITLE_EXTRA2 = re.compile(
    r"\bfp&a\b|\bfp and a\b"
    r"|\bdeal desk\b"
    r"|\bstrateg(?:y|ic)\s+(?:manager|lead|director|head|programs?|initiatives?)\b"
    r"|(?<!people )(?<!hr )(?<!talent )\bbusiness partner\b",
    re.I)

TITLE_INCLUDE = _TitleInclude(TITLE_INCLUDE, TITLE_EXTRA2)
GTM_CONTEXT = re.compile(
    GTM_CONTEXT.pattern + r"|\bbusiness partner\b|\bfp&a\b|\bdeal desk\b", re.I)

BODY_PLUS = [
    (6, r"\bquota", "Quota"),
    (6, r"capacity (?:plan|model)", "Capacity"),
    (6, r"territor(?:y|ies) (?:design|plan|carv)", "Territory"),
    (4, r"headcount plan", "Headcount"),
    (4, r"forecast", "Forecast"),
    (4, r"annual (?:operating )?plan|\baop\b|planning cycle|long[- ]range plan", "Annual plan"),
    (3, r"coverage model|segmentation", "Coverage"),
    (3, r"financial model|scenario (?:analysis|model|planning)", "Financial model"),
    (2, r"\bsql\b|\bpython\b", "SQL/Python"),
    (3, r"\bai\b|llm|claude|agentic|generative", "AI"),
]
# PATCH51: 本文のForecast言及を加点（Quotaと同じ重み）
BODY_PLUS = BODY_PLUS + [(6, r"\bforecast", "Forecast")]


BODY_MINUS = [
    (-15, r"direct reports|manage (?:a|the) team|people manage|lead(?:ing)? a team of|managing a team|build and lead (?:a|the) team",
     "Possible people management"),
    (-10, r"production[- ]grade|agent frameworks?|\bmcp\b|\bevals?\b", "Possible engineering-heavy"),
    (-6, r"enablement|training programs?|onboarding programs?", "Enablement-leaning"),
    (-6, r"salesforce admin|crm admin|system administrat", "Systems-admin-leaning"),
    (-8, r"quota[- ]carrying|own (?:a|the) (?:number|quota)", "Quota-carrying"),
]
SENIORITY = [
    (10, r"\b(?:head|director)\b"),
    (8, r"\b(?:senior manager|principal|lead)\b"),
    (6, r"\bmanager\b"),
    (2, r"\bsenior\b"),
]

GBP_RE = re.compile(r"£\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?(k\b)?", re.I)


def parse_gbp_max(text: str) -> int:
    vals = []
    for m in GBP_RE.finditer(text or ""):
        v = float(m.group(1).replace(",", ""))
        if m.group(2):
            v *= 1000
        if 30_000 <= v <= 500_000:
            vals.append(int(v))
    return max(vals) if vals else 0


def strip_html(s: str) -> str:
    s = htmllib.unescape(s or "")
    s = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"[ \t]+", " ", s).strip()


# ------------------------------------------------------------------ ATSごとの取得
def must(st, payload, what: str):
    """一覧の取得に失敗したら例外にして、エラー企業として記録する"""
    if st != 200 or payload is None:
        raise RuntimeError(f"HTTP {st} {what}")
    return payload


def job(company, title, location, url, desc="", posted="", salary=""):
    return {"company": company, "title": (title or "").strip(), "location": (location or "").strip(),
            "url": url or "", "description": desc or "", "posted": posted or "", "salary": salary or ""}


def fetch_greenhouse(slug, company, eu=False):
    host = "boards-api.eu.greenhouse.io" if eu else "boards-api.greenhouse.io"
    st, js = get_json(f"https://{host}/v1/boards/{slug}/jobs?content=true", browser=True)
    must(st, js, "greenhouse")
    out = []
    for j in (js or {}).get("jobs", []):
        locs = [(j.get("location") or {}).get("name", "")] + [o.get("location") or o.get("name", "")
                                                             for o in j.get("offices", []) if isinstance(o, dict)]
        out.append(job(company, j.get("title"), " / ".join(l for l in locs if l), j.get("absolute_url"),
                       strip_html(j.get("content", "")), (j.get("first_published") or j.get("updated_at") or "")[:10]))
    return out


def fetch_lever(slug, company, eu=False):
    host = "api.eu.lever.co" if eu else "api.lever.co"
    st, js = get_json(f"https://{host}/v0/postings/{slug}?mode=json", browser=True)
    must(st, js, "lever")
    out = []
    for j in js if isinstance(js, list) else []:
        cat = j.get("categories") or {}
        locs = [cat.get("location", "")] + list(cat.get("allLocations") or [])
        desc = (j.get("descriptionPlain") or "") + "\n" + "\n".join(
            f"{l.get('text', '')}\n{strip_html(l.get('content', ''))}" for l in j.get("lists", []))
        sal = j.get("salaryRange") or {}
        salary = f"{sal.get('currency', '')} {sal.get('min', '')}-{sal.get('max', '')}" if sal else ""
        posted = dt.datetime.fromtimestamp(j["createdAt"] / 1000, dt.timezone.utc).date().isoformat() if j.get("createdAt") else ""
        out.append(job(company, j.get("text"), " / ".join(dict.fromkeys(l for l in locs if l)),
                       j.get("hostedUrl"), desc, posted, salary))
    return out


def fetch_ashby(slug, company):
    st, js = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
                      browser=True)
    must(st, js, "ashby")
    out = []
    for j in (js or {}).get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")] + [s.get("location", "") for s in j.get("secondaryLocations", [])
                                          if isinstance(s, dict)]
        comp = (j.get("compensation") or {}).get("compensationTierSummary", "")
        out.append(job(company, j.get("title"), " / ".join(l for l in locs if l), j.get("jobUrl"),
                       j.get("descriptionPlain") or strip_html(j.get("descriptionHtml", "")),
                       (j.get("publishedAt") or "")[:10], comp))
    return out


def fetch_workable(slug, company):
    st, js = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true", browser=True)
    must(st, js, "workable")
    out = []
    for j in (js or {}).get("jobs", []):
        locs = [", ".join(x for x in (j.get("city"), j.get("country")) if x)]
        locs += [", ".join(x for x in (l.get("city"), l.get("country")) if x) for l in j.get("locations", [])
                 if isinstance(l, dict)]
        out.append(job(company, j.get("title"), " / ".join(l for l in locs if l),
                       j.get("url") or j.get("shortlink"), strip_html(j.get("description", "")),
                       (j.get("published_on") or j.get("created_at") or "")[:10]))
    return out


def fetch_smartrecruiters(slug, company):
    out, offset = [], 0
    while offset < 1000:
        st, js = get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={offset}")
        if offset == 0:
            must(st, js, "smartrecruiters")
        items = (js or {}).get("content", [])
        for j in items:
            loc = j.get("location") or {}
            locstr = ", ".join(x for x in (loc.get("city"), loc.get("country")) if x)
            out.append(job(company, j.get("name"), locstr,
                           f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", "",
                           (j.get("releasedDate") or "")[:10]))
            out[-1]["_detail"] = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{j.get('id')}"
        if len(items) < 100:
            break
        offset += 100
    return out


def detail_smartrecruiters(j):
    st, js = get_json(j.pop("_detail"))
    secs = ((js or {}).get("jobAd") or {}).get("sections") or {}
    j["description"] = "\n".join(strip_html((v or {}).get("text", "")) for v in secs.values() if isinstance(v, dict))


def fetch_recruitee(slug, company):
    st, js = get_json(f"https://{slug}.recruitee.com/api/offers/", browser=True)
    must(st, js, "recruitee")
    out = []
    for j in (js or {}).get("offers", []):
        locs = [j.get("location", ""), j.get("city", "")] + [l.get("city", "") for l in j.get("locations", [])
                                                              if isinstance(l, dict)]
        out.append(job(company, j.get("title"), " / ".join(dict.fromkeys(l for l in locs if l)),
                       j.get("careers_url"),
                       strip_html((j.get("description") or "") + " " + (j.get("requirements") or "")),
                       (j.get("created_at") or "")[:10]))
    return out


def fetch_teamtailor(slug, company):
    base = f"https://{slug}" if "." in slug else f"https://{slug}.teamtailor.com"  # 独自ドメイン対応
    st, text, _ = http(f"{base}/jobs.rss", browser=True)
    must(st, text, "teamtailor")
    out = []
    for item in re.findall(r"<item>(.*?)</item>", text or "", re.S):
        def tag(t):
            m = re.search(rf"<{t}[^>]*>(.*?)</{t}>", item, re.S)
            return htmllib.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip() if m else ""
        desc = strip_html(tag("description"))
        loc = " / ".join(re.findall(r"<tt:name>(.*?)</tt:name>", item)) or tag("location")
        out.append(job(company, tag("title"), loc or ("London" if LOCATION_RE.search(desc[:500]) else ""),
                       tag("link"), desc, tag("pubDate")))
    return out


def fetch_workday(slug, company):
    host, site = slug.split("/", 1)
    tenant, wd = host.split(".", 1)
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    out, seen_paths = [], set()
    for text, cap in (("London", 600), ("Europe", 200), ("EMEA", 200)):
        offset = 0
        while offset < cap:
            st, js = get_json(f"{api}/jobs", method="POST", browser=True,
                              data={"limit": 20, "offset": offset, "searchText": text, "appliedFacets": {}})
            if offset == 0 and text == "London":
                must(st, js, "workday")
            items = (js or {}).get("jobPostings", [])
            for j in items:
                path = j.get("externalPath", "")
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                out.append(job(company, j.get("title"), j.get("locationsText", ""),
                               f"{base}/{site}{path}", "", j.get("postedOn", "")))
                out[-1]["_detail"] = f"{api}{path}"
            if len(items) < 20:
                break
            offset += 20
            time.sleep(0.3)
    return out


def detail_workday(j):
    st, js = get_json(j.pop("_detail"), browser=True)
    info = (js or {}).get("jobPostingInfo") or {}
    j["description"] = strip_html(info.get("jobDescription", ""))
    locs = [info.get("location", "")] + list(info.get("additionalLocations") or [])
    if any(locs):
        j["location"] = " / ".join(l for l in locs if l)


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "greenhouse_eu": lambda s, c: fetch_greenhouse(s, c, eu=True),
    "lever": fetch_lever,
    "lever_eu": lambda s, c: fetch_lever(s, c, eu=True),
    "ashby": fetch_ashby,
    "workable": fetch_workable,
    "smartrecruiters": fetch_smartrecruiters,
    "recruitee": fetch_recruitee,
    "teamtailor": fetch_teamtailor,
    "workday": fetch_workday,
}
DETAILERS = {"smartrecruiters": detail_smartrecruiters, "workday": detail_workday}


# ------------------------------------------------------------------ 採点
def score(j: dict, comp: dict) -> tuple[int, list]:
    s, why = 40, []
    title = j["title"]
    for pts, pat in SENIORITY:
        if re.search(pat, title, re.I):
            s += pts; why.append(f"Seniority+{pts}")
            break
    if re.search(r"planning|strategy|revops|revenue operations|bizops|business operations"
                 r"|sales operations|sales ops\b|field operations|field ops\b"
                 r"|\bgtm\b|go.to.market|forecast", title, re.I):
        s += 8; why.append("Role type+8")
    body = j["description"]
    for pts, pat, label in BODY_PLUS:
        if re.search(pat, body, re.I):
            s += pts; why.append(f"{label}+{pts}")
    for pts, pat, label in BODY_MINUS:
        if re.search(pat, body, re.I):
            s += pts; why.append(f"{label}{pts}")
    loc = j.get("location", "")
    if not LONDON_RE.search(loc):
        if UK_RE.search(loc) and not UK_OTHER_CITIES.search(loc):
            why.append("UK (may not be London)")
        else:
            m = EUROPE_RE.search(loc)
            why.append(f"Europe ({m.group(0) if m else 'Europe'})")  # location does not change the score
    if comp.get("region") == "Europe":
        s += 8; why.append("Europe HQ+8")
    v = float(comp.get("valuation_usd_b") or 0)
    pts = 8 if v >= 10 else 5 if v >= 3 else 3
    s += pts; why.append(f"Size ${v:g}B+{pts}")
    # PATCH36: salary is not used for scoring
    if not body:
        why.append("No description")
    return max(0, min(100, s)), why


# ------------------------------------------------------------------ 実行
def load_config() -> dict:
    if not CONFIG.exists():
        return {}
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def collect(companies: list, workers: int) -> tuple[list, list, set]:
    errors, failed = [], set()

    def one(c):
        try:
            jobs = FETCHERS[c["ats"]](c["ats_slug"], c["company"])
        except Exception as e:  # 1社の失敗で全体を止めない
            errors.append(f"{c['company']} ({c['ats']}): {e}")
            failed.add(c["company"])
            return []
        if not jobs:
            return []
        hits = [j for j in jobs if TITLE_INCLUDE.search(j["title"]) and not TITLE_EXCLUDE.search(j["title"])]
        det = DETAILERS.get(c["ats"])
        for j in hits:
            if det and "_detail" in j:
                det(j)
            j.pop("_detail", None)
        return [j for j in hits if LOCATION_RE.search(j["location"])]

    out = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(one, companies):
            out.extend(res)
    return out, errors, failed


def job_id(j: dict) -> str:
    return norm_key(j["company"]) + "|" + (j["url"] or j["title"]).split("?")[0]


def build_html(new: list, total: int, stats: dict, errors: list) -> str:
    today = dt.date.today().isoformat()
    rows = []
    for j in new:
        color = "#0a7d32" if j["score"] >= 75 else "#b26a00" if j["score"] >= 60 else "#666"
        rows.append(
            f"<tr><td style='font-weight:bold;color:{color}'>{j['score']}</td>"
            f"<td>{htmllib.escape(j['company'])}{' 🇪🇺' if j['region'] == 'Europe' else ''}"
            f"<br><span style='color:#888;font-size:12px'>${j['valuation_usd_b']}B / {j['type']}</span></td>"
            f"<td><a href='{htmllib.escape(j['url'])}'>{htmllib.escape(j['title'])}</a>"
            f"<br><span style='color:#888;font-size:12px'>{htmllib.escape(j['location'][:80])}</span></td>"
            f"<td style='font-size:12px'>{htmllib.escape(' / '.join(j['why']))}"
            f"{('<br>Salary: ' + htmllib.escape(j['salary'])) if j['salary'] else ''}</td></tr>")
    table = ("<table border='1' cellpadding='6' style='border-collapse:collapse;font-family:Arial;font-size:13px'>"
             "<tr style='background:#eee'><th>Score</th><th>Company</th><th>Role</th><th>Why</th></tr>"
             + "".join(rows) + "</table>") if rows else "<p>No new roles today.</p>"
    err = ("<p style='color:#b00'>Fetch errors (" + str(len(errors)) + " companies): "
           + htmllib.escape(", ".join(errors[:15])) + "</p>") if errors else ""
    return (f"<html><body style='font-family:Arial'>"
            f"<h2>Job Scout — London & Europe GTM roles at $1B+ companies ({today})</h2>"
            f"<p><b>{len(new)}</b> new roles · {total} matching live roles · "
            f"{stats['companies']} companies scanned ({stats['europe']} Europe-HQ)</p>"
            f"{table}{err}"
            f"<p style='color:#888;font-size:12px'>All matching live roles are in the attached CSV (jobs_current.csv). "
            f"Companies without a detected ATS: data/manual_review.csv ({stats['review']}).</p>"
            f"</body></html>")


def send_mail(cfg: dict, subject: str, html_body: str, attach: Path) -> str:
    """PATCH29: 標準的な形式（Date・Message-ID・テキスト版＋HTML版・text/csv添付）で送信し、Message-IDを返す"""
    from email.message import EmailMessage
    from email.utils import formatdate, make_msgid
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"Job Scout <{cfg['gmail_user']}>"
    msg["To"] = cfg["mail_to"]
    msg["Date"] = formatdate(localtime=True)
    mid = make_msgid(domain=cfg["gmail_user"].split("@")[-1])
    msg["Message-ID"] = mid
    text = re.sub(r"<(br|/p|/tr|/h\d|/li)[^>]*>", "\n", html_body, flags=re.I)
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", text)).strip()
    msg.set_content(text[:50000])
    msg.add_alternative(html_body, subtype="html")
    if attach and attach.exists():
        msg.add_attachment(attach.read_bytes(), maintype="text", subtype="csv", filename=attach.name)
    # PATCH46: 465が塞がれている環境では587(STARTTLS)にフォールバック
    def _smtp_connect():
        try:
            return smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30)
        except OSError as e:
            print("     465 blocked (%s) - falling back to 587" % e)
            s = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
            s.ehlo(); s.starttls(context=ssl.create_default_context()); s.ehlo()
            return s
    with _smtp_connect() as s:
        s.login(cfg["gmail_user"], cfg["gmail_app_password"])
        refused = s.send_message(msg)
    if refused:
        raise RuntimeError(f"Gmail refused recipients: {refused}")
    return mid


def locate_mail(cfg: dict, mid: str, wait: int = 20) -> str:
    """送ったメールがGmailのどこに入ったかを、IMAPで確認する（受信トレイ／迷惑メール／ゴミ箱など）"""
    import imaplib
    time.sleep(wait)
    try:
        M = imaplib.IMAP4_SSL("imap.gmail.com")
        M.login(cfg["gmail_user"], cfg["gmail_app_password"])
        box = None
        typ, boxes = M.list()
        for line in boxes or []:
            line = line.decode(errors="replace")
            if "\\All" in line:
                box = line.rsplit(' "/" ', 1)[-1].strip()
                break
        M.select(box or '"[Gmail]/All Mail"', readonly=True)
        typ, data = M.search(None, "X-GM-RAW", f'"rfc822msgid:{mid.strip("<>")}"')
        ids = (data[0] or b"").split()
        if not ids:
            M.logout()
            return "NOT FOUND in Gmail (not delivered, or not yet arrived)"
        typ, d = M.fetch(ids[-1], "(X-GM-LABELS)")
        M.logout()
        raw = d[0].decode(errors="replace") if isinstance(d[0], bytes) else str(d[0])
        labels = re.search(r"X-GM-LABELS \((.*?)\)", raw)
        labels = labels.group(1) if labels else raw
        where = "INBOX" if "\\Inbox" in labels else "SPAM" if "\\Spam" in labels else \
                "TRASH" if "\\Trash" in labels else "NOT IN INBOX (archived / sent only)"
        return f"{where}  [labels: {labels}]"
    except Exception as e:
        return f"could not check via IMAP ({e.__class__.__name__}: {e})"



def _wait_for_network(timeout_min=20):
    """Block until DNS resolves, so a wake-from-sleep run does not start offline."""
    import socket as _s, time as _t
    deadline = _t.time() + timeout_min * 60
    attempt = 0
    while _t.time() < deadline:
        try:
            _s.getaddrinfo("smtp.gmail.com", 465)
            if attempt:
                print("Network is up (after %d retries)" % attempt)
            return True
        except OSError:
            attempt += 1
            print("Waiting for network... retry %d" % attempt)
            _t.sleep(30)
    print("[ABORT] No network after %d min - skipping this run" % timeout_min)
    raise SystemExit(75)


def _send_mail_retry(cfg, subject, body, attach, tries=4):
    import time as _t
    for i in range(1, tries + 1):
        try:
            return send_mail(cfg, subject, body, attach)
        except OSError as e:
            if i == tries:
                raise
            wait = 60 * i
            print("[WARN] Mail send failed (%s). Retry %d/%d in %ds" % (e, i, tries, wait))
            _t.sleep(wait)


def main():
    _wait_for_network()
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="write the HTML preview instead of sending email")
    ap.add_argument("--company")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--min-score", type=int, default=0, help="minimum score to notify (default 0 = all)")
    args = ap.parse_args()
    started = time.time()
    print(f"=== fetch_jobs {dt.datetime.now():%Y-%m-%d %H:%M} ===")

    with MASTER_CSV.open(newline="", encoding="utf-8") as f:
        master = list(csv.DictReader(f))
    comp_by_key = {norm_key(r["company"]): r for r in master}
    companies = [r for r in master if r.get("ats") in FETCHERS and (
        r.get("ats_status") in USE_STATUSES
        or (INCLUDE_GUESS and r.get("ats_status") == "found_medium"))]
    # PATCH13: 上場企業のWorkable推測は除外（大企業はWorkableをほぼ使わない）、3日連続失敗はスキップ
    fails = json.loads(FAIL_JSON.read_text(encoding="utf-8")) if FAIL_JSON.exists() else {}
    skipped = [r for r in companies if fails.get(norm_key(r["company"]), 0) >= 3]
    companies = [r for r in companies
                 if not (r.get("type") == "public" and r.get("ats_status") == "found_medium"
                         and r.get("ats") == "workable")
                 and fails.get(norm_key(r["company"]), 0) < 3]
    if skipped:
        print(f"Skipped after 3 consecutive fetch failures: {len(skipped)} companies")
    if args.company:
        companies = [r for r in companies if norm_key(r["company"]) == norm_key(args.company)]
        if not companies:
            sys.exit(f"[ERROR] {args.company} has no detected ATS (check detect_ats.py results)")
        args.dry_run = True
    print(f"Companies to fetch: {len(companies)}")

    jobs, errors, failed = collect(companies, args.workers)
    if USE_SITE_SCRAPE and not args.company:
        try:
            import site_jobs
            ok = lambda t: bool(TITLE_INCLUDE.search(t)) and not TITLE_EXCLUDE.search(t)
            s_jobs, s_err = site_jobs.fetch_all(ok)
            have = {norm_key(j["company"]) + "|" + re.sub(r"\W+", "", j["title"].lower()) for j in jobs}
            for j in s_jobs:
                k = norm_key(j["company"]) + "|" + re.sub(r"\W+", "", j["title"].lower())
                if k not in have:
                    have.add(k)
                    jobs.append(j)
            errors.extend(s_err)
        except ImportError:
            pass
    if not args.dry_run and not args.company:
        for r in companies:
            k = norm_key(r["company"])
            if r["company"] in failed:
                fails[k] = fails.get(k, 0) + 1
            else:
                fails.pop(k, None)
        FAIL_JSON.write_text(json.dumps(fails, ensure_ascii=False, indent=1), encoding="utf-8")
    for j in jobs:
        c = comp_by_key[norm_key(j["company"])]
        j["score"], j["why"] = score(j, c)
        j.update(region=c["region"], valuation_usd_b=c["valuation_usd_b"], type=c["type"])
        if j.get("source") == "site":
            j["why"].append("From careers site (no description)")
        elif c.get("ats_status") == "found_medium":
            j["why"].append("ATS guessed (may be another company)")
    uniq = {}
    for j in jobs:
        uniq.setdefault(job_id(j), j)
    jobs = sorted(uniq.values(), key=lambda j: (-j["score"], j["region"] != "Europe"))

    with CURRENT_CSV.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["score", "company", "region", "valuation_usd_b", "title", "location", "salary",
                    "posted", "url", "reasons"])
        for j in jobs:
            w.writerow([j["score"], j["company"], j["region"], j["valuation_usd_b"], j["title"],
                        j["location"], j["salary"], j["posted"], j["url"], " / ".join(j["why"])])

    # PATCH27: Claude Code での評価用に、本文付きの JSON も出力
    (DATA / "jobs_current.json").write_text(json.dumps([
        {"company": j["company"], "title": j["title"], "location": j["location"], "url": j["url"],
         "salary": j.get("salary", ""), "posted": j.get("posted", ""), "score": j["score"],
         "region": j.get("region"), "valuation_usd_b": j.get("valuation_usd_b"), "type": j.get("type"),
         "source": j.get("source") or "auto", "description": (j.get("description") or "")[:8000],
         "why": j.get("why", [])} for j in jobs], ensure_ascii=False), encoding="utf-8")

    seen = json.loads(SEEN_JSON.read_text(encoding="utf-8")) if SEEN_JSON.exists() else {}
    today = dt.date.today().isoformat()
    new = [j for j in jobs if job_id(j) not in seen and j["score"] >= args.min_score]

    review_n = 0
    if REVIEW_CSV.exists():
        with REVIEW_CSV.open(encoding="utf-8-sig") as f:
            review_n = max(0, sum(1 for _ in f) - 1)
    stats = {"companies": len(companies), "europe": sum(1 for c in companies if c["region"] == "Europe"),
             "review": review_n}
    body = build_html(new, len(jobs), stats, errors)

    print(f"Matching roles: {len(jobs)} ({len(new)} new) / fetch errors: {len(errors)} / "
          f"{(time.time() - started) / 60:.1f} min")
    for j in new[:20]:
        print(f"  [{j['score']:>3}] {j['company']} — {j['title']} ({j['location'][:40]})")

    if args.dry_run:
        PREVIEW_HTML.write_text(body, encoding="utf-8")
        print(f"[DRY RUN] Preview: {PREVIEW_HTML}")
        return

    cfg = load_config()
    if not all(cfg.get(k) for k in ("gmail_user", "gmail_app_password", "mail_to")):
        sys.exit("[ERROR] Email settings missing in config.json")
    subject = f"[Job Scout] {len(new)} new roles - London & Europe, $1B+ - {today}"
    # PATCH45: 取得失敗が多すぎる回はメールを送らない
    try:
        _tot = len(targets)
    except Exception:
        _tot = 0
    try:
        _err = int(err_count)
    except Exception:
        _err = 0
    if _tot and _err > _tot * 0.5:
        print('[ABORT] %d/%d fetches failed - not sending mail' % (_err, _tot))
        raise SystemExit(75)
    mid = _send_mail_retry(cfg, subject, body, CURRENT_CSV)
    for j in new:
        seen[job_id(j)] = today
    live = {job_id(j) for j in jobs}
    cutoff = (dt.date.today() - dt.timedelta(days=90)).isoformat()
    seen = {k: v for k, v in seen.items() if k in live or v >= cutoff}  # 掲載終了から時間が経ったものは整理
    SEEN_JSON.write_text(json.dumps(seen, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[OK] Email sent to {cfg['mail_to']}  Message-ID {mid}")
    print("     Checking where Gmail filed it (20s)...")
    print("     →", locate_mail(cfg, mid))


if __name__ == "__main__":
    main()
