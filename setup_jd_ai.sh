#!/bin/bash
# One-time setup for the LLM extraction, evals and MCP server. Safe to rerun.
#
#   bash setup_jd_ai.sh
#
# 1. checks python3 and that Claude Code is logged in (no API key is used)
# 2. runs the offline tests (guard + MCP protocol), no network
# 3. runs a 3-case eval smoke test on the real model
# 4. extracts the top 20 job-scout postings and shows a Salesforce dry-run
# 5. asks before writing to Salesforce
# 6. asks before registering the MCP server with Claude Desktop / Claude Code
set -uo pipefail
cd "$(dirname "$0")"
PY="$(command -v python3)"
step() { echo; echo "== $*"; }

step "1/6 prerequisites"
"$PY" -c 'import sys; assert sys.version_info >= (3, 8), sys.version; print("  python", sys.version.split()[0])' || exit 1
if ! command -v claude >/dev/null; then echo "  claude command not found. Install Claude Code first."; exit 1; fi
# `claude auth status` can say logged in while the session has expired, so make one real call.
if echo ping | claude -p "Reply with the word ok." --tools "" --no-session-persistence --model haiku 2>&1 | grep -qi "ok"; then
  echo "  Claude Code logged in and answering"
else
  echo "  Claude Code did not answer. Run: claude   (then /login), and rerun this script."; exit 1; fi
command -v sf >/dev/null && echo "  sf CLI found" || { echo "  sf CLI not found"; exit 1; }

step "2/6 offline tests"
"$PY" tests/test_jd_checks.py | tail -1 || exit 1
"$PY" tests/test_mcp_server.py 2>/dev/null | tail -1 || exit 1

step "3/6 eval smoke test (3 cases, real model)"
"$PY" evals/jd-extract/run_evals.py --cases multiverse,vercel,chainguard --workers 3 | tail -3

step "4/6 extract the hand-entered postings (Multiverse) and the top 20 job-scout postings"
"$PY" jd_extract.py --manual --top 20 --workers 4
"$PY" sf_load_extractions.py --dry-run | head -25

step "5/6 write to Salesforce"
read -r -p "  Write the hand-entered postings and the guarded results to Job_Posting__c now? [y/N] " a
if [[ "$a" =~ ^[Yy]$ ]]; then "$PY" sf_load_applications.py && "$PY" sf_load_manual_jd.py && "$PY" sf_load_extractions.py; else echo "  skipped. Later: python3 sf_load_applications.py && python3 sf_load_manual_jd.py && python3 sf_load_extractions.py"; fi

step "6/6 MCP server"
read -r -p "  Register the job-crm MCP server with Claude Desktop and Claude Code? [y/N] " a
if [[ "$a" =~ ^[Yy]$ ]]; then bash install_mcp.sh; else echo "  skipped. Later: bash install_mcp.sh"; fi

echo
echo "Done. Full eval: python3 evals/jd-extract/run_evals.py --trials 3 --judge"
