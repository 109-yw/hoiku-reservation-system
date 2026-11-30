# 一時預かり保育予約システム

## Python API（試作）

Python側ではFlaskとSQLiteを使い、予約枠の空き状況確認、仮押さえ、仮押さえの確定・取消を提供します。CSVデータを使用して初回データベースを作成します。起動時に `SQL/childcare_v2.sql` のスキーマと `SQL/csv_export_all.zip` 内の全テーブルCSVを読み込み、CSVに含まれるIDと親子関係をそのまま反映します。同じ保護者IDを持つ複数児童は同一世帯として扱われます。児童のカルテステータスと確認日時は、起動時に `SQL/children.csv` の値で同期します。データベースの初回作成に成功した後は全体を再インポートせず、予約や登録内容を保持します。既存のDBは初回移行時にCSV全体で置き換わるため、CSVにない予約やアカウントも置き換えられます。

```powershell
python -m pip install -r requirements.txt
python hoiku.py
```

サーバーは `http://127.0.0.1:5000` で起動します。DBの保存先は `HOIKU_DATABASE` 環境変数で変更できます。
トップページと予約カレンダーも同じサーバーから配信されます。`http://127.0.0.1:5000/` を開いてください。
ログイン画面 (`/login` または `/html/login.html`) では保護者アカウントを新規登録でき、ログインすると `html/user_home.html` のユーザー別マイページ (`/html/user_home.html`) に移動します。ログイン中の保護者IDを使って、その世帯の児童・予約・ポイントを表示します。登録時のパスワードはハッシュ化して保存します。セッション署名鍵は `HOIKU_SECRET_KEY` 環境変数で設定できます。

`SQL/guardians.csv` の `password` 列は起動時に読み込まれ、DBには Werkzeug のパスワードハッシュとして保存されます。CSVのパスワードを更新して再起動すると、DBの該当保護者のパスワードも更新されます。CSV自体には平文のパスワードが含まれるため、ファイルを外部へ共有せず、アクセスを制限してください。

### API

- `GET /api/health` — 起動確認
- `GET /api/availability?care_date=YYYY-MM-DD` — 1時間ごとの空き状況
- `GET /api/availability/month?year=YYYY&month=M` — 月内の開所日と空き状況
- `GET /api/waitlist/order` — 優先ポイント降順、申込時刻昇順のキャンセル待ち予約ID一覧
- `POST /api/holds` — 仮押さえを作成
- `POST /api/holds/<reservation_id>/confirm` — 仮押さえを確定
- `DELETE /api/holds/<reservation_id>` — 仮押さえを取り消す
- `POST /api/waitlist/offers/<offer_id>/accept` — キャンセル待ちオファーを受諾
- `POST /api/waitlist/offers/<offer_id>/decline` — キャンセル待ちオファーを辞退

予約カレンダーは月別APIから開所日・空き状況を取得します。保護者に紐づく承認済み児童を複数選択でき、満員の日付も選べます。選択児童ごとに同じ日程で予約を作成し、空き枠がある児童は仮押さえします。枠が満員の児童はキャンセル待ちを作成する前に確認を表示し、保護者が「キャンセル待ち予約をする」を押した場合のみ登録します。各仮押さえは画面上で個別に確定します。キャンセル待ちの申請入口は予約画面に統合し、旧 `/html/waiting.html` は予約画面へ転送します。

定員または保育士配置の上限超過で予約枠を確保できない場合、キャンセル待ちを希望する保護者の同意後に登録されます。`POST /api/holds` は既定で満員時に `waitlist_confirmation_required` を返し、`waitlist_confirmed: true` が指定された場合のみキャンセル待ちとして登録します。カレンダーの「残りわずか」は日全体の目安であり、選択時間帯が満員になる場合があります。キャンセルが発生すると、同じ日付・重なる時間帯を利用できる申込者のうち、優先ポイントが最も高い保護者へメールとマイページでオファーを通知します。回答期限内に受諾すると予約が成立し、受諾した保護者のポイントは0にリセットされます。辞退または期限切れの場合は次の候補者へ順番にオファーします。キャンセル待ち登録時点ではポイントを付与せず、該当の空き枠が解決した際にオファーを受け取らなかったままキャンセル待ちを継続している申込者へ、設定 `waitlist_lose_points`（初期値1）を加算します。残高は `guardians.priority_points`、履歴は `point_ledger` に保存します。初期保有ポイントは0で、ポイントに上限はありません。

最初のオファー期限は予約開始時刻の2時間前です。期限切れまたは辞退で次の候補者へ移った場合は、設定 `offer_response_minutes`（初期値30分）ごとの期限を割り当て、3人目までで繰り上げを終了します。2時間前を過ぎてからキャンセルが発生した場合は、新しいオファーを発行しません。`python hoiku.py` で起動した場合はバックグラウンド処理が15秒ごとに期限を確認し、次候補へ繰り下げます。また、マイページや関連APIへのアクセス時にも期限を確認します。既存の回答待ちオファーも新しい期限へ更新します。メール送信には `HOIKU_SMTP_HOST` と `HOIKU_SMTP_FROM` が必要です。必要に応じて `HOIKU_SMTP_PORT`（既定587）、`HOIKU_SMTP_USER`、`HOIKU_SMTP_PASSWORD`、`HOIKU_SMTP_STARTTLS`（既定有効）、`HOIKU_BASE_URL`（既定 `http://127.0.0.1:5000`）を設定してください。SMTP未設定・送信失敗はアプリログに記録され、オファー自体はマイページに表示されます。

仮押さえのJSON例:

```json
{
  "child_id": 1,
  "care_date": "2026-11-11",
  "course": "morning"
}
```

`course` は `morning`（9:00〜13:00）、`afternoon`（13:00〜17:00）、`full_day`（9:00〜17:00）から選びます。同じ児童の同一日・同一時間帯に有効な予約やキャンセル待ちがある場合は重複登録を拒否します。午前・午後は重ならない別々の予約として登録できます。

予約は承認済みカルテの児童のみ受け付け、予約日の年齢区分から料金と保育士コストを決めます。仮押さえ作成・確定時はSQLiteの `BEGIN IMMEDIATE` で同時更新を直列化します。キャンセル待ちは同じトランザクションで申込時刻・ポイントを保存します。キャンセル待ち一覧はC APIと同じポイント降順、申込時刻昇順（同時刻なら予約ID昇順）です。

## C言語の予約ロジック

C言語の予約処理は `c/hoiku.c`、公開関数の宣言は `c/hoiku.h` にあります。既存のSQLiteデータベースを開き、その接続（`sqlite3 *`）を関数に渡して使います。ヘッダーは `../SQL/sqlite3.h` を参照するため、リポジトリ内の `SQL/` フォルダと `c/` フォルダの配置を保ってください。

### 実装している機能

- **同時予約の排他制御:** 予約の確認から登録まで `BEGIN IMMEDIATE` トランザクションで直列化します。SQLiteが使用中の場合は最大10秒待ちます。成功時の `COMMIT`、失敗時の `ROLLBACK` でトランザクションとロックを終了します。
- **予約とキャンセル待ち:** `hoiku_reserve` は開所日、予約時間、児童の承認状態を確認して予約します。予約時間は9時から17時まで、2時間以上で指定できます。利用可能なら仮押さえ（`held`）と時間枠を登録し、上限を超える場合は時間枠を確保せずキャンセル待ち（`waitlisted`）に登録します。
- **年齢別リソース計算:** 予約日の生年月日から児童の月齢を計算し、`age_classes` から料金と `staff_cost` を取得します。予約する各1時間枠について、利用中の児童数と保育士コストを合計します。人数は `settings.max_children`、保育士コストは `settings.staff_count` と5人分のうち小さい方を上限に判定します。
- **開所日判定:** `operating_days.csv` の `care_date` と `is_open` を取り込んだ `operating_days` テーブルを参照します。`is_open=1` の日のみ予約でき、`is_open=0` の休業日やCSVにない日付は予約できません。開所日のCSVには定員列がないため、人数・保育士の上限は `settings` テーブルから取得します。
- **キャンセル待ちの優先順位:** `hoiku_get_waitlist_order` は保護者の `priority_points` が多い順、同じポイントなら受付時刻が早い順に予約IDを返します。受付時刻は `attempted_at_ms` 引数でUnix時刻のミリ秒として渡します。
- **キャンセルと枠の解放:** `hoiku_cancel` は予約状態をキャンセルにし、その予約の時間枠を削除します。キャンセルによって空いた枠からキャンセル待ちを自動で繰り上げる処理はありません。

### C APIの使い方

最初に `hoiku_initialize(db, error, sizeof(error))` を呼び、SQLite接続の設定を行います。予約APIの戻り値は `HOIKU_RESERVED`（仮押さえ登録）、`HOIKU_WAITLISTED`（キャンセル待ち登録）、`HOIKU_ERROR`（失敗）です。失敗時は `error` に説明が入り、成功時は `reservation_id` に予約IDが入ります。

```c
#include "c/hoiku.h"

char error[512];
sqlite3_int64 reservation_id;
int result = hoiku_reserve(
    db,
    1,                  /* 児童ID */
    "2026-11-11",       /* 予約日 */
    9, 12,              /* 9時から12時まで */
    attempted_at_ms,    /* 申込受付時刻（Unix時刻のミリ秒） */
    &reservation_id,
    error, sizeof(error)
);
```

キャンセル待ち一覧の配列は呼び出し側が `free()` で解放します。`c/hoiku.c` は `main` 関数を持たない部品のため、単独では実行ファイルになりません。VS CodeのCビルドタスクではオブジェクトファイルとしてコンパイルします。実際にアプリとして実行する場合は、`main` 関数を持つプログラムと `SQL/sqlite3.c` を合わせてビルド・リンクしてください。

Python APIは、予約・キャンセル待ちの判定にビルド済みの `hoiku_cli.exe` を起動してCロジックを呼び出します。FlaskからC関数を直接バインドする方式ではありません。キャンセル後のオファー送信・回答管理・ポイント処理はPython側で行います。Cロジック用のDBは、記載のテーブルと列を持つ `childcare_v2.sql` で初期化してください。

テスト:

```powershell
python -m unittest discover -s tests
```

決済機能は未実装です。CSRF対策など本番向けの対策も未整備です。インターネットに公開しないでください。
