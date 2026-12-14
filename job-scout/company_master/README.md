# 企業マスター作成（job-scout拡張 Step 1）

米国・欧州の評価額／時価総額 $1B 以上の企業（ユニコーン＋上場企業）を1つのCSVにまとめます。
このCSVが、Step 2（ATS判定）と Step 3（毎日の求人取得）の母数になります。

## 配置

```
~/job-scout/company_master/
├── build_company_master.py
├── README.md
└── data/
    ├── company_overrides.csv      手動補正（同梱）
    ├── unicorns_cbinsights.tsv    ← 手順1で作成
    ├── public_companies_raw.csv   ← 自動ダウンロード
    └── companies_master.csv       ← 出力
```

## 手順

1. **CB Insightsのユニコーン一覧を保存する**
   コピーした表がクリップボードに残っている状態で、ターミナルで次を実行します。
   ```bash
   cd ~/job-scout/company_master
   pbpaste > data/unicorns_cbinsights.tsv
   head -3 data/unicorns_cbinsights.tsv   # タブ区切りで7列あるか確認
   ```
   クリップボードが消えていたら、CB Insightsの一覧を表ごとコピーし直してから実行してください。

2. **実行する**
   ```bash
   python3 build_company_master.py
   ```
   CompaniesMarketCap から全上場企業のCSVを取得し、`data/companies_master.csv` を作ります。
   最後に「欧州／米国 × ユニコーン／上場」の件数が表示されます。

3. **（任意）対象国を増やす**
   ```bash
   python3 build_company_master.py --no-download --extra-countries Israel Canada
   ```

## ダウンロードがうまくいかない場合

ブラウザで `https://companiesmarketcap.com/?download=csv` を開き、
保存したファイルを `data/public_companies_raw.csv` に置いてから、
`python3 build_company_master.py --no-download` を実行してください。

## 出力の見方（companies_master.csv）

| 列 | 内容 |
|---|---|
| type | unicorn / public |
| region | Europe / US（`--extra-countries` 指定時は Other も） |
| europe_priority | 欧州企業は 1 |
| valuation_usd_b | ユニコーンは最終評価額、上場企業は取得時点の時価総額（$B） |
| as_of | ユニコーンはCB Insightsの掲載日、上場企業はCSV取得日 |
| note | 手動補正のメモ、重複の要確認など |
| careers_url / ats / ats_slug / ats_status / ats_checked_at | Step 2 で埋める列（再実行しても消えません） |

**note に「要確認」と出た行**は、ユニコーン一覧の社名と上場企業の社名が似ている（上場済みの可能性がある）ものです。
同一企業なら `company_overrides.csv` に `社名,exclude,1` を追加してください。

## 手動補正（company_overrides.csv）

1行に1項目です。`field` には `exclude`（1で除外）、`country`、`city`、`valuation_usd_b`、`status`、`note` が使えます。

```
company,field,value,memo
SumUp,country,United Kingdom,本社はロンドン
```

## 既知のデータの癖

- CB Insightsの評価額は最終調達時点の値のため、古いことがあります（例：Teyaは2021年の値）。
  評価額は足切りではなく参考情報として扱います。
- CB Insightsの一覧には、上場済み・買収済みの企業が残っていることがあります。
- 国が登記上の所在地（米国デラウェア州など）になっている企業があります。気づいたものから補正ファイルに追加してください。

---

# ATS判定（Step 2）

`companies_master.csv` の各社について、求人を自動取得できる採用管理システム（ATS）と識別子を判定します。

## 手順

1. **1社だけ試す**（詳細ログが出ます）
   ```bash
   python3 detect_ats.py --company "Teya"
   ```
2. **欧州50社で試す**
   ```bash
   python3 detect_ats.py --region Europe --limit 50
   ```
   結果の件数と `data/manual_review.csv` を見て、精度を確認します。
3. **全社を処理する**（初回は1〜2時間程度。途中で止めても、再実行すれば続きから処理します）
   ```bash
   python3 detect_ats.py
   ```

## 判定の流れ

1. Wikidataで公式サイトを取得し、トップページと採用ページのリンクからATSを検出して、APIで実在を確認
2. 見つからなければ、社名から識別子を推測して各ATSに問い合わせ
3. どちらでも判定できない企業は `data/manual_review.csv` に理由付きで出力（欧州企業が先頭）

対応ATS: Greenhouse、Lever、Ashby、Workable、SmartRecruiters、Recruitee、Teamtailor、Personio、Workday

## ats_status の意味

| 値 | 意味 |
|---|---|
| found_high | 判定済み（公式サイトのリンク、または社名の一致で確認） |
| found_medium | 社名からの推測で見つかったが、同名の別会社の可能性あり（要確認） |
| unsupported | 非対応のATS（SuccessFactors、Taleo、iCIMSなど） |
| not_found | 判定できず |
| error | 一時的なエラー（次回実行時に自動で再判定） |
| found_manual / manual_skip | 手動設定を反映 |

## 手動確認の結果を反映する

`data/ats_manual.csv` を作り、確認した結果を書いてください。次回の実行時に反映されます。

```
company,ats,ats_slug,memo
Sierra,ashby,Sierra,採用ページで確認
Apple,skip,,独自サイト。手動で追う
Acme,workday,acme.wd5/External_Careers,
```

- `ats` に対応ATS名を書くと、自動取得の対象になります。
- `skip` と書くと、自動取得の対象外（手動で追う企業）になります。
- Workdayの識別子は、採用ページのURL `https://acme.wd5.myworkdayjobs.com/en-US/External_Careers` から `acme.wd5/External_Careers` の形で書きます。

## その他

- `--recheck-days 30`：30日以上前に判定した企業も再判定します（ATSの乗り換え対策。月1回程度の実行がおすすめ）。
- `build_company_master.py` を再実行しても、判定結果の列は消えません。
- 大量アクセスにならないよう、並列数は6に抑えています（`--workers` で変更可）。

---

# 求人取得・通知（Step 3）

ATS判定済み（`found_high` / `found_manual`）の企業から求人を取得し、
**ロンドン勤務 × GTM系タイトル**の求人をルールベースで採点して、新着をメールで通知します。

## 初回設定

1. メール設定ファイルを作る
   ```bash
   cp config.example.json config.json
   open -e config.json
   ```
   送信元のGmailアドレス、アプリパスワード、受け取り先を書いて保存します。
   アプリパスワードは Googleアカウント →「セキュリティ」→「アプリパスワード」で発行できます（2段階認証が必要）。

2. 送信せずに試す
   ```bash
   python3 fetch_jobs.py --dry-run
   open data/digest_preview.html
   ```

3. 実際に送信する
   ```bash
   python3 fetch_jobs.py
   ```
   初回は掲載中の該当求人がすべて「新着」として届きます。2回目以降は新着分だけです。

4. 毎朝8:00の定期実行を登録する
   ```bash
   ./install_schedule.sh
   ```
   Macがスリープ中だった場合は、次に起動したときに実行されます。電源が切れていた日は実行されません。
   ログは `logs/fetch_jobs.log` に出ます。

## 採点ルール（0〜100点、基準40点）

| 区分 | 内容 |
|---|---|
| 加点 | 職位（Head/Director +10、Senior Manager/Lead +8、Manager +6）、職種名（Planning/Strategy/RevOps等 +8） |
| 加点（本文） | Quota、Capacity、Territory（各+6）、Headcount、Forecast、年次計画（各+4）、Coverage、財務モデル、AI活用（各+3）、SQL/Python（+2） |
| 加点（会社） | 欧州発 +8、規模（$10B以上 +8、$3B以上 +5、それ以外 +3） |
| 給与 | 記載上限が£120k以上 +6、£100k未満 −10 |
| 減点 | マネジメント必須の記述 −15、エンジニアリング必須の記述 −10、営業目標を持つ役割 −8、Enablement寄り・システム管理寄り −6 |

- タイトルの対象・除外キーワードは `fetch_jobs.py` の `TITLE_INCLUDE` / `TITLE_EXCLUDE` で調整できます。
- 通知する最低点を決めたい場合は `--min-score 50` のように指定します（既定は全件）。

## 出力

- `data/jobs_current.csv`：現在掲載中の該当求人の全件（メールにも添付）
- `data/digest_preview.html`：`--dry-run` 時のメール内容
- `data/jobs_seen.json`：既読管理（削除すると次回は全件が新着扱い）

## 定期メンテナンス（月1回程度）

```bash
python3 detect_ats.py --recheck-days 30
```
ATSの乗り換えや、新しく判定できる企業を反映します。
企業マスター自体の更新（CB Insightsの一覧の貼り直し）は、数ヶ月に1回で十分です。
