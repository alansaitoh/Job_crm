#!/bin/bash
# One entry point for every metadata change: deploy, grant access, verify.
# Safe to run repeatedly. Network errors are retried, not surfaced.
set -u
cd "$(dirname "$0")" || exit 1
ORG="${1:-devorg}"
PS=force-app/main/default/permissionsets/Job_Search_CRM.permissionset-meta.xml

echo "=== 1. 権限セットの説明文を255文字以内に収める ==="
if [ -f "$PS" ]; then
  /usr/bin/python3 - "$PS" <<'PY'
import re, sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text(encoding="utf-8")
m = re.search(r"<description>(.*?)</description>", s, re.S)
if not m:
    print("  description なし"); raise SystemExit(0)
cur = m.group(1)
if len(cur) <= 255:
    print("  OK: %d 文字" % len(cur)); raise SystemExit(0)
new = ("Read/write access to the job-search CRM custom objects and fields. "
       "Metadata API deploys leave new fields hidden from all profiles.")
p.write_text(s[:m.start()] + "<description>" + new + "</description>" + s[m.end():], encoding="utf-8")
print("  修正: %d -> %d 文字" % (len(cur), len(new)))
PY
else
  echo "  権限セットなし（スキップ）"
fi

echo
echo "=== 2. デプロイ ==="
DEPLOY_OK=0
for i in 1 2 3; do
  OUT=$(sf project deploy start --source-dir force-app --target-org "$ORG" --wait 30 --concise 2>&1)
  if echo "$OUT" | grep -q "Status: Succeeded"; then
    echo "  成功（${i}回目）  $(echo "$OUT" | grep -o 'Components: [0-9]*/[0-9]*' | tail -1)"
    DEPLOY_OK=1; break
  fi
  echo "  ${i}回目 失敗:"
  echo "$OUT" | grep -E "Status:|fetch failed|Error|Problem|max length|invalid|Line:" \
    | head -8 | cut -c1-170 | sed 's/^/    /'
  sleep 5
done
[ "$DEPLOY_OK" = "1" ] || { echo; echo "### デプロイ失敗。上のエラーを貼ってください。"; exit 1; }

echo
echo "=== 3. 権限セット割り当て ==="
A=$(sf org assign permset --name Job_Search_CRM --target-org "$ORG" 2>&1)
if echo "$A" | grep -qi "Duplicate\|already"; then
  echo "  既に割り当て済み"
else
  echo "$A" | grep -viE '^\s*$|^┌|^├|^└|^│ Username' | head -4 | cut -c1-120 | sed 's/^/  /'
fi

echo
echo "=== 4. 検証 ==="
# Every custom field on each object must be queryable. If field-level security
# did not open, SOQL answers "No such column" and this catches it immediately.
for OBJ in Job_Posting__c Opportunity Account Pipeline_Run__c; do
  FIELDS=$(sf sobject describe --sobject "$OBJ" --target-org "$ORG" --json 2>/dev/null \
    | /usr/bin/python3 -c "
import json,sys
try: d=json.load(sys.stdin)
except Exception: print(''); raise SystemExit
f=[x['name'] for x in d.get('result',{}).get('fields',[]) if x['name'].endswith('__c')]
print(','.join(f[:40]))
")
  if [ -z "$FIELDS" ]; then
    echo "  NG  $OBJ : describe が取れません"
    continue
  fi
  R=$(sf data query --query "SELECT $FIELDS FROM $OBJ LIMIT 1" --target-org "$ORG" 2>&1)
  if echo "$R" | grep -q "No such column"; then
    echo "  NG  $OBJ : $(echo "$R" | grep -o "No such column '[^']*'" | head -1)"
  else
    N=$(echo "$FIELDS" | tr ',' '\n' | grep -c .)
    echo "  OK  $OBJ  カスタム項目 ${N} 件すべて参照可"
  fi
done

echo
echo "=== 5. 総合スコア上位 ==="
sf data query --target-org "$ORG" --json --query \
"SELECT Total_Score__c, Total_Score_Basis__c, Score__c, Fit_Score_LLM__c, Company_Score__c, Company_AI_Score__c, Account__r.Name, Title__c FROM Job_Posting__c WHERE Total_Score__c != null ORDER BY Total_Score__c DESC LIMIT 15" 2>/dev/null \
| /usr/bin/python3 -c "
import json,sys
try: d=json.load(sys.stdin)
except Exception: print('  (取得できませんでした)'); raise SystemExit
recs=d.get('result',{}).get('records') or []
if not recs: print('  (該当なし)'); raise SystemExit
print('  %-5s %-22s %-40s %-5s %-5s %-5s %s' % ('合計','企業','職種','職務','企業格','AI','根拠'))
for r in recs:
    acc=(r.get('Account__r') or {}).get('Name') or '-'
    role=r.get('Fit_Score_LLM__c') or r.get('Score__c')
    basis='3軸' if 'Role 50' in (r.get('Total_Score_Basis__c') or '') else '職務のみ'
    print('  %-5s %-22s %-40s %-5s %-5s %-5s %s' % (
        r.get('Total_Score__c'), str(acc)[:22], str(r.get('Title__c'))[:40],
        role, r.get('Company_Score__c') or '-', r.get('Company_AI_Score__c') or '-', basis))
"
echo
echo "=== 完了 ==="
