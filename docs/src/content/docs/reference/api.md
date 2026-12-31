---
title: API リファレンス
description: Hikyaku（hikyaku 0.1.0）が公開するすべての型・列挙型・関数・メソッドの完全な仕様。
---

`import hikyaku` で利用できる公開シンボルをモジュール別にまとめています。`src/lib.shiki` から再エクスポートされている項目は `hikyaku.<名前>` として直接参照できます。各サブモジュールでのみ `pub` として公開されている補助関数・型については、モジュール名（例: `hikyaku.webhook`）を明記しています。

---

## パッケージルートからの再エクスポート（`src/lib.shiki`）

```shiki
pub import sql.{sqlite_schema, sqlite_statements, postgres_schema, postgres_statements}
pub import notice.{Notice, notice, Destination}
pub import outbox.{Outbox, outbox, Delivery, State, InboxItem}
pub import courier.{Courier, courier}
pub import webhook.{sign, verify}
```

---

## SQL・スキーマ（`sql`）

### `sqlite_schema`

```shiki
pub fn sqlite_schema() -> String
```

SQLite 用の DDL 文字列を返します。`tehai.sqlite_schema()` に続けて、`hikyaku_deliveries` テーブル（主キー `INTEGER PRIMARY KEY AUTOINCREMENT`）および 4 つのインデックス（`hikyaku_about`、`hikyaku_inbox`、`hikyaku_unread`、`hikyaku_unsent`）の定義を含みます。

### `postgres_schema`

```shiki
pub fn postgres_schema() -> String
```

PostgreSQL 用の DDL 文字列を返します。`tehai.postgres_schema()` に続けて、`hikyaku_deliveries` テーブル（主キー `BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY`）および 4 つのインデックス定義を含みます。

### `sqlite_statements`

```shiki
pub fn sqlite_statements() -> Array[(String, String)]
```

SQLite 用の名前付き SQL を `(名前, SQL)` の配列として返します。`tehai.sqlite_statements()` の 10 件に Hikyaku 独自の 13 件（`hikyaku_add`、`hikyaku_load`、`hikyaku_sent`、`hikyaku_history`、`hikyaku_history_about`、`hikyaku_failures`、`hikyaku_job`、`hikyaku_discard`、`hikyaku_inbox`、`hikyaku_unread`、`hikyaku_read`、`hikyaku_read_through`、`hikyaku_purge`）を結合した計 23 件です。プレースホルダは `?1`, `?2`, ... です。

### `postgres_statements`

```shiki
pub fn postgres_statements() -> Array[(String, String)]
```

PostgreSQL 用の名前付き SQL 23 件を `(名前, SQL)` の配列として返します。プレースホルダは `$1`, `$2`, ... で、`tehai_take` に `FOR UPDATE SKIP LOCKED` を含みます。

---

## お知らせと送り先（`notice`）

### `Destination`

```shiki
pub enum Destination {
  Inbox(String),
  Email(String),
  Webhook(String),
}
```

通知の送り先を表します。

- `Inbox(user)`: アプリ内通知の送り先となる利用者 ID。空白のみ・空文字・制御文字は不可。
- `Email(address)`: プレーンなメールアドレス（例: `"hana@example.com"`）。`std.email.validate_address` で検証されます。
- `Webhook(name)`: `Courier.with_webhook` に登録したエンドポイント名。空白のみ・空文字・制御文字は不可。

### `Notice`

```shiki
pub struct Notice { /* フィールドは非公開 */ }
```

配信するお知らせの定義です。`hikyaku.notice` で作成します。

#### `Notice` のメソッド

- `pub fn about(self: Self, key: String) -> Self`
  何についてのお知らせかを示すキー（例: `"ticket-12"`）を設定します。`Outbox.history_about` で検索できます。
- `pub fn with_data(self: Self, json: String) -> Self`
  プログラム向けの JSON 文字列を設定します。Webhook ペイロードの `data` および `InboxItem.data` に入ります。
- `pub fn check(self: Self) -> Result[Unit, String]`
  `kind` と `title` が空・空白のみ・制御文字を含まないこと、および `data` が設定されている場合に正しい JSON であることを検証します。
- `pub fn fields(self: Self) -> (String, String, String, String, Option[String])`
  `(kind, topic, title, body, data)` のタプルを返します。

### `notice`

```shiki
pub fn notice(kind: String, title: String, body: String) -> Notice
```

通知の種類 `kind`（例: `"booking.approved"`）、件名 `title`（メールの Subject）、本文 `body` から `Notice` を生成します。初期状態では `topic` は `""`、`data` は `None` です。

### サブモジュール公開関数（`hikyaku.notice`）

以下は `src/notice.shiki` で `pub` として公開されています（パッケージルートには再エクスポートされません）。

- `pub fn place(to: Destination) -> Result[(String, String), String]`
  `Destination` を検証し、DB 保存用の `(channel, address)` タプル（`"inbox"` / `"email"` / `"webhook"`）に変換します。`Email` は `email.validate_address(address)?.email()` に正規化されます。
- `pub fn destination(channel: String, address: String) -> Destination`
  DB から読み出した `(channel, address)` を `Destination` に復元します（`"inbox"` → `Inbox`、`"email"` → `Email`、それ以外 → `Webhook`）。

---

## アウトボックス・履歴・既読（`outbox`）

### `Outbox`

```shiki
pub struct Outbox { /* フィールドは非公開 */ }
```

ホストポリシーで許可されたデータベース上の通知アウトボックスを表します。`hikyaku.outbox` で作成します。

### `outbox`

```shiki
pub fn outbox(database: String) -> Result[Outbox, String]
```

データベース名 `database` から `Outbox` を生成します。既定の最大試行回数（`max_attempts`）は `12` 回です。`database` が空または空白のみの場合は `Err("expected a database")` を返します。

### `State`

```shiki
pub enum State { Waiting, Sent, Failed }
```

配信レコードの状態を表します。

- `Waiting`: 送信待ち、または送信処理中（`sent_at IS NULL` かつ `tehai_jobs.state IN ('ready', 'running')`）。
- `Sent`: 送信完了（`sent_at IS NOT NULL`）。アプリ内通知は登録直後から `Sent` です。
- `Failed`: 最大試行回数を使い切って失敗した状態。

### `Delivery`

```shiki
pub struct Delivery {
  pub id: Int,
  pub to: Destination,
  pub kind: String,
  pub about: String,
  pub title: String,
  pub state: State,
  pub attempts: Int,
  pub last_error: Option[String],
  pub created_at: Int,
  pub sent_at: Option[Int],
}
```

配信履歴の 1 件を表します。`created_at` と `sent_at` は Unix ミリ秒です。`attempts` はジョブが存在する間は `tehai_jobs.attempt`、ジョブ削除後は `hikyaku_deliveries.attempts` が入ります。

### `InboxItem`

```shiki
pub struct InboxItem {
  pub id: Int,
  pub kind: String,
  pub about: String,
  pub title: String,
  pub body: String,
  pub data: Option[String],
  pub created_at: Int,
  pub read_at: Option[Int],
}
```

利用者宛てのアプリ内通知 1 件を表します。`created_at` と `read_at` は Unix ミリ秒で、未読の間は `read_at` が `None` です。

### `Outbox` のメソッド

#### 設定・参照

- `pub fn attempts(self: Self, max: Int) -> Result[Self, String]`
  送り先ごとの最大試行回数を `1`〜`1000` の範囲で設定します。範囲外は `Err("expected 1 to 1000 attempts")` を返します。
- `pub fn source(self: Self) -> String`
  設定されているデータベース名を返します。
- `pub fn queue(self: Self, channel: String) -> Result[tehai.Queue, db.DbError]`
  チャネル名 `channel` に対応する `tehai.Queue`（キュー名 `"hikyaku-" + channel`）を返します。

#### 通知の登録

- `pub async fn send_in(self: Self, tx: DbTransaction, notice: Notice, to: Array[Destination]) -> Result[Array[Int], db.DbError] effects { Async, Clock, Database }`
  既存のトランザクション `tx` 内で `notice` と全送り先を検証し、`hikyaku_deliveries`（およびメール・Webhook の場合は対応する `tehai` キュー）へ登録します。戻り値は `to` と同じ順序の配信 ID 配列です。検証に失敗した場合は何も挿入せず `Err` を返します。
- `pub async fn send(self: Self, notice: Notice, to: Array[Destination]) -> Result[Array[Int], db.DbError] effects { Async, Clock, Database }`
  独自のトランザクションを開始して `send_in` を実行・コミットします。失敗時は `errdefer` でロールバックします。

#### 配信履歴と失敗管理

- `pub async fn history(self: Self, before: Option[Int], limit: Int) -> Result[Array[Delivery], db.DbError] effects { Async, Database }`
  新しい順（`id DESC`）に配信履歴を取得します。`before` が `Some(id)` の場合はその ID 未満を取得します。`limit` は `1`〜`1000`。
- `pub async fn history_about(self: Self, key: String, before: Option[Int], limit: Int) -> Result[Array[Delivery], db.DbError] effects { Async, Database }`
  `.about(key)` が一致する配信履歴を新しい順に取得します。`limit` は `1`〜`1000`。
- `pub async fn failures(self: Self, before: Option[Int], limit: Int) -> Result[Array[Delivery], db.DbError] effects { Async, Database }`
  失敗状態（`State.Failed`）の配信を新しい順に取得します。`limit` は `1`〜`1000`。
- `pub async fn retry(self: Self, id: Int) -> Result[Bool, db.DbError] effects { Async, Clock, Database }`
  失敗した配信 `id` の `tehai` ジョブを再実行可能に戻します。該当しない、または失敗状態でない場合は `Ok(false)` を返します。
- `pub async fn discard(self: Self, id: Int) -> Result[Bool, db.DbError] effects { Async, Database }`
  失敗した配信 `id` と対応する `tehai` ジョブを削除します。送信済み・送信待ち・存在しない場合は `Ok(false)` を返します。
- `pub async fn purge(self: Self, age_ms: Int) -> Result[Int, db.DbError] effects { Async, Clock, Database }`
  送信から `age_ms` ミリ秒以上経過した配信と `hikyaku-email` / `hikyaku-webhook` の完了済みジョブを削除し、削除した配信件数を返します。未読のアプリ内通知・送信待ち・失敗配信は削除しません。`age_ms < 0` は `Err(db.Query("expected a non-negative age"))`。

#### アプリ内通知・既読管理

- `pub async fn inbox(self: Self, user: String, before: Option[Int], limit: Int) -> Result[Array[InboxItem], db.DbError] effects { Async, Database }`
  `user` 宛てのアプリ内通知を新しい順に取得します。`limit` は `1`〜`1000`。
- `pub async fn unread(self: Self, user: String) -> Result[Int, db.DbError] effects { Async, Database }`
  `user` の未読アプリ内通知件数を返します。
- `pub async fn read(self: Self, user: String, id: Int) -> Result[Bool, db.DbError] effects { Async, Clock, Database }`
  `user` 宛ての通知 `id` を既読にします（すでに既読なら元の `read_at` を維持）。該当通知が存在しなければ `Ok(false)` を返します。
- `pub async fn read_through(self: Self, user: String, id: Int) -> Result[Int, db.DbError] effects { Async, Clock, Database }`
  `user` 宛てで `id` 以下の未読通知をすべて既読にし、更新件数を返します。

### サブモジュール公開関数（`hikyaku.outbox`）

- `pub async fn now() -> Result[Int, db.DbError] effects { Async, Clock }`
  `Clock.now_millis()` を呼び出し、エラーを `db.DbError` へ変換して返します。

---

## 送信ワーカー（`courier`）

### `Courier`

```shiki
pub struct Courier { /* フィールドは非公開 */ }
```

待機中のメール・Webhook 配信を送信するワーカー構成を表します。`hikyaku.courier` で作成します。

### `courier`

```shiki
pub fn courier(outbox: Outbox) -> Courier
```

既定設定の `Courier` を生成します。既定値は 1 回の試行タイムアウト `30000` ms（30 秒）、指数バックオフ `5000` ms（5 秒）〜 `3600000` ms（1 時間）です。

### `Courier` のメソッド

- `pub fn with_email(self: Self, server: email.SmtpServer, from: email.Address) -> Self`
  メール送信用の SMTP サーバーと差出人アドレスを設定します。SMTP の認証情報はホストポリシー側で設定します。
- `pub fn with_webhook(self: Self, name: String, url: String, secret: String) -> Result[Self, String]`
  論理名 `name` に対応する Webhook エンドポイントと秘密鍵を登録します。`secret` は 24〜64 バイトの Base64（`whsec_` 付き／なし両対応）、`url` は `http` / `https` で userinfo・fragment を含まない形式である必要があります。同名の二重登録は `Err` を返します。
- `pub fn timeout(self: Self, ms: Int) -> Self`
  1 回の送信試行の時間上限（ミリ秒）を設定します。
- `pub fn backoff(self: Self, base_ms: Int, max_ms: Int) -> Self`
  失敗時の再試行待機時間（初回基準 `base_ms`、上限 `max_ms`、ミリ秒）を設定します。
- `pub async fn drain(self: Self) -> Result[Int, db.DbError] effects { Async, Clock, Database, Network }`
  登録済みのチャネル（`with_email` および/または `with_webhook`）について、その時点で期限が来ている配信をすべて処理し、試行した合計回数を返します。
- `pub async fn run(self: Self, idle_ms: Int) -> Result[Unit, db.DbError] effects { Async, Clock, Database, Network }`
  永続的な DB エラーが起きるまで常駐して送信し続けます。送信対象がないときは `idle_ms` ミリ秒ごとにポーリングします（既定ポリシーでは最大 10 秒）。メールと Webhook の両方が設定されている場合は `Task.select` で並行実行します。どちらも未設定の場合は `Err(db.Query("expected a mail server or a webhook"))` を返します。

### サブモジュール公開関数（`hikyaku.courier`）

以下は `src/courier.shiki` で `pub` として公開されています（パッケージルートには再エクスポートされません）。

- `pub fn mail_of(from: email.Address, to: String, title: String, body: String, id: String, created_at: Int) -> Result[email.Message, String]`
  配信レコードの情報から `std.email.Message` を組み立てます。`Date`（UTC）、`Message-ID`（`hikyaku-{id}@{from.domain}`）、`Auto-Submitted: auto-generated`、プレーンテキスト本文を付与します。
- `pub fn event_of(kind: String, title: String, body: String, data: Option[String], created_at: Int) -> Result[String, String]`
  Webhook 送信用の JSON 文字列 `{ "type": ..., "timestamp": ..., "data": ... }` を組み立てます。`data` が `None` の場合は `{ "title": title, "body": body }` になります。

---

## Webhook 署名・検証（`webhook`）

### `sign`

```shiki
pub fn sign(secret: String, id: String, seconds: Int, body: String) -> Result[String, String]
```

Standard Webhooks v1 の `webhook-signature` ヘッダー値（`"v1," + Base64(HMAC-SHA256(key, "{id}.{seconds}.{body}"))`）を生成します。`secret` は 24〜64 バイトの Base64（`whsec_` 付き／なし両対応）である必要があります。

### `verify`

```shiki
pub fn verify(secret: String, headers: Array[(String, String)], body: String, now_ms: Int) -> Result[Bool, String]
```

Webhook 受信側でリクエストの署名を検証します。

- `secret` が不正（Base64 不正または 24〜64 バイト外）の場合は `Err` を返します。
- `webhook-id` / `webhook-timestamp` / `webhook-signature` のいずれかが欠落している、タイムスタンプが整数でない、`now_ms / 1000` との差が ±300 秒を超えている、または一致する `v1,` 署名がない場合は `Ok(false)` を返します。
- 空白区切りの複数署名のうち 1 つでも有効な `v1,` 署名が一致すれば `Ok(true)` を返します。

### サブモジュール公開型・関数（`hikyaku.webhook`）

以下は `src/webhook.shiki` で `pub` として公開されています（パッケージルートには再エクスポートされません）。

- `pub struct Endpoint { pub name: String, /* 他のフィールドは非公開 */ }`
  検証済みの Webhook 送信先エンドポイントを表します。
- `pub fn endpoint(name: String, address: String, secret: String) -> Result[Endpoint, String]`
  秘密鍵と URL（`http` / `https`、非空ホスト、userinfo・fragment なし）を検証して `Endpoint` を生成します。
- `pub async fn post(to: Endpoint, id: String, seconds: Int, body: String) -> Result[Unit, String] effects { Async, Network }`
  `webhook-id`・`webhook-timestamp`・`webhook-signature` ヘッダーを付けて JSON 本文を POST し、応答ストリームを即座に破棄したうえでステータスが `200`〜`299` であることを確認します。ホスト名の場合は `net.dns_resolve` で解決し、リダイレクトには追従しません。
