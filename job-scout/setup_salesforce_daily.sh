#!/bin/bash
# job-scout の毎朝の処理の最後に、Salesforce への求人登録（sf_load_postings.py）を追加する。
# 1回実行すれば完了。何度実行しても同じ結果になる（追加済みなら何もしない）。
#
#   bash ~/job-scout/setup_salesforce_daily.sh
#
# やること
#   1. Salesforce CLI（sf）の場所を探す
#   2. Salesforce（devorg）に今もログインできているか確認
#   3. 登録処理を送信なし（--dry-run）で試す
#   4. run_daily.sh の最後に登録処理を追加（元のファイルはバックアップ）
#   5. 毎朝の定期実行が run_daily.sh を動かすように切り替え（実行時刻はそのまま）
#   6. 今すぐ1回、本番で登録して Salesforce を最新にする
set -u
ORG="devorg"
SCOUT="${HOME}/job-scout/company_master"
CRM="${HOME}/gtm-call-insights"
RUN="${SCOUT}/run_daily.sh"
PY=/usr/bin/python3
MARK="# --- Salesforce load (added by setup_salesforce_daily.sh) ---"

step() { echo; echo "────── $1"; }
fail() { echo; echo "### 止まりました: $1"; echo "### この画面の出力をそのまま貼ってください。"; exit 1; }

step "1/6  Salesforce CLI（sf）を探す"
export PATH="${HOME}/.local/bin:${HOME}/.npm-global/bin:/opt/homebrew/bin:/usr/local/bin:${PATH}"
SF=$(command -v sf || true)
[ -n "${SF}" ] || fail "sf コマンドが見つかりません（ターミナルで which sf を実行して結果を貼ってください）"
SF_DIR=$(dirname "${SF}")
echo "  OK: ${SF}"

step "2/6  Salesforce（${ORG}）にログインできているか確認"
OUT=$(sf org display --target-org "${ORG}" --json 2>&1)
echo "${OUT}" | grep -q '"instanceUrl"' || { echo "${OUT}" | head -15; fail "${ORG} にログインできていません。sf org login web --alias ${ORG} を実行してからもう一度どうぞ"; }
echo "  OK: $(echo "${OUT}" | grep -o '"username": *"[^"]*"' | head -1)"

step "3/6  登録処理を送信なしで試す"
[ -f "${CRM}/sf_load_postings.py" ] || fail "${CRM}/sf_load_postings.py がありません"
OUT=$(cd "${CRM}" && ${PY} sf_load_postings.py --org "${ORG}" --dry-run 2>&1); RC=$?
echo "${OUT}" | grep -E "求人|dry-run|not found|Error|error" | head -5 | sed 's/^/  /'
[ "${RC}" = "0" ] || { echo "${OUT}" | tail -15; fail "送信なしの試験で失敗しました"; }

step "4/6  run_daily.sh に登録処理を追加"
[ -f "${RUN}" ] || fail "${RUN} がありません"
if grep -qF "${MARK}" "${RUN}"; then
  echo "  追加済み（変更なし）"
else
  cp "${RUN}" "${RUN}.bak_before_salesforce"
  cat >> "${RUN}" <<EOF

${MARK}
# 求人取得が成功した日だけ、Salesforce に企業と求人を登録する（外部IDでupsertするので重複しない）
if [ "\$RC" = "0" ]; then
  echo "=== Salesforce load \$(date) ==="
  ( export PATH="${SF_DIR}:\$PATH"; cd "${CRM}" && ${PY} -u sf_load_postings.py --org ${ORG} ) \\
    || echo "[WARN] Salesforce load failed"
fi
EOF
  echo "  追加しました（元のファイル: run_daily.sh.bak_before_salesforce）"
fi

step "5/6  毎朝の定期実行を run_daily.sh に切り替える"
LA="${HOME}/Library/LaunchAgents"
FOUND=0
for P in "${LA}"/*.plist; do
  [ -f "${P}" ] || continue
  grep -q "job-scout" "${P}" || continue
  FOUND=1
  LABEL=$(${PY} -c "import plistlib,sys;print(plistlib.load(open(sys.argv[1],'rb')).get('Label',''))" "${P}")
  echo "  見つかった定期実行: $(basename "${P}")"
  CHANGED=$(${PY} - "${P}" "${RUN}" "${SCOUT}" <<'PY'
import plistlib, sys, shutil
path, run, scout = sys.argv[1], sys.argv[2], sys.argv[3]
d = plistlib.load(open(path, "rb"))
args = d.get("ProgramArguments") or []
joined = " ".join(args)
if "run_daily.sh" in joined:
    print("already"); raise SystemExit
if "fetch_jobs.py" not in joined:
    print("other"); raise SystemExit
shutil.copy(path, path + ".bak_before_salesforce")
d["ProgramArguments"] = ["/bin/bash", run]
d["WorkingDirectory"] = scout
plistlib.dump(d, open(path, "wb"))
print("changed")
PY
)
  case "${CHANGED}" in
    already) echo "    既に run_daily.sh を実行する設定（変更なし）";;
    changed) launchctl unload "${P}" 2>/dev/null; launchctl load -w "${P}" \
               && echo "    fetch_jobs.py → run_daily.sh に切り替えて再登録しました（時刻はそのまま）";;
    *)       echo "    求人取得とは別の処理なので触りません";;
  esac
done
[ "${FOUND}" = "1" ] || echo "  job-scout の定期実行が見つかりませんでした（毎朝の自動実行は未設定の可能性）"

step "6/6  今すぐ1回、本番で登録する"
( export PATH="${SF_DIR}:${PATH}"; cd "${CRM}" && ${PY} -u sf_load_postings.py --org "${ORG}" ) 2>&1 | sed 's/^/  /'
RC=${PIPESTATUS[0]}
[ "${RC}" = "0" ] || fail "本番の登録で失敗しました"

echo
echo "────── 完了"
echo "明日の朝から、求人取得のあとに Salesforce への登録も自動で動きます。"
echo "結果は Salesforce の Pipeline Run（Loader = postings）で毎日1件ずつ確認できます。"
