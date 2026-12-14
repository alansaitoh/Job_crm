#!/usr/bin/env python3
"""Tests for mcp_server/job_crm_mcp.py that need no Salesforce.

1. Protocol: start the server as a subprocess and speak MCP to it over stdio,
   as Claude Desktop does: initialize, initialized, tools/list, ping, an unknown
   tool, and a malformed line. Checks stdout carries only JSON-RPC.
2. Tools: import the module, replace the Salesforce calls with fakes, and check
   SOQL escaping, picklist validation and the write payloads.

    python3 tests/test_mcp_server.py
"""
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVER = ROOT / "mcp_server" / "job_crm_mcp.py"
sys.path.insert(0, str(ROOT / "mcp_server"))
sys.path.insert(0, str(ROOT))


def rpc(lines):
    p = subprocess.run([sys.executable, str(SERVER)], input="\n".join(lines) + "\n",
                       capture_output=True, text=True, timeout=30)
    out = [json.loads(l) for l in p.stdout.splitlines() if l.strip()]  # every stdout line must be JSON
    return out, p.stderr


def test_protocol():
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "ping"},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 5, "method": "resources/list"},
    ]
    out, err = rpc([json.dumps(m) for m in msgs] + ["{not json"])
    by_id = {m.get("id"): m for m in out}
    assert by_id[1]["result"]["protocolVersion"] == "2025-06-18"
    assert "tools" in by_id[1]["result"]["capabilities"]
    names = [t["name"] for t in by_id[2]["result"]["tools"]]
    assert names == ["search_postings", "get_posting", "list_applications", "applications_waiting_reply",
                     "upcoming_interviews", "set_decision", "log_interview", "pipeline_health",
                     "extraction_quality"], names
    for t in by_id[2]["result"]["tools"]:
        assert t["inputSchema"]["type"] == "object" and "fn" not in t
    assert by_id[3]["result"] == {}
    assert by_id[4]["result"]["isError"] is True
    assert by_id[5]["error"]["code"] == -32601
    assert any(m.get("error", {}).get("code") == -32700 for m in out)
    assert len(out) == 6, "notification must get no reply"  # 5 replies + 1 parse error
    # an older client gets its own version back
    out, _ = rpc([json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2024-11-05"}})])
    assert out[0]["result"]["protocolVersion"] == "2024-11-05"
    print("protocol ok (%d tools)" % len(names))


def test_tools():
    import job_crm_mcp as m
    sys.stdout = m.OUT  # the server module points stdout at stderr; undo that for the test's own output
    seen = {"soql": [], "writes": []}

    def fake_soql(query):
        seen["soql"].append(query)
        if "FROM Job_Posting__c WHERE Id" in query or "Posting_External_Id__c =" in query:
            return [{"Id": "a01000000000001AAA", "Title__c": "RevOps Lead", "Decision__c": "Undecided",
                     "Account__r": {"Name": "Acme"}}]
        if "FROM Opportunity WHERE Application_External_Id__c" in query:
            return [{"Id": "006000000000001AAA", "Name": "Acme - RevOps Lead", "Account": {"Name": "Acme"}}]
        return []

    def fake_sobject(method, path, payload=None):
        seen["writes"].append((method, path, payload))
        return {"id": "00U000000000001AAA", "success": True}

    m.soql, m.sobject = fake_soql, fake_sobject

    # SOQL escaping: a quote in user text must not break out of the literal
    r = m.call_tool("search_postings", {"query": "O'Brien' OR Name != '", "limit": 5})
    assert r["isError"] is False
    assert "\\'" in seen["soql"][-1] and "LIMIT 5" in seen["soql"][-1], seen["soql"][-1]

    # picklist validation happens before any write
    r = m.call_tool("set_decision", {"posting": "x", "decision": "Maybe"})
    assert r["isError"] and "decision must be one of" in r["content"][0]["text"]
    assert not seen["writes"]

    r = m.call_tool("set_decision", {"posting": "a01000000000001AAA", "decision": "Watch"})
    assert r["isError"] is False, r
    assert seen["writes"][-1] == ("PATCH", "Job_Posting__c/a01000000000001AAA", {"Decision__c": "Watch"})

    r = m.call_tool("log_interview", {"application": "acme-revops", "interview_type": "Hiring Manager",
                                      "start": "2026-12-16T14:00+0000", "round": 2})
    assert r["isError"] is False, r
    method, path, payload = seen["writes"][-1]
    assert (method, path) == ("POST", "Event")
    assert payload["StartDateTime"] == "2026-12-16T14:00:00.000+0000"
    assert payload["Interview_Outcome__c"] == "Scheduled" and payload["Interview_Round__c"] == 2

    r = m.call_tool("log_interview", {"application": "x", "interview_type": "Chat", "start": "2026-12-16T14:00"})
    assert r["isError"]

    # a Salesforce failure (the shared client calls sys.exit) becomes isError, not a crash
    def boom(q):
        raise SystemExit("HTTP 400 on GET")
    m.soql = boom
    r = m.call_tool("pipeline_health", {})
    assert r["isError"] and "Salesforce error" in r["content"][0]["text"]

    r = m.call_tool("extraction_quality", {})
    assert r["isError"] is False and "case_pass_rate" in r["content"][0]["text"]
    print("tools ok (%d SOQL, %d writes checked)" % (len(seen["soql"]), len(seen["writes"])))


if __name__ == "__main__":
    test_protocol()
    test_tools()
    print("all MCP tests passed")
