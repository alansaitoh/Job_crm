#!/usr/bin/env python3
"""Load job-scout companies and postings into Salesforce.

Design notes (the "why", for the interview as much as for future me):

* Only companies that currently have a posting are loaded, not all 4,336 in the
  master. An Account with no posting is noise, and it would burn API calls to
  keep 4,000 empty rows in sync.
* Everything is written with upsert keyed on an External ID, so the loader is
  idempotent: running it three times in a row leaves the org identical to
  running it once. No dedupe step, no "delete then insert".
* Fields a human or the LLM owns (Decision__c, Core_Function__c, Fit_*, ...)
  are deliberately NOT in the payload. Omitted fields are left alone on update,
  so tomorrow's run cannot reset a decision Alan made today.
* A Pipeline_Run__c row is written BEFORE the work starts, with Status Failed.
  If the process dies, that row survives as evidence. It is updated to
  Success/Partial at the end. Optimistic logging loses exactly the runs you
  most need to see.
* Salesforce reports remaining API calls in the Sforce-Limit-Info response
  header. Developer Edition allows 15,000 per 24h, so the loader records what
  it used rather than guessing.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "v68.0"
BATCH = 200  # sObject Collections hard limit

SCOUT = pathlib.Path(os.environ.get("JOB_SCOUT_DATA",
                     str(pathlib.Path.home() / "job-scout" / "company_master" / "data")))
MASTER_CSV = SCOUT / "companies_master.csv"
CURRENT_CSV = SCOUT / "jobs_current.csv"
SEEN_JSON = SCOUT / "jobs_seen.json"

SOURCE_PATTERNS = [
    ("greenhouse", r"greenhouse\.io"),
    ("ashby", r"ashbyhq\.com"),
    ("lever", r"lever\.co"),
    ("recruitee", r"recruitee\.com"),
    ("smartrecruiters", r"smartrecruiters\.com"),
    ("workable", r"workable\.com"),
    ("teamtailor", r"teamtailor\.com"),
    ("workday", r"myworkdayjobs\.com"),
    ("successfactors", r"successfactors\."),
]


# ----------------------------------------------------------------- auth & http

def _sf_json(args):
    out = subprocess.run(["sf"] + args + ["--json"], capture_output=True, text=True)
    try:
        return json.loads(out.stdout)
    except ValueError:
        return {}


def _looks_like_token(t):
    """A real Salesforce session id is one long token with no spaces.
    `sf org display` returns the literal string
    "[REDACTED] Use 'sf org auth show-access-token' to view" instead of the
    token, which is exactly what made every write fail with
    INVALID_AUTH_HEADER. So reject anything that is short, contains spaces, or
    says REDACTED, rather than trusting the field name."""
    t = (t or "").strip()
    return bool(t) and " " not in t and "REDACTED" not in t.upper() and len(t) > 40


def _token_candidates(alias):
    """Several ways to get a token, newest-CLI first. Each is validated against
    a real API call before use, because which one works depends on the CLI
    version and guessing has already cost an hour."""
    cands = []

    out = subprocess.run(
        ["sf", "org", "auth", "show-access-token", "--target-org", alias],
        capture_output=True, text=True)
    if out.returncode == 0:
        for line in out.stdout.splitlines():
            if _looks_like_token(line):
                cands.append(("org auth show-access-token", line.strip()))
                break

    d = _sf_json(["org", "auth", "show-access-token", "--target-org", alias])
    tok = d.get("result")
    if isinstance(tok, dict):
        tok = tok.get("accessToken") or tok.get("token")
    if _looks_like_token(tok):
        cands.append(("org auth show-access-token --json", str(tok).strip()))

    d = _sf_json(["org", "display", "--target-org", alias])
    tok = (d.get("result") or {}).get("accessToken")
    if _looks_like_token(tok):
        cands.append(("org display --json", str(tok).strip()))

    return cands


def instance_url(alias):
    d = _sf_json(["org", "display", "--target-org", alias])
    r = d.get("result") or {}
    url = r.get("instanceUrl")
    if not url:
        sys.exit("instanceUrl が取得できません。sf org display --target-org %s を確認してください。" % alias)
    return url.rstrip("/"), r.get("username", "?")


def _probe(base, token):
    """Does this token actually work? One cheap GET decides it."""
    req = urllib.request.Request(base + "/services/data/%s/limits" % API)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status == 200
    except urllib.error.HTTPError:
        return False
    except Exception:
        return None  # transport problem, not an auth verdict


def org_credentials(alias, quiet=False):
    base, username = instance_url(alias)
    cands = _token_candidates(alias)
    if not cands:
        sys.exit("使えるトークンが取得できませんでした。\n"
                 "  sf org auth show-access-token --target-org %s\n"
                 "を手で実行して、トークンが表示されるか確認してください。" % alias)
    for source, token in cands:
        verdict = _probe(base, token)
        if verdict is True:
            if not quiet:
                print("認証OK: %s  (取得元: %s)" % (username, source))
            return base, token
        if verdict is None:
            for _ in range(3):
                time.sleep(5)
                if _probe(base, token) is True:
                    if not quiet:
                        print("認証OK: %s  (取得元: %s, 再試行後)" % (username, source))
                    return base, token
        if not quiet:
            print("  不可: %s" % source)
    sys.exit("どのトークンもAPIを通りませんでした（試した取得元: %s）"
             % ", ".join(c[0] for c in cands))


class Api(object):
    def __init__(self, base, token, refresh=None):
        self.base = base
        self.token = token
        self.refresh = refresh
        self.calls = 0
        self.used = None
        self.limit = None

    def limits(self):
        """GET /limits is a cheap, reliable read of the daily API allowance,
        and unlike the Sforce-Limit-Info header it is always present."""
        d = self._request("GET", "/services/data/%s/limits" % API) or {}
        api = d.get("DailyApiRequests") or {}
        return api.get("Max"), api.get("Remaining")

    def _request(self, method, path, payload=None, _refreshed=False):
        url = path if path.startswith("http") else self.base + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        last = None
        for attempt in range(1, 5):
            # A fresh Request each attempt: a half-sent one must not be reused.
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Authorization", "Bearer " + self.token)
            req.add_header("Content-Type", "application/json")
            req.add_header("Accept", "application/json")
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    self.calls += 1
                    self._read_limit(r.headers.get("Sforce-Limit-Info"))
                    body = r.read()
                    return json.loads(body) if body else None
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:500]
                # Access tokens expire. Treat 401 as routine: refresh once, retry.
                if e.code == 401 and not _refreshed and self.refresh:
                    print("    401 -> トークンを再取得して再試行")
                    self.base, self.token = self.refresh()
                    return self._request(method, path, payload, _refreshed=True)
                if e.code in (500, 502, 503, 504) and attempt < 4:
                    last = "%s %s" % (e.code, detail)
                    time.sleep(5 * attempt)
                    continue
                sys.exit("HTTP %s on %s %s\n%s" % (e.code, method, path, detail))
            except (urllib.error.URLError, socket.timeout, OSError) as e:
                last = str(e)
                if attempt < 4:
                    print("    通信エラー (%s) 再試行 %d/3 (%d秒後)" % (e, attempt, 5 * attempt))
                    time.sleep(5 * attempt)
                    continue
                sys.exit("通信が4回失敗: %s %s: %s" % (method, path, last))
        sys.exit("unreachable")

    def _read_limit(self, header):
        if not header:
            return
        m = re.search(r"api-usage=(\d+)/(\d+)", header)
        if m:
            self.used, self.limit = int(m.group(1)), int(m.group(2))

    def upsert(self, sobject, ext_field, records):
        """sObject Collections upsert. Returns (ok_count, [error strings])."""
        ok, errors = 0, []
        for i in range(0, len(records), BATCH):
            chunk = records[i:i + BATCH]
            res = self._request(
                "PATCH",
                "/services/data/%s/composite/sobjects/%s/%s" % (API, sobject, ext_field),
                {"allOrNone": False, "records": chunk})
            for rec, r in zip(chunk, res or []):
                if r.get("success"):
                    ok += 1
                else:
                    msg = "; ".join(
                        "%s: %s" % (e.get("statusCode"), e.get("message"))
                        for e in (r.get("errors") or []))
                    errors.append("%s %s -> %s" % (sobject, rec.get(ext_field), msg))
        return ok, errors

    def query(self, soql):
        res = self._request(
            "GET", "/services/data/%s/query?q=%s" % (API, urllib.parse.quote(soql)))
        records = list(res.get("records") or [])
        while not res.get("done") and res.get("nextRecordsUrl"):
            res = self._request("GET", res["nextRecordsUrl"])
            records.extend(res.get("records") or [])
        return records


# ----------------------------------------------------------------- helpers

def ext_company(name):
    return re.sub(r"\s+", " ", (name or "").strip()).lower()


def ext_posting(url):
    """SHA1 of the URL. A hash because posting URLs routinely exceed the 255
    character limit on an indexed text field, and an indexed field is what
    upsert needs."""
    return hashlib.sha1((url or "").strip().encode("utf-8")).hexdigest()


def detect_source(url):
    for name, pat in SOURCE_PATTERNS:
        if re.search(pat, url or "", re.I):
            return name
    return "direct"


def num(value):
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def clip(value, n):
    s = (value or "").strip()
    return s[:n] if s else None


def drop_nulls(d):
    return dict((k, v) for k, v in d.items() if v is not None and v != "")


# ----------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", default="devorg")
    ap.add_argument("--limit", type=int, default=0,
                    help="load only the N highest-scoring postings (0 = all)")
    ap.add_argument("--dry-run", action="store_true",
                    help="build the payloads and print a summary, send nothing")
    args = ap.parse_args()

    for p in (MASTER_CSV, CURRENT_CSV):
        if not p.exists():
            sys.exit("not found: %s" % p)

    today = datetime.date.today().isoformat()
    started = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    run_id = "postings-%s-%s" % (started.strftime("%Y%m%dT%H%M%SZ"), socket.gethostname().split(".")[0])

    postings = list(csv.DictReader(open(CURRENT_CSV, encoding="utf-8-sig")))
    postings = [r for r in postings if (r.get("url") or "").strip()]
    postings.sort(key=lambda r: -(num(r.get("score")) or 0))
    if args.limit:
        postings = postings[:args.limit]

    master = dict((ext_company(r.get("company")), r)
                  for r in csv.DictReader(open(MASTER_CSV, encoding="utf-8-sig")))
    seen = {}
    if SEEN_JSON.exists():
        for k, v in json.load(open(SEEN_JSON, encoding="utf-8")).items():
            seen[k.split("|", 1)[1] if "|" in k else k] = str(v)[:10]

    # ---- companies that actually have a posting
    wanted = []
    for r in postings:
        key = ext_company(r.get("company"))
        if key and key not in [w[0] for w in wanted]:
            wanted.append((key, (r.get("company") or "").strip()))

    accounts = []
    for key, display in wanted:
        m = master.get(key, {})
        accounts.append(drop_nulls({
            "attributes": {"type": "Account"},
            "Company_External_Id__c": key,
            "Name": clip(display, 255),
            "Region__c": clip(m.get("region"), 60),
            "Valuation_USD_B__c": num(m.get("valuation_usd_b")),
            "ATS__c": clip(m.get("ats"), 40),
            "ATS_Slug__c": clip(m.get("ats_slug"), 120),
        }))

    print("求人: %d 件 / 企業: %d 社" % (len(postings), len(accounts)))

    if args.dry_run:
        print()
        print("--- Account payload sample ---")
        print(json.dumps(accounts[:2], ensure_ascii=False, indent=2))
        rows = []
        for r in postings[:2]:
            rows.append(build_posting(r, seen, today, "001DRYRUNPLACEHOLDER"))
        print("--- Job_Posting__c payload sample ---")
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        print()
        print("[dry-run] 何も送信していません")
        return

    base, token = org_credentials(args.org)
    api = Api(base, token, refresh=lambda: org_credentials(args.org, quiet=True))

    # ---- preflight: prove auth works BEFORE creating any record
    api_max, api_left_before = api.limits()
    print("API残り(開始時): %s / %s" % (api_left_before, api_max))

    # ---- run record first, pessimistic
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [{
        "attributes": {"type": "Pipeline_Run__c"},
        "Run_External_Id__c": run_id,
        "Loader__c": "postings",
        "Started_At__c": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Status__c": "Failed",
        "Records_Processed__c": len(postings),
    }])
    print("実行ログ作成: %s" % run_id)

    # ---- companies
    acct_ok, acct_err = api.upsert("Account", "Company_External_Id__c", accounts)
    print("企業 upsert: 成功 %d / 失敗 %d" % (acct_ok, len(acct_err)))
    for e in acct_err[:5]:
        print("   ", e)

    # ---- resolve Account ids (two-pass: safer than relying on relationship-by-external-id)
    keys = [a["Company_External_Id__c"] for a in accounts]
    id_by_key = {}
    for i in range(0, len(keys), 150):
        chunk = keys[i:i + 150]
        in_list = ", ".join("'" + k.replace("'", "\\'") + "'" for k in chunk)
        for rec in api.query(
                "SELECT Id, Company_External_Id__c FROM Account "
                "WHERE Company_External_Id__c IN (%s)" % in_list):
            id_by_key[rec["Company_External_Id__c"]] = rec["Id"]
    print("企業ID解決: %d / %d" % (len(id_by_key), len(keys)))

    # ---- postings
    rows, unmatched = [], 0
    for r in postings:
        aid = id_by_key.get(ext_company(r.get("company")))
        if not aid:
            unmatched += 1
        rows.append(build_posting(r, seen, today, aid))
    post_ok, post_err = api.upsert("Job_Posting__c", "Posting_External_Id__c", rows)
    print("求人 upsert: 成功 %d / 失敗 %d / 企業未紐付け %d" % (post_ok, len(post_err), unmatched))
    for e in post_err[:5]:
        print("   ", e)

    # ---- close the run record
    finished = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    failed = len(acct_err) + len(post_err)
    status = "Success" if failed == 0 else ("Partial" if post_ok else "Failed")
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [drop_nulls({
        "attributes": {"type": "Pipeline_Run__c"},
        "Run_External_Id__c": run_id,
        "Finished_At__c": finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Duration_Seconds__c": round((finished - started).total_seconds(), 1),
        "Records_Processed__c": len(postings),
        "Records_Upserted__c": post_ok,
        "Records_Failed__c": failed,
        "Api_Calls_Used__c": api.calls,
        "Api_Calls_Remaining__c": api.limits()[1],
        "Status__c": status,
        "Error_Summary__c": clip("\n".join((acct_err + post_err)[:10]), 4000),
    })])

    print()
    print("結果: %s" % status)
    print("API呼び出し: %d 回" % api.calls)
    print("API残り(終了時): %s / %s" % (api.limits()[1], api_max))


def build_posting(r, seen, today, account_id):
    url = (r.get("url") or "").strip()
    return drop_nulls({
        "attributes": {"type": "Job_Posting__c"},
        "Posting_External_Id__c": ext_posting(url),
        "Account__c": account_id,
        "Title__c": clip(r.get("title"), 255),
        "Location__c": clip(r.get("location"), 255),
        "Job_URL__c": clip(url, 255),
        "Score__c": num(r.get("score")),
        "Score_Reasons__c": clip(r.get("reasons"), 4000),
        "Salary_Text__c": clip(r.get("salary"), 255),
        "Source__c": detect_source(url),
        "First_Seen__c": seen.get(url) or today,
        "Last_Seen__c": today,
        "Status__c": "Open",
        # Decision__c and every LLM field are omitted on purpose:
        # omitted fields are not touched on update, so human and LLM values survive.
    })


if __name__ == "__main__":
    main()
