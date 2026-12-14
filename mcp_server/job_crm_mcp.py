#!/usr/bin/env python3
"""MCP server for the job-search CRM in Salesforce.

Lets Claude (Desktop or Code) read and update the CRM in plain language:
"which applications are waiting on a reply?", "show me Apply-rated RevOps roles
in London", "log a hiring manager interview with Multiverse on Tuesday at 2pm".

Design
* Model Context Protocol over stdio: newline-delimited JSON-RPC 2.0. Written on
  the standard library, no SDK, because the macOS system Python is 3.9 and the
  official SDK needs 3.10+. The protocol surface is small: initialize,
  tools/list, tools/call, ping.
* Auth reuses the sf CLI login (org_credentials in sf_load_postings.py). No
  password or token is stored by this server; a 401 refreshes from the CLI.
* Read tools are marked readOnlyHint. The two write tools are narrow on purpose:
  set_decision only touches Decision__c (the Apply Flow then creates the
  application), and log_interview only inserts an Event. Nothing deletes.
* User text never goes into SOQL unescaped, and picklist values are checked
  against the org's values before any write.
* stdout belongs to the protocol. Everything else (including prints inside the
  shared Salesforce client) is redirected to stderr, which Claude shows as logs.
* Every tool call is logged to stderr with its duration, and failures come back
  as isError results rather than crashing the server.
"""
from __future__ import annotations

import contextlib
import datetime
import json
import pathlib
import re
import sys
import time
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]
SERVER_INFO = {"name": "job-crm", "version": "1.0.0"}
ORG = "devorg"
OUT = sys.stdout          # the protocol channel
sys.stdout = sys.stderr   # anything else that prints goes to the log

DECISIONS = ["Undecided", "Apply", "Applied", "Watch", "Skip"]
INTERVIEW_TYPES = ["Recruiter Screen", "Hiring Manager", "Case Study", "Technical",
                   "Panel", "Final", "Other"]
CORE_FUNCTIONS = ["GTM Planning", "Revenue Operations", "Sales Strategy", "Field Operations",
                  "GTM Finance", "FP&A", "GTM Analytics", "Deal Desk", "Pricing",
                  "GTM Engineering", "Business Operations", "Other"]
OPEN_STAGES_EXCLUDED = ["Rejected", "No Response", "Withdrawn", "Closed Won"]


def log(msg):
    sys.stderr.write("[job-crm] %s\n" % msg)
    sys.stderr.flush()


def q(value):
    """Escape a value for a SOQL string literal."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


# --------------------------------------------------------------- Salesforce

_api = None


def api():
    global _api
    if _api is None:
        from sf_load_postings import Api, org_credentials
        base, token = org_credentials(ORG, quiet=True)
        _api = Api(base, token, refresh=lambda: org_credentials(ORG, quiet=True))
    return _api


def soql(query):
    rows = api().query(query)
    for r in rows:
        _strip(r)
    return rows


def _strip(rec):
    rec.pop("attributes", None)
    for v in rec.values():
        if isinstance(v, dict):
            _strip(v)
    return rec


def sobject(method, path, payload=None):
    from sf_load_postings import API
    return api()._request(method, "/services/data/%s/sobjects/%s" % (API, path), payload)


# --------------------------------------------------------------- tools

def t_search_postings(a):
    where = ["Status__c = 'Open'"]
    if a.get("query"):
        term = "%" + a["query"].replace("%", "").replace("_", "") + "%"
        where.append("(Title__c LIKE %s OR Account__r.Name LIKE %s)" % (q(term), q(term)))
    if a.get("decision"):
        _check(a["decision"], DECISIONS, "decision")
        where.append("Decision__c = %s" % q(a["decision"]))
    if a.get("core_function"):
        _check(a["core_function"], CORE_FUNCTIONS, "core_function")
        where.append("Core_Function__c = %s" % q(a["core_function"]))
    if a.get("city"):
        where.append("(Primary_City__c LIKE %s OR Location__c LIKE %s)" % (
            q("%" + a["city"] + "%"), q("%" + a["city"] + "%")))
    if a.get("min_fit") is not None:
        where.append("Fit_Score_LLM__c >= %d" % int(a["min_fit"]))
    limit = max(1, min(int(a.get("limit") or 20), 100))
    rows = soql("SELECT Id, Posting_External_Id__c, Title__c, Account__r.Name, Location__c, "
                "Decision__c, Score__c, Fit_Score_LLM__c, Core_Function__c, Seniority__c, "
                "Work_Model__c, Salary_Min__c, Salary_Max__c, Salary_Currency__c, Job_URL__c "
                "FROM Job_Posting__c WHERE %s "
                "ORDER BY Fit_Score_LLM__c DESC NULLS LAST, Score__c DESC NULLS LAST LIMIT %d"
                % (" AND ".join(where), limit))
    return {"count": len(rows), "postings": rows}


def t_get_posting(a):
    key = a["posting"]
    field = "Id" if re.fullmatch(r"[a-zA-Z0-9]{15,18}", key) else "Posting_External_Id__c"
    cols = ("Id, Posting_External_Id__c, Title__c, Account__r.Name, Location__c, Job_URL__c, "
            "Decision__c, Score__c, Score_Reasons__c, Fit_Score_LLM__c, Fit_Notes__c, "
            "Core_Function__c, Seniority__c, People_Mgmt_Required__c, Work_Model__c, Office_Days__c, "
            "Salary_Min__c, Salary_Max__c, Salary_Currency__c, Salary_Text__c, Role_Scope__c, "
            "Extraction_Model__c, Extracted_At__c, First_Seen__c, Last_Seen__c")
    if a.get("include_jd"):
        cols += ", JD_Text__c"
    rows = soql("SELECT %s FROM Job_Posting__c WHERE %s = %s LIMIT 1" % (cols, field, q(key)))
    if not rows:
        raise ValueError("no posting with %s = %s" % (field, key))
    apps = soql("SELECT Id, Name, StageName, Applied_Date__c FROM Opportunity "
                "WHERE Job_Posting__c = %s" % q(rows[0]["Id"]))
    rows[0]["applications"] = apps
    return rows[0]


def t_list_applications(a):
    where = []
    if a.get("open_only", True):
        where.append("StageName NOT IN (%s)" % ", ".join(q(s) for s in OPEN_STAGES_EXCLUDED))
    if a.get("stage"):
        where.append("StageName = %s" % q(a["stage"]))
    rows = soql("SELECT Id, Name, Application_External_Id__c, Account.Name, StageName, "
                "Applied_Date__c, NextStep, Last_Email_Sent__c, Last_Email_Received__c, "
                "Awaiting_Reply__c, Days_Waiting__c, Needs_Follow_Up__c, Job_Posting__r.Title__c "
                "FROM Opportunity %s ORDER BY LastModifiedDate DESC LIMIT 100"
                % ("WHERE " + " AND ".join(where) if where else ""))
    return {"count": len(rows), "applications": rows}


def t_applications_waiting_reply(a):
    rows = soql("SELECT Id, Name, Account.Name, StageName, Last_Email_Sent__c, Days_Waiting__c "
                "FROM Opportunity WHERE Needs_Follow_Up__c = true "
                "ORDER BY Days_Waiting__c DESC NULLS LAST LIMIT 50")
    return {"count": len(rows), "needs_follow_up": rows,
            "rule": "I emailed them, they have not replied, and it has been 7 days or more."}


def t_upcoming_interviews(a):
    days = max(1, min(int(a.get("days") or 14), 90))
    rows = soql("SELECT Id, Subject, StartDateTime, Interview_Type__c, Interview_Round__c, "
                "Interview_Outcome__c, Prep_Link__c, What.Name FROM Event "
                "WHERE Interview_Type__c != null AND StartDateTime >= TODAY "
                "AND StartDateTime <= NEXT_N_DAYS:%d ORDER BY StartDateTime" % days)
    return {"count": len(rows), "interviews": rows}


def t_set_decision(a):
    _check(a["decision"], DECISIONS, "decision")
    post = t_get_posting({"posting": a["posting"]})
    before = post.get("Decision__c")
    sobject("PATCH", "Job_Posting__c/%s" % post["Id"], {"Decision__c": a["decision"]})
    res = {"posting": post["Title__c"], "company": (post.get("Account__r") or {}).get("Name"),
           "decision_before": before, "decision_after": a["decision"]}
    if a["decision"] == "Apply":
        apps = soql("SELECT Id, Name, StageName FROM Opportunity WHERE Job_Posting__c = %s"
                    % q(post["Id"]))
        res["application"] = apps[0] if apps else None
        res["note"] = ("The Apply_Creates_Application Flow created the application."
                       if apps else "No application found yet. Check the Flow is active.")
    return res


def t_log_interview(a):
    _check(a["interview_type"], INTERVIEW_TYPES, "interview_type")
    start = _parse_dt(a["start"])
    mins = max(15, min(int(a.get("duration_minutes") or 45), 480))
    opp = soql("SELECT Id, Name, Account.Name FROM Opportunity WHERE Application_External_Id__c = %s "
               "OR Name = %s LIMIT 2" % (q(a["application"]), q(a["application"])))
    if len(opp) != 1:
        raise ValueError("application %r matched %d records. Use list_applications and pass "
                         "Application_External_Id__c." % (a["application"], len(opp)))
    payload = {
        "Subject": "%s interview - %s" % (a["interview_type"], (opp[0].get("Account") or {}).get("Name") or opp[0]["Name"]),
        "WhatId": opp[0]["Id"],
        "StartDateTime": start, "DurationInMinutes": mins,
        "Interview_Type__c": a["interview_type"],
        "Interview_Outcome__c": "Scheduled",
    }
    if a.get("round"):
        payload["Interview_Round__c"] = int(a["round"])
    if a.get("prep_link"):
        payload["Prep_Link__c"] = a["prep_link"][:255]
    res = sobject("POST", "Event", payload)
    return {"created_event_id": (res or {}).get("id"), "application": opp[0]["Name"],
            "start": start, "duration_minutes": mins}


def t_pipeline_health(a):
    n = max(1, min(int(a.get("limit") or 10), 50))
    rows = soql("SELECT Run_External_Id__c, Loader__c, Status__c, Started_At__c, Duration_Seconds__c, "
                "Records_Processed__c, Records_Upserted__c, Records_Failed__c, Api_Calls_Remaining__c, "
                "Model_Version__c FROM Pipeline_Run__c ORDER BY Started_At__c DESC LIMIT %d" % n)
    failed = [r for r in rows if r.get("Status__c") != "Success"]
    return {"runs": rows, "not_success": len(failed)}


def t_extraction_quality(a):
    """Read the eval baseline from disk. No Salesforce call."""
    p = ROOT / "evals" / "jd-extract" / "baseline.json"
    if not p.exists():
        raise ValueError("no baseline yet. Run evals/jd-extract/run_evals.py --save-baseline")
    b = json.loads(p.read_text(encoding="utf-8"))
    return {"baseline_run": b["meta"], "metrics": b["summary"],
            "how_to_read": "case_pass_rate = share of trials where every must-pass grader passed. "
                           "pass_all_k = share of cases that passed in every trial."}


def _check(value, allowed, name):
    if value not in allowed:
        raise ValueError("%s must be one of %s" % (name, allowed))


def _parse_dt(s):
    s = s.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
                "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.datetime.strptime(s.replace("Z", "+0000"), fmt)
            break
        except ValueError:
            continue
    else:
        raise ValueError("start must look like 2026-12-16T14:00 (local time) or include an offset")
    if dt.tzinfo is None:
        dt = dt.astimezone()  # the Mac's local time zone
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")


RO = {"readOnlyHint": True, "openWorldHint": False}
TOOLS = [
    {"name": "search_postings", "fn": t_search_postings, "annotations": RO,
     "description": "Search open job postings in the CRM. Filters combine with AND. "
                    "Results are sorted by the LLM fit score, then the rule score.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Matches the title or company name"},
         "decision": {"type": "string", "enum": DECISIONS},
         "core_function": {"type": "string", "enum": CORE_FUNCTIONS},
         "city": {"type": "string"},
         "min_fit": {"type": "integer", "minimum": 0, "maximum": 100},
         "limit": {"type": "integer", "minimum": 1, "maximum": 100}}}},
    {"name": "get_posting", "fn": t_get_posting, "annotations": RO,
     "description": "One posting with its extracted fields, fit notes and any application. "
                    "Pass a Salesforce Id or the Posting_External_Id__c.",
     "inputSchema": {"type": "object", "required": ["posting"], "properties": {
         "posting": {"type": "string"},
         "include_jd": {"type": "boolean", "description": "Also return the full JD text"}}}},
    {"name": "list_applications", "fn": t_list_applications, "annotations": RO,
     "description": "Applications (Opportunities) with stage and email follow-up status.",
     "inputSchema": {"type": "object", "properties": {
         "open_only": {"type": "boolean", "default": True},
         "stage": {"type": "string"}}}},
    {"name": "applications_waiting_reply", "fn": t_applications_waiting_reply, "annotations": RO,
     "description": "Applications where I sent the last email 7 or more days ago and have no reply.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "upcoming_interviews", "fn": t_upcoming_interviews, "annotations": RO,
     "description": "Interview events in the next N days (default 14).",
     "inputSchema": {"type": "object", "properties": {
         "days": {"type": "integer", "minimum": 1, "maximum": 90}}}},
    {"name": "set_decision", "fn": t_set_decision,
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
                     "openWorldHint": False},
     "description": "Set Decision__c on one posting. Setting Apply triggers a Salesforce Flow "
                    "that creates the application at the Preparing stage. Confirm with the user "
                    "before calling.",
     "inputSchema": {"type": "object", "required": ["posting", "decision"], "properties": {
         "posting": {"type": "string", "description": "Salesforce Id or Posting_External_Id__c"},
         "decision": {"type": "string", "enum": DECISIONS}}}},
    {"name": "log_interview", "fn": t_log_interview,
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False,
                     "openWorldHint": False},
     "description": "Create an interview Event on an application, outcome Scheduled. "
                    "Confirm with the user before calling.",
     "inputSchema": {"type": "object", "required": ["application", "interview_type", "start"],
                     "properties": {
         "application": {"type": "string",
                         "description": "Application_External_Id__c (from list_applications) or exact name"},
         "interview_type": {"type": "string", "enum": INTERVIEW_TYPES},
         "start": {"type": "string", "description": "Local time, e.g. 2026-12-16T14:00"},
         "duration_minutes": {"type": "integer", "minimum": 15, "maximum": 480},
         "round": {"type": "integer", "minimum": 1, "maximum": 10},
         "prep_link": {"type": "string"}}}},
    {"name": "pipeline_health", "fn": t_pipeline_health, "annotations": RO,
     "description": "Latest pipeline runs (loaders, email sync, LLM extraction, evals) with status, "
                    "record counts and API calls left.",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "minimum": 1, "maximum": 50}}}},
    {"name": "extraction_quality", "fn": t_extraction_quality, "annotations": RO,
     "description": "The current eval baseline for the LLM JD extraction: pass rates by grader, "
                    "model, prompt version, cost and latency.",
     "inputSchema": {"type": "object", "properties": {}}},
]
BY_NAME = {t["name"]: t for t in TOOLS}


# --------------------------------------------------------------- protocol

def send(msg):
    OUT.write(json.dumps(msg, ensure_ascii=False, default=str) + "\n")
    OUT.flush()


def result(mid, res):
    send({"jsonrpc": "2.0", "id": mid, "result": res})


def error(mid, code, message):
    send({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}})


def call_tool(name, args):
    tool = BY_NAME.get(name)
    if not tool:
        return {"content": [{"type": "text", "text": "Unknown tool: %s" % name}], "isError": True}
    t0 = time.time()
    try:
        with contextlib.redirect_stdout(sys.stderr):
            data = tool["fn"](args or {})
        log("%s ok in %.2fs" % (name, time.time() - t0))
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str, indent=1)}],
                "structuredContent": data if isinstance(data, dict) else {"result": data},
                "isError": False}
    except SystemExit as e:  # the shared Salesforce client exits on HTTP errors
        log("%s failed: %s" % (name, e))
        return {"content": [{"type": "text", "text": "Salesforce error: %s" % e}], "isError": True}
    except ValueError as e:  # bad input: tell the model what to fix
        log("%s rejected: %s" % (name, e))
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
    except Exception as e:  # noqa: BLE001 - every failure goes back to the model, not a crash
        log("%s failed: %s\n%s" % (name, e, traceback.format_exc()))
        return {"content": [{"type": "text", "text": "%s: %s" % (type(e).__name__, e)}], "isError": True}


def handle(msg):
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        result(mid, {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                     "capabilities": {"tools": {"listChanged": False}},
                     "serverInfo": SERVER_INFO,
                     "instructions": "Job-search CRM in Salesforce. Read tools are safe. "
                                     "Ask the user before set_decision or log_interview."})
    elif method in ("notifications/initialized", "notifications/cancelled"):
        return  # notifications get no response
    elif method == "ping":
        result(mid, {})
    elif method == "tools/list":
        result(mid, {"tools": [{k: v for k, v in t.items() if k != "fn"} for t in TOOLS]})
    elif method == "tools/call":
        result(mid, call_tool(params.get("name"), params.get("arguments")))
    elif mid is not None:
        error(mid, -32601, "Method not found: %s" % method)


def main():
    log("started (protocol %s, %d tools)" % (PROTOCOL_VERSIONS[0], len(TOOLS)))
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            error(None, -32700, "Parse error")
            continue
        try:
            handle(msg)
        except Exception as e:  # noqa: BLE001
            log("internal error: %s" % traceback.format_exc())
            if msg.get("id") is not None:
                error(msg.get("id"), -32603, "Internal error: %s" % e)


if __name__ == "__main__":
    main()
