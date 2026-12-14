#!/usr/bin/env python3
"""
自社採用サイトからの求人取得（job-scout拡張 Step 3b）

Revolutのように、ATSを使わず自社開発の採用サイトで求人を出している企業について、
Playwright（実際のブラウザ）で採用ページを開き、求人リンクを直接読み取る。

対象企業は data/site_targets.csv で管理する（company,careers_url,memo）。

使い方:
  python3 site_jobs.py --build              # 判定できなかった企業から対象リストを作る（採用ページURLが分かっているもの）
  python3 site_jobs.py --test "Revolut"     # 1社だけ読み取って結果を表示
  python3 site_jobs.py --check              # 登録済みの全社を点検（URL差し替え・ATS切り替え・無効化）
fetch_jobs.py から毎日自動で呼ばれる。
"""
from __future__ import annotations

import argparse
import csv
import re
import sys

from build_company_master import DATA, MASTER_CSV, norm_key

TARGETS_CSV = DATA / "site_targets.csv"

# 採用ページURLが確実に分かっている企業（初期値） PATCH16
SEED = [
    ("Revolut", "https://www.revolut.com/careers/", "自社採用サイト"),
    ("Mistral AI", "https://mistral.ai/careers", "Leverから移行済み"),
    ("Checkout.com", "https://www.checkout.com/careers", ""),
]

OTHER_CITIES = re.compile(
    r"\b(berlin|paris|amsterdam|dublin|new york|san francisco|madrid|barcelona|lisbon|munich|"
    r"stockholm|singapore|dubai|toronto|sydney|tel aviv|warsaw|krak[oó]w|porto|milan|zurich|"
    r"vilnius|bangalore|bengaluru|austin|seattle|chicago|boston|tokyo|hong kong|sao paulo|"
    r"mexico city|vienna|prague|copenhagen|oslo|helsinki|brussels|luxembourg|cyprus|limassol|"
    r"tallinn|riga|bucharest|sofia|athens|istanbul|cape town|sydney|melbourne|manila|delhi|mumbai)\b",
    re.I)
LONDON = re.compile(r"lond(?:on|res|ra)(?![a-z])", re.I)  # 前の語と連結されていても検出

JOB_HREF = re.compile(  # PATCH18: 判定パターンを拡張
    r"/(?:jobs?|positions?|openings?|vacanc(?:y|ies)|roles?|opportunit(?:y|ies)|stellen|offres?|empleo)/[^/?#]{3,}|"
    r"[?&](?:gh_jid|ashby_jid|lever_id|jobid|job_id|jid|vacancy_id)=|"
    r"/careers?/[a-z0-9]+(?:-[a-z0-9]+){2,}/?(?:$|[?#])|"
    r"welcometothejungle\.com/.+/jobs/|\.jobs\.personio\.(?:de|com)/job/|join\.com/companies/[^/]+/\d+|"
    r"jobs\.lever\.co/[^/]+/[0-9a-f-]{8,}|jobs\.ashbyhq\.com/[^/]+/[0-9a-f-]{8,}|"
    r"boards\.greenhouse\.io/[^/]+/jobs/\d+|apply\.workable\.com/(?:[^/]+/)?j/", re.I)  # PATCH21
JOB_BOARD_HOSTS = re.compile(
    r"welcometothejungle\.com|jobs\.personio\.|join\.com|bamboohr\.com|pinpointhq\.com|comeet\.(?:com|co)|"
    r"breezy\.hr|jobs\.jobvite\.com|recruitee\.com|teamtailor\.com|smartrecruiters\.com|workable\.com|"
    r"jobylon\.com|softgarden\.io|lever\.co|ashbyhq\.com|greenhouse\.io|myworkdayjobs\.com|"
    r"careers\.hibob\.com|ats\.rippling\.com|dover\.com/apply", re.I)
LISTING_TEXT = re.compile(
    r"open (?:positions|roles|jobs|vacancies)|(?:view|see|browse|explore|search)(?: all)? (?:jobs|roles|openings|"
    r"positions|opportunities|vacancies|open)|all (?:jobs|roles|openings|positions)|job openings|current (?:openings|"
    r"vacancies)|we'?re hiring|career opportunities|find (?:a|your) (?:job|role)|join (?:us|the team)|"
    r"offres d.emploi|nos offres|voir (?:les|toutes les) offres|rejoignez|recrutement|"      # PATCH19: 仏
    r"stellenangebote|offene stellen|alle (?:jobs|stellen)|jobs ansehen|jobb?örse|"            # 独
    r"ofertas de empleo|vacantes|posizioni aperte|lavora con noi|vacatures|lediga jobb", re.I) # 西伊蘭瑞
CAREERS_TEXT = re.compile(r"^\s*(?:careers?|jobs|karriere|carri[eè]res?|carreras|lavora con noi|work with us|"
                          r"join us|careers at .+)\s*$", re.I)
STRONG_LISTING = re.compile(r"(?:see|view|browse|explore|search|find)(?:\s+\w+){0,2}\s+(?:jobs|roles|openings|"
                            r"positions|opportunities|vacancies)|open (?:positions|roles|jobs)|"
                            r"all (?:jobs|roles|openings)", re.I)
FILTER_PARAMS = re.compile(r"dep(?:ar)?t|team|categor|function|discipline|area|tag", re.I)


def clean_listing_url(u: str) -> str:
    """部門などで絞り込まれた一覧URLから、絞り込みを外す（勤務地の絞り込みは残す）"""
    import urllib.parse as up
    q = up.urlparse(u)
    if not q.query:
        return u
    keep = [(k, v) for k, v in up.parse_qsl(q.query) if not FILTER_PARAMS.search(k)]
    return up.urlunparse(q._replace(query=up.urlencode(keep)))
LISTING_HREF = re.compile(r"/(?:jobs|positions|openings|open-positions|open-roles|vacancies|job-search|search)(?:/|$|\?)|"
                          r"/careers/(?:team|teams|departments?|jobs|search|positions)", re.I)
NAV_WORDS = {"log in", "login", "sign up", "sign in", "contact", "about", "blog", "press", "privacy", "cookies"}


def is_job_link(it: dict) -> bool:
    text = (it.get("text") or "").split("\n")[0].strip()
    return bool(JOB_HREF.search(it.get("href") or "")) and 4 <= len(text) <= 150 and text.lower() not in NAV_WORDS


def same_site(a: str, b: str) -> bool:
    import urllib.parse as up
    ha, hb = up.urlparse(a).netloc.lower(), up.urlparse(b).netloc.lower()
    return ".".join(ha.split(".")[-2:]) == ".".join(hb.split(".")[-2:])

EXTRACT_JS = """els => els.map(a => {
  let card = a;
  for (let i = 0; i < 4 && card.parentElement; i++) {
    const parent = card.parentElement;
    // 親要素に他の求人リンクが含まれたら、そこで止める（隣の求人の勤務地を拾わないため）
    if (parent.querySelectorAll('a[href]').length > 1 || (parent.innerText || '').length > 400) break;
    card = parent;
  }
  return {text: (a.innerText || '').trim().slice(0, 200), href: a.href, ctx: (card.innerText || '').slice(0, 400)};
})"""


EU_CITY = re.compile(
    r"(?:berlin|munich|m[uü]nchen|hamburg|frankfurt|amsterdam|rotterdam|stockholm|copenhagen|oslo|helsinki|"
    r"dublin|paris|madrid|barcelona|lisbon|porto|milan|zurich|z[uü]rich|geneva|vienna|brussels|luxembourg|"
    r"prague|warsaw|krak[oó]w|budapest|bucharest|athens|tallinn|riga|vilnius|limassol)(?![a-z])", re.I)


def load_targets() -> list:
    if not TARGETS_CSV.exists():
        return []
    with TARGETS_CSV.open(newline="", encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f)
                if (r.get("company") or "").strip() and (r.get("careers_url") or "").startswith("http")
                and not (r.get("company") or "").startswith("#")]


def build_targets(types=("unicorn",)):
    import detect_ats as d
    cache = d.load_cache()
    with MASTER_CSV.open(newline="", encoding="utf-8") as f:
        master = list(csv.DictReader(f))
    existing = {norm_key(r["company"]) for r in load_targets()}
    rows = []
    for name, url, memo in SEED:
        if norm_key(name) not in existing:
            rows.append({"company": name, "careers_url": url, "memo": memo})
            existing.add(norm_key(name))
    master.sort(key=lambda r: (r["region"] != "Europe", -float(r["valuation_usd_b"] or 0)))
    for r in master:
        k = norm_key(r["company"])
        c = cache.get(k, {})
        if r["type"] not in types or k in existing:
            continue
        if c.get("ats_status") not in ("not_found", "unsupported"):
            continue
        url = c.get("careers_url") or ""
        if url.startswith("http"):
            rows.append({"company": r["company"], "careers_url": url,
                         "memo": f"{r['region']} / ${r['valuation_usd_b']}B / 自動追加"})
            existing.add(k)
    new_file = not TARGETS_CSV.exists()
    with TARGETS_CSV.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["company", "careers_url", "memo"])
        if new_file:
            w.writeheader()
        w.writerows(rows)
    print(f"[OK] {len(rows)} 社を追加しました: {TARGETS_CSV}")
    print("     採用ページのURLが違う企業は、ファイルを開いて直接修正してください。")


class SiteReader:
    def __init__(self):
        from playwright.sync_api import sync_playwright
        from detect_ats import BROWSER_UA
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._ctx = self._browser.new_context(user_agent=BROWSER_UA, locale="en-GB")

    def read(self, url: str, with_requests: bool = False):
        page = self._ctx.new_page()
        reqs = []
        page.on("request", lambda r: reqs.append(r.url))
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3000)
            for label in ("Accept all", "Accept All", "Accept all cookies", "Accept", "Allow all", "I agree",
                          "Agree", "Alle akzeptieren", "Akzeptieren", "Tout accepter", "Accepter", "Aceptar todo"):
                try:
                    btn = page.get_by_role("button", name=label, exact=True)
                    if btn.count():
                        btn.first.click(timeout=1500)
                        page.wait_for_timeout(1500)
                        break
                except Exception:
                    pass
            page.wait_for_timeout(1500)
            for _ in range(3):   # 下までスクロールして遅延読み込みの求人も表示
                page.mouse.wheel(0, 20000)
                page.wait_for_timeout(1000)
            items = []
            for fr in page.frames:   # iframe（埋め込みの求人リスト）の中も読む
                try:
                    items += fr.eval_on_selector_all("a[href]", EXTRACT_JS)
                except Exception:
                    pass
            return (items, reqs, page.url) if with_requests else items
        finally:
            page.close()

    def discover(self, url: str, depth: int = 0) -> dict:
        """採用ページを点検し、求人一覧のページ・ATSを探す（トップページなら Careers をたどって再探索）"""
        items, reqs, final = self.read(url, with_requests=True)
        result = {"url": final, "items": items, "listing": "", "ats": None}
        result["ats"] = find_ats(items, reqs, final)
        if not result["ats"]:
            short = [i.get("href") for i in items if re.search(r"apply\.workable\.com/j/[A-Za-z0-9]+", i.get("href") or "")]
            if short:   # 短縮リンク（apply.workable.com/j/XXXX）を1件開くと、会社の識別子が分かる
                try:
                    s_items, s_reqs, s_final = self.read(short[0], with_requests=True)
                    result["ats"] = find_ats([], s_reqs, s_final)
                except Exception:
                    pass
        if result["ats"] or sum(map(is_job_link, items)) >= 1:
            result["listing"] = final if not result["ats"] else ""
            return result
        cands = []
        for it in items:
            href, text = it.get("href") or "", (it.get("text") or "").strip()
            if not href.startswith("http") or href.split("#")[0] == final.split("#")[0]:
                continue
            first = text.split("\n")[0]
            if JOB_BOARD_HOSTS.search(href):
                rank = 0
            elif STRONG_LISTING.search(first):
                rank = 1
            elif LISTING_TEXT.search(first) or (LISTING_HREF.search(href) and same_site(href, final)):
                rank = 2
            elif depth == 0 and (CAREERS_TEXT.match(first) or re.search(r"/(?:careers?|jobs|karriere)(?:/|$)", href, re.I)):
                rank = 3
            else:
                continue
            if href not in [c for _, c in cands]:
                cands.append((rank, href))
        cands = [h for _, h in sorted(cands, key=lambda x: x[0])]
        second = []
        for href in cands[:6]:
            try:
                sub, sreqs, sfinal = self.read(href, with_requests=True)
            except Exception:
                continue
            ats = find_ats(sub, sreqs, sfinal)
            if ats:
                result["ats"] = ats
                return result
            if sum(map(is_job_link, sub)) >= 1:
                result.update(listing=clean_listing_url(sfinal), items=sub)
                return result
            second.append(sfinal)
        if depth == 0:   # 2段階目: たどった先（Careersページなど）から、さらに求人一覧を探す
            for href in second[:2]:
                try:
                    sub = self.discover(href, depth=1)
                except Exception:
                    continue
                if sub["ats"] or sub["listing"]:
                    return sub
        return result

    def close(self):
        try:
            self._browser.close()
            self._pw.stop()
        except Exception:
            pass


def is_ats_url(u: str) -> bool:
    import detect_ats as d
    return d._is_ats_host(u)


API_PATTERNS = [  # PATCH17: search_ats.py に依存しないよう、ここに持つ
    ("ashby", r"api\.ashbyhq\.com/posting-api/job-board/([A-Za-z0-9_.%-]+)"),
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([a-z0-9_-]+)"),
    ("greenhouse_eu", r"boards-api\.eu\.greenhouse\.io/v1/boards/([a-z0-9_-]+)"),
    ("lever", r"api\.lever\.co/v0/postings/([a-z0-9_.-]+)"),
    ("lever_eu", r"api\.eu\.lever\.co/v0/postings/([a-z0-9_.-]+)"),
    ("smartrecruiters", r"api\.smartrecruiters\.com/v1/companies/([A-Za-z0-9_-]+)"),
    ("workable", r"apply\.workable\.com/api/v\d/(?:widget/)?accounts/([a-z0-9_-]+)"),
]


def find_ats(items: list, reqs: list, final: str):
    import detect_ats as d
    blob = " ".join("href=//" + (i.get("href") or "").split("//", 1)[-1] for i in items)
    blob += " " + " ".join("href=//" + r.split("//", 1)[-1] for r in reqs) + " href=//" + final.split("//", 1)[-1]
    cands, _ = d.detect_in_html(blob)
    joined = " ".join(reqs)
    for ats, pat in API_PATTERNS:
        for m in re.finditer(pat, joined, re.I):
            slug = m.group(1).strip(".-")
            if slug and slug.lower() not in d.BAD_SLUGS and (ats, slug) not in cands:
                cands.insert(0, (ats, slug))
    cands = [(a, sl) for a, sl in cands if not (a == "workable" and sl.lower() in ("j", "api"))]  # 短縮リンクの「j」を除外
    return cands[0] if cands else None


def check_targets(retry_off: bool = False):
    """site_targets.csv の全社を点検し、URLの差し替え・ATSへの切り替え・無効化を行う"""
    import datetime as dt
    import detect_ats as d
    targets = []
    with TARGETS_CSV.open(newline="", encoding="utf-8-sig") as f:
        targets = list(csv.DictReader(f))
    with MASTER_CSV.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields, rows = reader.fieldnames, list(reader)
    cache = d.load_cache()
    reader_ = SiteReader()
    today = dt.date.today().isoformat()
    stat = {"ok": 0, "moved": 0, "ats": 0, "off": 0, "err": 0}
    out = []
    try:
        for i, t in enumerate(targets, 1):
            name, url = (t.get("company") or "").strip(), (t.get("careers_url") or "").strip()
            if retry_off and name.startswith("#") and "無効化" in (t.get("memo") or ""):
                name = name.lstrip("#").strip()
                t["company"] = name
            elif retry_off or not name or name.startswith("#") or not url.startswith("http"):
                out.append(t); continue
            try:
                res = reader_.discover(url)
            except Exception as e:
                t["memo"] = f"点検エラー（{e.__class__.__name__}）{today}"
                stat["err"] += 1; out.append(t)
                print(f"[{i}/{len(targets)}] ERR  {name:<30} {e.__class__.__name__}: {str(e)[:80]}")
                continue
            if res["ats"]:
                ats, slug = res["ats"]
                if d.CHECKERS[ats](slug, name) in ("high", "medium"):
                    k = norm_key(name)
                    c = dict(cache.get(k, {}))
                    c.update(ats=ats, ats_slug=slug, ats_status="found_high", ats_checked_at=today,
                             reason="採用サイトの表示から判定", careers_url=url)
                    cache[k] = c
                    stat["ats"] += 1
                    print(f"[{i}/{len(targets)}] ATS  {name:<30} {ats}:{slug}（ATS方式に切り替え）")
                    continue   # site_targets からは外す（ATSのAPIで取得するため）
            if res["listing"]:
                if res["listing"].rstrip("/") != url.rstrip("/"):
                    t["memo"] = f"求人一覧に差し替え（元: {url}）"
                    t["careers_url"] = res["listing"]
                    stat["moved"] += 1
                    print(f"[{i}/{len(targets)}] MOVE {name:<30} {res['listing']}")
                else:
                    stat["ok"] += 1
                    if "無効化" in (t.get("memo") or ""):
                        t["memo"] = f"再点検でOK {today}"
                    print(f"[{i}/{len(targets)}] OK   {name:<30}")
            else:
                sample = [(it.get("text") or "").split("\n")[0].strip()[:25] for it in res["items"]]
                sample = [x for x in sample if x][:6]
                t["company"] = "#" + name
                t["memo"] = (f"求人一覧が見つからないため無効化 {today}（URLを直したら先頭の#を消す）"
                             f" リンク{len(res['items'])}件: " + " / ".join(sample))
                stat["off"] += 1
                print(f"[{i}/{len(targets)}] OFF  {name:<30} リンク{len(res['items'])}件 例: {' / '.join(sample)[:70]}")
            out.append(t)
    finally:
        reader_.close()
        d.save_cache(cache)
        d.write_outputs(rows, fields, cache)
    with TARGETS_CSV.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["company", "careers_url", "memo"])
        w.writeheader()
        w.writerows(out)
    print(f"\nそのまま使える {stat['ok']} / 求人一覧に差し替え {stat['moved']} / ATS方式に切り替え {stat['ats']} / "
          f"無効化 {stat['off']} / エラー {stat['err']}")


def extract_jobs(company: str, items: list, title_ok) -> list:
    out, seen = [], set()
    for it in items:
        title = (it.get("text") or "").split("\n")[0].strip()
        href = it.get("href") or ""
        if not title or not href.startswith("http") or href in seen or not title_ok(title):
            continue
        ctx = (it.get("text") or "") + " " + (it.get("ctx") or "")
        eu = EU_CITY.search(ctx)
        if LONDON.search(ctx):
            loc = "London"
        elif eu:   # PATCH30: 欧州の都市も対象にする
            loc = eu.group(0).title()
        elif OTHER_CITIES.search(ctx):
            continue
        else:
            loc = "Location unknown"
        seen.add(href)
        out.append({"company": company, "title": title, "location": loc, "url": href,
                    "description": "", "posted": "", "salary": "", "source": "site"})
    return out


def fetch_all(title_ok, log=print) -> tuple[list, list]:
    targets = load_targets()
    if not targets:
        return [], []
    try:
        reader = SiteReader()
    except Exception as e:
        return [], [f"採用サイト直接取得: Playwrightを起動できません（{e.__class__.__name__}）"]
    jobs, errors = [], []
    try:
        for t in targets:
            try:
                items = reader.read(t["careers_url"])
                if sum(map(is_job_link, items)) < 1:
                    items = reader.discover(t["careers_url"])["items"]
                found = extract_jobs(t["company"], items, title_ok)
                jobs.extend(found)
            except Exception as e:
                errors.append(f"{t['company']} (site): {e.__class__.__name__}")
    finally:
        reader.close()
    log(f"採用サイト直接取得: {len(targets)} 社 / 該当 {len(jobs)} 件 / エラー {len(errors)} 社")
    return jobs, errors


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--public", action="store_true", help="--build で上場企業も対象にする")
    ap.add_argument("--test")
    ap.add_argument("--check", action="store_true", help="登録済みの全社を点検してURLを自動修正")
    ap.add_argument("--retry-off", action="store_true", help="--check で、無効化した企業だけを再点検")
    args = ap.parse_args()
    if args.check:
        check_targets(retry_off=args.retry_off)
    elif args.build:
        build_targets(("unicorn", "public") if args.public else ("unicorn",))
    elif args.test:
        import fetch_jobs as f
        t = [r for r in load_targets() if norm_key(r["company"]) == norm_key(args.test)]
        if not t:
            sys.exit(f"[ERROR] site_targets.csv に「{args.test}」がありません（--build を先に実行）")
        reader = SiteReader()
        try:
            res = reader.discover(t[0]["careers_url"])
        finally:
            reader.close()
        items = res["items"]
        print(f"求人一覧: {res['listing'] or '見つからず'} / ATS: {res['ats'] or 'なし'}")
        ok = lambda s: bool(f.TITLE_INCLUDE.search(s)) and not f.TITLE_EXCLUDE.search(s)
        jobs = extract_jobs(t[0]["company"], items, ok)
        print(f"リンク {len(items)} 件を読み取り / 該当求人 {len(jobs)} 件")
        for j in jobs:
            print(f"  {j['title']} | {j['location']} | {j['url']}")
        if not jobs:
            sample = [i["text"].split("\n")[0] for i in items if i.get("text")][:25]
            print("（参考）読み取れたリンクの例:", " / ".join(sample))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
