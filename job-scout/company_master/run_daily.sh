#!/bin/bash
# 毎朝の処理: 求人取得 → Claude Code で評価 → n8n に送信
export PATH="$HOME/.local/bin:$HOME/.claude/local:/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$(dirname "$0")"

MAX_MIN=60

echo "=== $(date) ==="

# 前回のインスタンスが生き残っていたら先に掃除する
STALE=$(pgrep -f 'fetch_jobs\.py' | grep -v "^$$\$" || true)
if [ -n "$STALE" ]; then
  echo "[WARN] stale fetch_jobs.py still running (pid: $STALE) - killing"
  pkill -9 -f 'fetch_jobs\.py'
  sleep 2
fi

# -u で逐次フラッシュ。ハングしてもログが残る
/usr/bin/python3 -u fetch_jobs.py &
PY_PID=$!

# 見張り: MAX_MIN 分で強制終了
( sleep $((MAX_MIN * 60)); if kill -0 "$PY_PID" 2>/dev/null; then
    echo "[ABORT] exceeded ${MAX_MIN} min - killing pid $PY_PID"
    kill -9 "$PY_PID" 2>/dev/null
  fi ) &
WATCHDOG=$!

wait "$PY_PID"
RC=$?
kill "$WATCHDOG" 2>/dev/null

echo "=== done rc=$RC $(date) ==="

# /usr/bin/python3 evaluate_and_push.py  # paused (n8n not in use)

# --- Salesforce load (added by setup_salesforce_daily.sh) ---
# 求人取得が成功した日だけ、Salesforce に企業と求人を登録する（外部IDでupsertするので重複しない）
if [ "$RC" = "0" ]; then
  echo "=== Salesforce load $(date) ==="
  ( export PATH="/usr/local/bin:$PATH"; cd "/Users/alansaito/gtm-call-insights" && /usr/bin/python3 -u sf_load_postings.py --org devorg ) \
    || echo "[WARN] Salesforce load failed"
fi

# >>> salesforce email sync >>>
( export PATH="/usr/local/bin:$PATH"; cd "$HOME/gtm-call-insights" && /usr/bin/python3 -u sf_sync_email.py --org devorg ) || echo "[WARN] Salesforce email sync failed"
# <<< salesforce email sync <<<
