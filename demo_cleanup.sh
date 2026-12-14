#!/bin/bash
# Leave only the GTM Engineer applications in Salesforce (for showing in interviews).
#   bash ~/gtm-call-insights/demo_cleanup.sh
set -u
cd "$(dirname "$0")" || exit 1
ORG="${1:-devorg}"
PY=/usr/bin/python3
command -v sf >/dev/null 2>&1 || export PATH="/usr/local/bin:/opt/homebrew/bin:${PATH}"

echo "────── 1/4  残す応募を登録・更新（applications.csv の4件）"
${PY} sf_load_applications.py --org "${ORG}" || { echo "### 失敗しました。上の出力を Claude に貼ってください。"; exit 1; }

echo; echo "────── 2/4  消すものの確認"
${PY} sf_demo_cleanup.py --org "${ORG}" || exit 1
echo
read -r -p "上の内容を削除してよければ y を入力してください: " ANS
[ "${ANS}" = "y" ] || { echo "中止しました（何も消していません）"; exit 0; }

echo; echo "────── 3/4  バックアップしてから削除"
${PY} sf_demo_cleanup.py --org "${ORG}" --yes || exit 1

echo; echo "────── 4/4  残した応募だけでメール記録を作り直し"
${PY} sf_sync_email.py --org "${ORG}" --reset --no-digest

echo; echo "────── 完了"
