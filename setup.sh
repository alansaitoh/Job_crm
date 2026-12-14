#!/bin/bash
set -u
cd "$(dirname "$0")"
ORG=devorg
PS=force-app/main/default/permissionsets/Job_Search_CRM.permissionset-meta.xml

echo "=== 1. 権限セットの説明文を255文字以内に収める ==="
if [ ! -f "$PS" ]; then
  echo "  ### $PS が見つかりません"; exit 1
fi
/usr/bin/python3 - "$PS" <<'PY'
import re, sys, pathlib
p = pathlib.Path(sys.argv[1])
s = p.read_text(encoding="utf-8")
m = re.search(r"<description>(.*?)</description>", s, re.S)
if not m:
    print("  description タグなし（修正不要）"); raise SystemExit(0)
cur = m.group(1)
if len(cur) <= 255:
    print("  OK: %d 文字" % len(cur)); raise SystemExit(0)
new = ("Read/write access to the job-search CRM custom objects and fields. "
       "Metadata API deploys leave new fields hidden from all profiles, "
       "so this permission set is what makes them visible.")
s = s[:m.start()] + "<description>" + new + "</description>" + s[m.end():]
p.write_text(s, encoding="utf-8")
print("  修正: %d 文字 -> %d 文字" % (len(cur), len(new)))
PY

echo
echo "=== 2. デプロイ（失敗したら最大3回まで再試行）==="
DEPLOY_OK=0
for i in 1 2 3; do
  OUT=$(sf project deploy start --source-dir force-app --target-org "$ORG" --wait 30 --concise 2>&1)
  if echo "$OUT" | grep -q "Status: Succeeded"; then
    echo "  成功（${i}回目）"
    DEPLOY_OK=1
    break
  fi
  echo "  ${i}回目 失敗:"
  echo "$OUT" | grep -E "Status:|fetch failed|Error|Problem|max length|invalid|not found" | head -6 | cut -c1-160 | sed 's/^/    /'
  sleep 5
done
if [ "$DEPLOY_OK" != "1" ]; then
  echo
  echo "### デプロイが3回とも失敗。上のエラー行を貼ってください。"
  exit 1
fi

echo
echo "=== 3. 権限セットを自分に割り当て ==="
sf org assign permset --name Job_Search_CRM --target-org "$ORG" 2>&1 \
  | grep -vE '^\s*$' | head -8 | cut -c1-160 | sed 's/^/  /'

echo
echo "=== 4. 項目が参照できるか確認 ==="
check() {
  local label="$1"; shift
  local q="$1"
  local r
  r=$(sf data query --query "$q" --target-org "$ORG" 2>&1)
  if echo "$r" | grep -q "No such column"; then
    echo "  NG  $label  ->  $(echo "$r" | grep -o "No such column '[^']*'" | head -1)"
  elif echo "$r" | grep -q "Total number of records"; then
    echo "  OK  $label"
  else
    echo "  ??  $label  ->  $(echo "$r" | tr '\n' ' ' | cut -c1-140)"
  fi
}
check "Job_Posting__c" "SELECT Id, Core_Function__c, Work_Model__c, Salary_Min__c, Salary_Currency__c, Seniority__c, Role_Scope__c, JD_Text__c, Fit_Score_LLM__c, Score_Gap__c, Days_Open__c, Decision__c, People_Mgmt_Required__c, Primary_City__c, Office_Days__c FROM Job_Posting__c LIMIT 1"
check "Opportunity"    "SELECT Id, Application_External_Id__c, Applied_Date__c, Source_Channel__c, Days_Since_Applied__c, Stale__c, Next_Action__c FROM Opportunity LIMIT 1"
check "Account"        "SELECT Id, Company_External_Id__c, Company_Tier__c, WLB_Score__c, Valuation_USD_B__c, AI_Native__c, ATS__c FROM Account LIMIT 1"
check "Pipeline_Run__c" "SELECT Id, Api_Calls_Remaining__c, Status__c, Loader__c, Records_Upserted__c FROM Pipeline_Run__c LIMIT 1"

echo
echo "=== 完了 ==="
echo "4行すべて OK なら完成です。"
