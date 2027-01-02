---
title: 導入と最小構成
description: Hikyaku の導入手順、tehai 依存リビジョン、DB スキーマとホストポリシーの設定、最初の通知送信までを解説します。
---

Hikyaku（飛脚）は、Shiki Edition 2026 向けのマルチチャネル通知ライブラリです。1 つのお知らせ（`Notice`）をアプリ内通知、SMTP メール、Standard Webhooks 署名付き Webhook へまとめて登録・配信し、送り先ごとの配信履歴と既読状態を SQLite または PostgreSQL に保存します。

## 動作環境と依存関係

- **Shiki CLI**: `0.15.2`（Edition `2026`）
- **データベース**: SQLite または PostgreSQL
- **内部依存**: 永続ジョブキュー [Tehai](https://ks250206.github.io/tehai/)（`0.1.0`）

`hikyaku` 本体の `shiki.toml` では、以下のように `tehai` の特定リビジョンに依存しています。

```toml
[package]
name = "hikyaku"
version = "0.1.0"
edition = "2026"
license = "MIT"

[dependencies]
tehai = { git = "https://github.com/ks250206/tehai", rev = "ab002e5539641066f3dbfe5806f7714a58c070f4" }
```

アプリから Hikyaku を使う場合は、アプリと同じ親ディレクトリに `hikyaku` リポジトリを配置し、`shiki add` で追加します。

```sh
shiki add hikyaku --path ../hikyaku
```

アプリ側の `shiki.toml` には次のように記述されます。

```toml
[dependencies]
hikyaku = { path = "../hikyaku" }
```

## データベースとポリシーの準備

Hikyaku は SQLite と PostgreSQL の両方に対応しており、テーブル定義と `std.db` 用の名前付き SQL を関数として提供しています。

| 用意するもの | SQLite | PostgreSQL |
| --- | --- | --- |
| テーブル・インデックス定義（マイグレーションに追加） | `hikyaku.sqlite_schema()` | `hikyaku.postgres_schema()` |
| 名前付き SQL（ホストポリシーの `statements` に追加） | `hikyaku.sqlite_statements()` | `hikyaku.postgres_statements()` |

:::caution[Tehai を併用している場合]
`sqlite_schema()` / `postgres_schema()` と `sqlite_statements()` / `postgres_statements()` には、内部で利用する `tehai` のテーブル定義（`tehai_jobs`）および `tehai_` で始まる名前付き SQL がすでに含まれています。アプリで `tehai` をすでに導入している場合は、`tehai_jobs` の定義と `tehai_` 系の名前付き SQL を重複して追加しないでください。
:::

### スキーマとポリシー設定を生成する例

リポジトリ同梱の [`examples/desk/src/setup.shiki`](https://github.com/ks250206/hikyaku/blob/main/examples/desk/src/setup.shiki) のように、アプリ自身のステートメントと Hikyaku のステートメントを結合してポリシー JSON とマイグレーション SQL を出力できます。

```shiki
import std.serde
import hikyaku

pub fn build_setup(postgres: Bool) -> String {
  let mark = if postgres { "$" } else { "?" }
  let mut statements = if postgres {
    hikyaku.postgres_statements()
  } else {
    hikyaku.sqlite_statements()
  }
  statements = statements.push((
    "ticket_answer",
    "UPDATE tickets SET answer = " + mark + "2 WHERE id = " + mark + "1 RETURNING id, asker, mail",
  ))

  let mut entries: Array[(String, serde.Value)] = []
  for (name, sql) in statements {
    entries = entries.push((name, serde.Text(sql)))
  }

  let target = [
    ("driver", serde.Text("sqlite")),
    ("path", serde.Text("app.sqlite3")),
    ("read_only", serde.Bool(false)),
  ]
  let grant = serde.Object(target.push(("statements", serde.Object(entries))))
  let policy = serde.stringify_json(serde.Object([("databases", serde.Object([("app", grant)]))]))
  let schema = if postgres { hikyaku.postgres_schema() } else { hikyaku.sqlite_schema() }
  policy + "\n" + schema
}
```

DB 権限に加えて、ホストポリシーには時計（`clock`）と、メール・Webhook 送信時の接続先（`dns` / `network` / `tls` / `smtp`）を許可する必要があります。詳しくは [アウトボックス・配信履歴と DB 運用](../outbox-and-db/) を参照してください。

## 最初の通知を送る

Hikyaku の利用は大きく **「お知らせの登録（`Outbox`）」** と **「待機中レコードの送信（`Courier`）」** の 2 段階に分かれます。

### 1. お知らせを登録する

`hikyaku.outbox("app")` でホストポリシー上の DB 名を指定して `Outbox` を作り、`notice(...)` と送り先の配列を渡します。業務データの更新と同じトランザクションに含める場合は `send_in(tx, notice, to)`、単体で登録する場合は `send(notice, to)` を使います。

```shiki
import std.db
import hikyaku

async fn notify_answer(id: Int, text: String) -> Result[Array[Int], db.DbError] effects { Async, Clock, Database } {
  let outbox = hikyaku.outbox("app").map_err(db.Query)?
  let notice = hikyaku.notice("ticket.answered", "お問い合わせに回答しました", text)
    .about("ticket-" + id.to_string())

  let tx = db.check(await Db.begin("app"))?
  errdefer {
    let _ = await Db.rollback(tx)
  }
  let _ = db.check(await Db.execute_in(tx, "ticket_answer", (id, text)))?
  let ids = await outbox.send_in(tx, notice, [
    hikyaku.Destination.Inbox("hana"),
    hikyaku.Destination.Email("hana@example.com"),
    hikyaku.Destination.Webhook("chat"),
  ])?
  db.check(await Db.commit(tx))?
  Ok(ids)
}
```

この時点で次が行われます。

- `Destination.Inbox("hana")` はコミットと同時に送信済み（`State.Sent`）となり、すぐにアプリ内通知として表示できます。
- `Destination.Email(...)` と `Destination.Webhook(...)` は `hikyaku_deliveries` に未送信として記録され、同時に `tehai` のキュー（`hikyaku-email` / `hikyaku-webhook`）へジョブが積まれます。
- トランザクションがロールバックされれば、業務データも通知も一切残りません。

### 2. Courier で送信する

キューに積まれたメールと Webhook は `Courier` で送信します。常駐プロセスなら `run(idle_ms)`、cron や定期バッチなら `drain()` を使います。

```shiki
import std.db
import std.email
import hikyaku

async fn run_courier(secret: String) -> Result[Unit, String] effects { Async, Clock, Database, Network } {
  let outbox = hikyaku.outbox("app")?
  let server = email.smtp_server("smtp.example.com", "192.0.2.25:587")
  let from = email.address("サポート窓口", "desk@example.com")?

  let courier = hikyaku.courier(outbox)
    .with_email(server, from)
    .with_webhook("chat", "https://chat.example.com/hooks/desk", secret)?

  // 送るものがなければ 1000ms ごとに確認しながら常駐送信する
  (await courier.run(1000)).map_err(db.describe)
}
```

## サンプルを手元で試す

リポジトリには問い合わせ窓口を模したサンプル（`examples/desk`）と検証スクリプトが付属しています。Shiki CLI 0.15.2、Bash、`sqlite3` CLI、OpenSSL、Python 3 があれば、外部へ一切通信せずにメール・Webhook の送信・再試行・失敗後の再送まで一通り確認できます。

```sh
git clone https://github.com/ks250206/hikyaku.git
cd hikyaku
scripts/check.sh
scripts/check-delivery.sh sqlite
```

`scripts/check-delivery.sh` はループバック上に使い捨ての SMTP サーバーと HTTP / HTTPS Webhook 受信サーバーを起動し、初回拒否からの自動再試行、上限到達による失敗化、`retry` による再送、署名検証までを数分で自動検証します。

## 対象外としている機能

Hikyaku はサーバーサイドの業務通知に必要な核となる機能に絞って設計されています。以下は対象外です。

- スマートフォンへのプッシュ通知、SMS
- 利用者ごとの受信設定や配信停止管理
- HTML メールおよび添付ファイル（必要な場合は `tehai` と `std.email` を直接組み合わせて実装してください）
- Webhook の送り先 URL や秘密鍵を DB で動的に管理する機能
