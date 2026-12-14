#!/bin/bash
# The only command needed after any change.
#
# Order matters and is enforced here rather than remembered:
#   metadata  -> fields must exist before a loader writes to them
#   permset   -> field-level security must be open or SOQL says "No such column"
#   postings  -> creates the Accounts and Job_Postings everything else references
#   profiles  -> only updates postings that already exist, so it must follow postings
#   apps      -> creates the Opportunities
#   manual jd -> links a posting to its Opportunity, so it must follow apps
#
# Idempotent throughout: every write is an upsert on an external ID.
set -u
cd "$(dirname "$0")" || exit 1
ORG="${1:-devorg}"
PY=/usr/bin/python3
PS=force-app/main/default/permissionsets/Job_Search_CRM.permissionset-meta.xml

step() { echo; echo "────── $1"; }
fail() { echo; echo "### $1"; exit 1; }

step "1/7  権限セットの説明文を255文字以内に収める"
if [ -f "$PS" ]; then
  $PY - "$PS" <<'PY'
import re, sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text(encoding="utf-8")
m = re.search(r"<description>(.*?)</description>", s, re.S)
if not m: print("  description なし"); raise SystemExit(0)
cur = m.group(1)
if len(cur) <= 255: print("  OK: %d 文字" % len(cur)); raise SystemExit(0)
new = ("Read/write access to the job-search CRM custom objects and fields. "
       "Metadata API deploys leave new fields hidden from all profiles.")
p.write_text(s[:m.start()] + "<description>" + new + "</description>" + s[m.end():], encoding="utf-8")
print("  修正: %d -> %d 文字" % (len(cur), len(new)))
PY
else
  echo "  権限セットなし（スキップ）"
fi

step "2/7  メタデータをデプロイ"
OK=0
for i in 1 2 3; do
  OUT=$(sf project deploy start --source-dir force-app --target-org "$ORG" --wait 30 --concise 2>&1)
  if echo "$OUT" | grep -q "Status: Succeeded"; then
    echo "  成功（${i}回目）  $(echo "$OUT" | grep -o 'Components: [0-9]*/[0-9]*' | tail -1)"
    OK=1; break
  fi
  echo "  ${i}回目 失敗:"
  echo "$OUT" | grep -E "Status:|fetch failed|Error|Problem|max length|Line:" | head -8 | cut -c1-170 | sed 's/^/    /'
  sleep 5
done
[ "$OK" = "1" ] || fail "デプロイが3回失敗しました。上のエラーを貼ってください。"

step "3/7  権限セットを割り当て"
A=$(sf org assign permset --name Job_Search_CRM --target-org "$ORG" 2>&1)
if echo "$A" | grep -qi "Duplicate\|already"; then echo "  既に割り当て済み"
else echo "$A" | grep -viE '^\s*$|^[┌├└]|Username' | head -3 | cut -c1-120 | sed 's/^/  /'; fi

run_loader() {
  local n="$1" f="$2" out rc
  step "$n  $f"
  if [ ! -f "$f" ]; then echo "  $f が見つかりません（スキップ）"; return 0; fi
  # Capture first, then print: piping into sed would make the pipeline's exit
  # status sed's, so a failing loader would pass silently.
  out=$($PY "$f" --org "$ORG" 2>&1); rc=$?
  echo "$out" | sed 's/^/  /'
  [ "$rc" = "0" ] || fail "$f が失敗しました（終了コード $rc）。上の出力を貼ってください。"
}

run_loader "4/7" sf_load_postings.py
run_loader "5/7" sf_load_profiles.py
run_loader "6/7" sf_load_applications.py
run_loader "7/7" sf_load_manual_jd.py

step "検証"
for OBJ in Job_Posting__c Opportunity Account Pipeline_Run__c; do
  F=$(sf sobject describe --sobject "$OBJ" --target-org "$ORG" --json 2>/dev/null | $PY -c "
import json,sys
try: d=json.load(sys.stdin)
except Exception: print(''); raise SystemExit
print(','.join([x['name'] for x in d.get('result',{}).get('fields',[]) if x['name'].endswith('__c')][:40]))")
  if [ -z "$F" ]; then echo "  NG  $OBJ : describe が取れません"; continue; fi
  R=$(sf data query --query "SELECT $F FROM $OBJ LIMIT 1" --target-org "$ORG" 2>&1)
  if echo "$R" | grep -q "No such column"; then
    echo "  NG  $OBJ : $(echo "$R" | grep -o "No such column '[^']*'" | head -1)"
  else
    echo "  OK  $OBJ  カスタム項目 $(echo "$F" | tr ',' '\n' | grep -c .) 件すべて参照可"
  fi
done

step "総合スコア上位20"
sf data query --target-org "$ORG" --json --query \
"SELECT Total_Score__c, Total_Score_Basis__c, Score__c, Fit_Score_LLM__c, Company_Score__c, Company_AI_Score__c, Account__r.Name, Title__c, Primary_City__c, Location__c FROM Job_Posting__c WHERE Total_Score__c != null ORDER BY Total_Score__c DESC LIMIT 20" 2>/dev/null | $PY -c "
import json,sys
try: d=json.load(sys.stdin)
except Exception: print('  (取得できませんでした)'); raise SystemExit
recs=d.get('result',{}).get('records') or []
if not recs: print('  (該当なし)'); raise SystemExit
print('  %-4s %-20s %-42s %-4s %-4s %-4s %s' % ('合計','企業','職種','職務','企業','AI','根拠'))
for r in recs:
    acc=(r.get('Account__r') or {}).get('Name') or '-'
    b=r.get('Total_Score_Basis__c') or ''
    basis='上書き' if 'override' in b.lower() else ('3軸' if 'Role 50' in b else '職務のみ')
    print('  %-4s %-20s %-42s %-4s %-4s %-4s %s' % (
        r.get('Total_Score__c'), str(acc)[:20], str(r.get('Title__c'))[:42],
        r.get('Fit_Score_LLM__c') or r.get('Score__c') or '-',
        r.get('Company_Score__c') or '-', r.get('Company_AI_Score__c') or '-', basis))
"

step "件数"
for Q in "SELECT COUNT() FROM Account" "SELECT COUNT() FROM Job_Posting__c" "SELECT COUNT() FROM Opportunity" "SELECT COUNT() FROM Account WHERE Company_Score__c != null"; do
  N=$(sf data query --query "$Q" --target-org "$ORG" 2>&1 | grep -o 'retrieved: [0-9]*' | grep -o '[0-9]*')
  echo "  ${N:-?}  ${Q#SELECT COUNT() FROM }"
done

echo
echo "────── 完了"
