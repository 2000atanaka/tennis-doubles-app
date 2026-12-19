# テニス・ダブルス組み合わせ管理アプリ（Render + Google Sheets版）

## 構成
- 画面・アプリ実行：Streamlit / Python
- ホスティング：Render
- データ保存：Googleスプレッドシート（SQLiteは使用しません）
- 組み合わせ最適化：既存の `modules/optimizer.py` を継続利用

参加者・セッション・試合履歴は、アプリから読み書きします。Googleスプレッドシートを直接編集する運用は想定していません。

## Google側の初期設定

1. Google Driveで空のGoogleスプレッドシートを1つ作成します。
2. URLの `/d/` と `/edit` の間にある文字列がスプレッドシートIDです。
3. Google Cloud Consoleでプロジェクトを作成し、**Google Sheets API** を有効にします。
4. サービスアカウントを作成し、JSON形式の鍵を発行します。
5. JSON内の `client_email` に記載されたメールアドレスを、手順1のスプレッドシートに「編集者」として共有します。
6. 最初は空のスプレッドシートで構いません。アプリ初回起動時に次の4シートと列見出しが自動作成されます。

| シート | 主な内容 |
|---|---|
| Players | 参加者情報 |
| Sessions | 開催日・コート数 |
| SessionPlayers | セッションごとの参加者 |
| Matches | 組み合わせ・スコア・休憩者 |
| RosterVersions | 参加者構成の履歴・参加者ごとの固定番号 |
| RoundVersions | 各ラウンドで使用した参加者構成ID |

## Renderへのデプロイ

1. このフォルダ一式をGitHubリポジトリに登録します。
2. Renderで **New + → Blueprint** を選び、リポジトリを接続します。
3. `render.yaml` を読み込んでWeb Serviceを作成します。
4. Renderのサービス設定で次の環境変数を登録します。

| 環境変数 | 値 |
|---|---|
| `GOOGLE_SHEET_ID` | GoogleスプレッドシートURL内のID |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | サービスアカウント鍵JSONの内容全体 |

`GOOGLE_SERVICE_ACCOUNT_JSON` は秘密情報です。GitHubへ登録せず、RenderのEnvironment設定に直接登録してください。
5. Deploy完了後、Renderが表示するURLをブラウザで開きます。

## ローカルで接続テストする場合（Windows PowerShell）

環境変数を設定してから起動します。値は自分のGoogle環境のものに置き換えてください。

```powershell
$env:GOOGLE_SHEET_ID = "スプレッドシートID"
$env:GOOGLE_SERVICE_ACCOUNT_JSON = Get-Content .\service-account.json -Raw
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

`service-account.json` はプロジェクトフォルダに置く場合でもGitHubへ登録しないでください。

## 既存SQLiteデータについて

この版はGoogleスプレッドシートを唯一の保存先として使用します。以前のWindows版で登録した参加者・セッション・試合履歴は、自動ではGoogle側へ移りません。既存データを引き継ぐ場合は、旧アプリの `data/tennis.db` を使って移行してください。Google側にデータが入ったことを確認するまでは、旧SQLiteファイルを削除しないでください。

## 旧SQLiteデータの移行（必要な場合）

旧Windows版に保存済みのデータを引き継ぐ場合は、Renderへ公開する前にWindows上で一度だけ実行します。先にGoogle側の4シートが空であることを確認してください。

```powershell
$env:GOOGLE_SHEET_ID = "スプレッドシートID"
$env:GOOGLE_SERVICE_ACCOUNT_JSON = Get-Content .\service-account.json -Raw
python -m pip install -r requirements.txt
python .\migrate_sqlite_to_sheets.py .\data\tennis.db
```

移行先シートに既存データがある場合、スクリプトは上書きせず中止します。移行結果をGoogleスプレッドシートで確認してからRenderへデプロイしてください。旧 `data/tennis.db` は確認が完了するまで保管してください。

## 注意事項

- Renderのインスタンスが再起動しても、データはGoogleスプレッドシート側に残ります。
- 小規模なサークル利用を想定した構成です。複数インスタンスへのスケールや大量の同時更新には対応していません。
- スプレッドシートの4シートの列名・列順を直接変更しないでください。
- Google Sheets APIの利用制限に達した場合は、Google Cloud側のAPIクォータを確認してください。
- セッション削除では、そのセッションに属するMatches、SessionPlayers、RosterVersions、RoundVersionsも削除します。参加者マスターは削除しません。
- 途中帰宅などで参加者を変更して保存すると、参加者構成IDを自動採番します。開催日セッションIDは維持され、変更前の試合履歴も残ります。
- 参加者変更後も、最初に付けた選択番号は維持されます。新規参加者には、過去に使った番号の次の番号を付けます。帰宅者が再参加した場合も元の番号を維持します。
- 各ラウンドは作成時点の参加者構成IDを記録するため、過去ラウンドは当時の番号で表示されます。
- 女性同士のペアを可能な限り避ける最適化機能を維持しています（男女比などの条件によっては発生します）。

## 画面の使い方

1. 「参加者管理」で参加者を登録します。
2. 「本日の組み合わせ」で開催日を選び、セッションを作成します。
3. 「参加者選択」で当日の参加者を選択して保存します。
4. 「本日の組み合わせ」でラウンドを自動生成します。
5. 各試合の「スコア入力」から結果を登録します。
6. 不要なセッションは「セッションの削除」から選択して削除できます。

## Google Sheets API 429対策（キャッシュ・一括読み込み・再試行）

この版では、Google Sheets APIの読み取り回数を抑えるため、次の対策を追加しています。

- 6シート（Players / Sessions / SessionPlayers / Matches / RosterVersions / RoundVersions）のデータを `values.batchGet` で一括取得
- 取得結果をRenderインスタンス内で既定5秒間キャッシュ
- データ更新後はキャッシュを破棄し、次の読み込みで最新データを取得
- HTTP 429 / 500 / 502 / 503 / 504を指数バックオフで再試行

必要に応じてRenderのEnvironmentで次の任意環境変数を設定できます。

| 環境変数 | 初期値 | 説明 |
|---|---:|---|
| `SHEETS_CACHE_TTL_SECONDS` | `5` | 読み取りキャッシュの秒数 |
| `SHEETS_RETRY_MAX_ATTEMPTS` | `5` | 一時エラー時の最大試行回数（初回を含む） |
| `SHEETS_RETRY_BASE_SECONDS` | `1` | 指数バックオフの初期待機秒数 |

このキャッシュはRenderの各実行インスタンス内に保持されます。複数インスタンスを起動した場合、インスタンス間でキャッシュは共有されません。データ更新後のキャッシュは同一インスタンス内で直ちに破棄されます。
