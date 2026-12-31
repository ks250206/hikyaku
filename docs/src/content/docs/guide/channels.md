---
title: 通知チャネルと既読管理
description: Notice と 3 つの配信経路（アプリ内通知・SMTP メール・Webhook）、既読管理 API、Courier の実行と並行送信モデルを解説します。
---

Hikyaku では、1 つの `Notice` に対して複数の送り先（`Destination`）を指定し、アプリ内通知・メール・Webhook へ一括登録できます。

## `Notice` の作成と入力検証

`hikyaku.notice(kind, title, body)` でお知らせを作成し、必要に応じて `.about(key)` と `.with_data(json)` を連鎖させます。

```shiki
let notice = hikyaku.notice("ticket.answered", "お問い合わせに回答しました", answer_text)
  .about("ticket-12")
  .with_data(Json.encode(ticket)?)
```

| 項目 | 役割 |
| --- | --- |
| `kind` | プログラムが通知の種類を見分ける識別子（例: `"ticket.answered"`, `"booking.approved"`）。Webhook の `type` フィールドになります。 |
| `title` | 通知の件名。メールの `Subject` ヘッダーにもそのまま使われます。 |
| `body` | 通知の本文。メールではプレーンテキスト本文になります。 |
| `.about(key)` | 何に関する通知かを示すトピックキー（例: `"ticket-12"`）。後で `outbox.history_about(key, ...)` で絞り込めます。 |
| `.with_data(json)` | プログラム向けの JSON 文字列。アプリ内通知の `InboxItem.data` と、Webhook ペイロードの `data` に入ります。 |

### 登録時の事前検証（すべて成功か、何も残さないか）

`outbox.send` / `outbox.send_in` は DB へ書き込む前に `notice.check()` と全送り先の検証を実行します。次のいずれかに該当すると `Err(db.Query(...))` を返し、**1 件も登録しません**。

- `kind` または `title` が空・空白のみ、または制御文字（改行 `\n`・`\r`・タブ・`\u{7f}` など）を含む
- `.with_data(json)` に与えた文字列が正しい JSON でない
- `Destination.Inbox(user)` の `user` が空・空白のみ、または制御文字を含む
- `Destination.Email(address)` が `std.email.validate_address` に通らない不正なメールアドレスである
- `Destination.Webhook(name)` の `name` が空・空白のみ、または制御文字を含む

## 3 つの配信チャネル

`Destination` 列挙型で送り先を表現します。同じ `send` / `send_in` 呼び出しに複数のチャネルや複数の宛先を混在させられます。返り値の `Array[Int]` は、引数 `to` に渡した順序と 1 対 1 に対応する配信 ID です。

### 1. アプリ内通知（`Destination.Inbox(user)`）

- 登録（コミット）と同時に `sent_at` が記録され、`State.Sent` として即座に参照可能になります。
- `tehai` のキューは経由しないため、`Courier` が動いていなくても表示でき、重複配信も起きません。
- `outbox.inbox` などの既読管理 API で参照・更新します。

### 2. SMTP メール（`Destination.Email(address)`）

- 登録時は `hikyaku-email` キューにジョブが積まれ、`Courier.with_email(server, from)` を設定した `Courier` が送信します。
- 送信されるメールには以下のヘッダーが自動付与されます。
  - `From`: `with_email` で指定した `email.Address`
  - `To`: 検証・正規化済みのメールアドレス
  - `Subject`: `notice.title`
  - `Date`: `created_at` を UTC（`+0000`）で整形した日時
  - `Message-ID`: `<hikyaku-{created_at}-{delivery_id}@{from.domain}>`
  - `Auto-Submitted: auto-generated`
- 本文は `notice.body` のプレーンテキストです。

:::note[「送信済み」の意味と重複到達]
メールの `State.Sent` は「SMTP サーバーがメッセージを受理したこと」を表します。その後の宛先不明によるバウンスメールは検知しません。また、送信完了の直後にプロセスが停止した場合は再送されることがありますが、同じ配信に対して何度送っても同一の `Message-ID` が付与されます。
:::

### 3. 署名付き Webhook（`Destination.Webhook(name)`）

- 送り先には URL ではなく、`Courier.with_webhook(name, url, secret)` で登録した**論理名**（例: `"chat"`）を指定します。URL や秘密鍵は DB に保存されません。
- 登録時は `hikyaku-webhook` キューにジョブが積まれ、Standard Webhooks v1 の署名付き HTTP(S) POST で配信されます。
- 署名仕様と受信側の検証手順は [Webhook の署名と検証](../webhooks/) で詳しく解説します。

## アプリ内通知の一覧と既読管理

`Outbox` には、ログイン中の利用者ごとにアプリ内通知を扱う 4 つのメソッドがあります。

| メソッド | 返り値 | 動作 |
| --- | --- | --- |
| `outbox.inbox(user, before, limit)` | `Array[InboxItem]` | 利用者宛ての通知を新しい順（`id DESC`）に取得。`before` は先頭ページなら `None`、次ページは前の末尾 `id` を渡す（`limit` は 1〜1000）。 |
| `outbox.unread(user)` | `Int` | `read_at IS NULL` の未読件数を返す。 |
| `outbox.read(user, id)` | `Bool` | 指定 ID 1 件を既読にする。すでに既読なら最初の `read_at` を維持したまま `true` を返す。他人の通知や存在しない ID なら何も変更せず `false`。 |
| `outbox.read_through(user, id)` | `Int` | `id` 以下の未読通知をまとめて既読にし、更新された件数を返す。一覧表示後に新しく届いた通知（`id` より大きい通知）は未読のまま残る。 |

```shiki
import std.db
import hikyaku

async fn show_inbox(outbox: hikyaku.Outbox, current_user: String) -> Result[Unit, db.DbError] effects { Async, Clock, Database } {
  let unread = await outbox.unread(current_user)?
  let items = await outbox.inbox(current_user, None, 20)?

  // 画面に表示した一番新しい通知までを既読にする
  if let Some(newest) = items.first() {
    let _ = await outbox.read_through(current_user, newest.id)?
  }
  Ok(())
}
```

:::caution[認可チェックはサーバー側で行う]
`user` 引数には、必ずサーバー側で認証済みのログイン利用者 ID を渡してください。クライアントからのリクエストパラメータをそのまま渡すと、他の利用者の通知を閲覧・既読操作できてしまいます。
:::

## `Courier` の実行とプロセス分離

`Courier` は `Outbox` に登録されたメールと Webhook を実際に送信します。

```shiki
let courier = hikyaku.courier(outbox)
  .with_email(server, from)
  .with_webhook("chat", webhook_url, webhook_secret)?
  .timeout(30000)          // 1回の試行の上限（既定: 30秒）
  .backoff(5000, 3600000)  // 再試行の待機時間（既定: 5秒〜1時間）
```

### `run` と `drain` の使い分け

- **`courier.run(idle_ms)`**: 常駐ワーカー向け。送信対象がなければ `idle_ms` ミリ秒ごとにポーリングして動き続けます。既定のホストポリシーでは `timeout_ms` の制約上、指定できる `idle_ms` は最大 10 秒です。Web サーバーと同じプロセスで動かす場合は `Task.select` で並べます。
- **`courier.drain()`**: cron やワンショット実行向け。その時点で送信期限が来ているものを送り切ると、試行した合計回数（`Int`）を返して終了します。

### チャネルごとの並行実行とプロセス分離

- メールは `hikyaku-email`、Webhook は `hikyaku-webhook` という別々の `tehai` キューに入ります。
- `with_email` と `with_webhook` の両方を登録して `run` を呼ぶと、メール用ワーカーと Webhook 用ワーカーが `Task.select` で並行実行されるため、片方の宛先が遅くてももう片方をブロックしません（各キュー内は 1 件ずつ処理します）。
- `with_email` を登録しない `Courier` はメールキューに触れず、送信待ちのまま残します。そのため「メール専用プロセス」と「Webhook 専用プロセス」を分離してスケールさせることも可能です。
- どちらも登録せずに `run` を呼ぶと `Err(db.Query("expected a mail server or a webhook"))` になります。
- 複数台で同時に `Courier` を動かす場合は、サーバー間の時刻を NTP 等で合わせてください。

### 再試行とタイムアウトの既定値

- **最大試行回数**: `outbox.attempts(n)?` で設定（1〜1000、既定 `12` 回）。
- **1 回の試行タイムアウト**: `courier.timeout(ms)`（既定 `30000` ms = 30 秒）。SMTP 送信はホストポリシーの `timeout_ms`（既定 10 秒）でも打ち切られます。
- **指数バックオフ**: `courier.backoff(base_ms, max_ms)`（既定 `5000` ms〜`3600000` ms）。試行のたびに待機間隔が倍増し、上限 `max_ms` で頭打ちになります（内部の `tehai` によりジッターが加わります）。既定の 12 回を使い切るまでにおよそ 1〜2 時間半かかります。
