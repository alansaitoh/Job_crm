#!/bin/bash
# Register the job-crm MCP server with Claude Desktop and Claude Code.
#
#   bash install_mcp.sh            # both
#   bash install_mcp.sh desktop    # Claude Desktop only
#   bash install_mcp.sh code       # Claude Code only
#
# Claude Desktop: merges one entry into claude_desktop_config.json and keeps a
# timestamped backup of the old file next to it. Other servers are left alone.
# Claude Code: `claude mcp add --scope user`.
# The server needs the sf CLI login (alias devorg); it stores no credentials.
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"
PY="$(command -v python3)"
SERVER="$HERE/mcp_server/job_crm_mcp.py"
WHAT="${1:-both}"
SF_DIR="$(dirname "$(command -v sf || echo /usr/local/bin/sf)")"
PATH_FOR_SERVER="$SF_DIR:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"

echo "== self-test (no Salesforce needed)"
"$PY" tests/test_mcp_server.py 2>/dev/null | tail -1

echo "== live check against Salesforce (read only)"
"$PY" - "$SERVER" <<'EOF'
import json, subprocess, sys
msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "pipeline_health", "arguments": {"limit": 3}}}]
p = subprocess.run([sys.executable, sys.argv[1]], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                   capture_output=True, text=True, timeout=120)
res = [json.loads(l) for l in p.stdout.splitlines() if l.strip()][-1]["result"]
if res["isError"]:
    print("  FAILED: " + res["content"][0]["text"][:300]); sys.exit(1)
runs = res["structuredContent"]["runs"]
print("  ok - latest runs: " + ", ".join("%s %s" % (r["Loader__c"], r["Status__c"]) for r in runs))
EOF

if [[ "$WHAT" == "both" || "$WHAT" == "desktop" ]]; then
  CFG="$HOME/Library/Application Support/Claude/claude_desktop_config.json"
  echo "== Claude Desktop: $CFG"
  mkdir -p "$(dirname "$CFG")"
  if [[ -f "$CFG" ]]; then
    cp "$CFG" "$CFG.bak-$(date +%Y%m%d-%H%M%S)"
    echo "  backup written"
  fi
  "$PY" - "$CFG" "$PY" "$SERVER" "$PATH_FOR_SERVER" <<'EOF'
import json, os, sys
cfg_path, py, server, path = sys.argv[1:5]
cfg = {}
if os.path.exists(cfg_path) and os.path.getsize(cfg_path) > 0:
    cfg = json.load(open(cfg_path))
cfg.setdefault("mcpServers", {})["job-crm"] = {"command": py, "args": [server], "env": {"PATH": path}}
tmp = cfg_path + ".tmp"
json.dump(cfg, open(tmp, "w"), indent=2)
os.replace(tmp, cfg_path)
print("  job-crm added (%d MCP servers in config)" % len(cfg["mcpServers"]))
EOF
  echo "  Quit and reopen Claude Desktop to load it."
fi

if [[ "$WHAT" == "both" || "$WHAT" == "code" ]]; then
  if command -v claude >/dev/null; then
    echo "== Claude Code"
    claude mcp remove job-crm --scope user >/dev/null 2>&1 || true
    claude mcp add job-crm --scope user -e PATH="$PATH_FOR_SERVER" -- "$PY" "$SERVER"
  else
    echo "== Claude Code not found, skipped"
  fi
fi
echo "done. Try: \"Which applications are waiting on a reply?\""
