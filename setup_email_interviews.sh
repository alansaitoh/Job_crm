#!/bin/bash
# One-time setup for email follow-up and interview tracking.
#   bash ~/gtm-call-insights/setup_email_interviews.sh
#
# 1. deploy the new fields and the two Flows
# 2. assign the permission set and open the interview fields on Task and Event
# 3. put the new fields on the Opportunity and Event page layouts
# 4. test both Flows with throwaway records, then delete them
# 5. read Gmail headers once (dry run, then for real)
# 6. add the email sync to the 08:00 daily job
# Safe to run again: every step checks before it changes anything.
set -u
cd "$(dirname "$0")" || exit 1
ORG="${1:-devorg}"
PY=/usr/bin/python3
DAILY="${HOME}/job-scout/company_master/run_daily.sh"
MARK="# >>> salesforce email sync >>>"

step() { echo; echo "────── $1"; }
fail() { echo; echo "### $1"; exit 1; }

step "0/6  sf コマンドと接続先の確認"
if ! command -v sf >/dev/null 2>&1; then
  for d in /usr/local/bin /opt/homebrew/bin "${HOME}/.npm-global/bin"; do
    [ -x "${d}/sf" ] && export PATH="${d}:${PATH}" && break
  done
fi
command -v sf >/dev/null 2>&1 || fail "sf コマンドが見つかりません。"
SF_DIR="$(dirname "$(command -v sf)")"
sf org display --target-org "${ORG}" >/dev/null 2>&1 || fail "組織 ${ORG} に接続できません。sf org login web --alias ${ORG} を実行してから、もう一度実行してください。"
echo "  OK  sf=${SF_DIR}/sf  org=${ORG}"

step "1/6  項目とフローをデプロイ"
OK=0
for i in 1 2 3; do
  OUT=$(sf project deploy start --source-dir force-app --target-org "${ORG}" --wait 30 --concise 2>&1)
  if echo "${OUT}" | grep -q "Status: Succeeded"; then
    echo "  成功（${i}回目）  $(echo "${OUT}" | grep -o 'Components: [0-9]*/[0-9]*' | tail -1)"
    OK=1; break
  fi
  echo "  ${i}回目 失敗:"
  echo "${OUT}" | grep -E "Status:|Error|Problem|Line:|flow|Flow" | head -10 | cut -c1-200 | sed 's/^/    /'
  sleep 5
done
[ "${OK}" = "1" ] || fail "デプロイが3回失敗しました。上のエラーを Claude に貼ってください。"

step "2/6  権限（権限セット割り当て + 面接項目の参照・編集権限）"
sf org assign permset --name Job_Search_CRM --target-org "${ORG}" >/dev/null 2>&1
echo "  権限セット: 割り当て済み"
${PY} sf_grant_activity_fls.py --org "${ORG}" 2>&1 | sed 's/^/  /'

step "3/6  画面（ページレイアウト）に新しい項目を追加"
LDIR=force-app/main/default/layouts
mkdir -p "${LDIR}"
if sf project retrieve start --metadata "Layout:Opportunity-Opportunity Layout" --metadata "Layout:Event-Event Layout" \
     --target-org "${ORG}" --wait 10 >/dev/null 2>&1; then
  ${PY} - "${LDIR}" <<'PY'
import pathlib, re, sys
d = pathlib.Path(sys.argv[1])
want = {
  "Opportunity-Opportunity Layout.layout-meta.xml":
      [("Last_Email_Sent__c", "Edit"), ("Last_Email_Received__c", "Edit"),
       ("Awaiting_Reply__c", "Readonly"), ("Days_Waiting__c", "Readonly"), ("Needs_Follow_Up__c", "Readonly")],
  "Event-Event Layout.layout-meta.xml":
      [("Interview_Type__c", "Edit"), ("Interview_Round__c", "Edit"),
       ("Interview_Outcome__c", "Edit"), ("Prep_Link__c", "Edit")],
}
for name, fields in want.items():
    p = d / name
    if not p.exists():
        print("  見つかりません: %s" % name); continue
    s = p.read_text(encoding="utf-8")
    add = [(f, b) for f, b in fields if "<field>%s</field>" % f not in s]
    if not add:
        print("  変更なし: %s" % name); continue
    items = "".join("\n            <layoutItems>\n                <behavior>%s</behavior>\n"
                    "                <field>%s</field>\n            </layoutItems>" % (b, f) for f, b in add)
    m = re.search(r"<layoutColumns>", s)
    if not m:
        print("  列が見つかりません: %s" % name); continue
    s = s[:m.end()] + items + s[m.end():]
    p.write_text(s, encoding="utf-8")
    print("  追加 %d 項目: %s" % (len(add), name))
PY
  if sf project deploy start --source-dir "${LDIR}/Opportunity-Opportunity Layout.layout-meta.xml" \
       --source-dir "${LDIR}/Event-Event Layout.layout-meta.xml" --target-org "${ORG}" --wait 20 2>&1 | grep -q "Succeeded"; then
    echo "  レイアウトを更新しました"
  else
    echo "  [注意] レイアウトの更新に失敗しました。項目は存在するので、画面右上の歯車 > 編集ページ から手で追加できます。"
  fi
else
  echo "  [注意] レイアウトを取得できませんでした（名前が違う可能性）。手で追加すれば動作には影響ありません。"
fi

step "4/6  フローの動作テスト（テスト用レコードは最後に削除）"
if ${PY} sf_selftest_flows.py --org "${ORG}"; then
  echo "  フロー: 正常"
else
  echo "  [注意] フローのテストに失敗した項目があります。上の NG 行を Claude に貼ってください。"
fi

step "5/6  Gmail の件名・宛先・日付を読み取り（本文は読みません）"
${PY} sf_sync_email.py --org "${ORG}" --dry-run 2>&1 | sed 's/^/  /'
[ "${PIPESTATUS[0]}" = "0" ] || fail "Gmail の読み取りテストが失敗しました。上の出力を Claude に貼ってください。"
${PY} sf_sync_email.py --org "${ORG}" 2>&1 | sed 's/^/  /'

step "6/6  毎朝8時の処理にメール同期を追加"
if [ ! -f "${DAILY}" ]; then
  echo "  [注意] ${DAILY} が見つかりません（スキップ）"
elif grep -qF "${MARK}" "${DAILY}"; then
  echo "  追加済み"
else
  cp "${DAILY}" "${DAILY}.bak_before_email_sync"
  cat >> "${DAILY}" <<EOF

${MARK}
( export PATH="${SF_DIR}:\$PATH"; cd "\$HOME/gtm-call-insights" && /usr/bin/python3 -u sf_sync_email.py --org ${ORG} ) || echo "[WARN] Salesforce email sync failed"
# <<< salesforce email sync <<<
EOF
  bash -n "${DAILY}" && echo "  追加しました（バックアップ: run_daily.sh.bak_before_email_sync）" \
    || { cp "${DAILY}.bak_before_email_sync" "${DAILY}"; echo "  [注意] 構文エラーのため元に戻しました"; }
fi

echo
echo "────── 完了"
echo "  面接の登録: 応募（商談）画面 > 活動 > 新規行動 で Interview Type を選んで保存"
echo "  返信待ちの一覧: 商談のリストビューで Needs Follow Up = true"
