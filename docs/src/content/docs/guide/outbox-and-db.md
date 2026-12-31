---
title: アウトボックス・配信履歴と DB 運用
description: hikyaku_deliveries と tehai_jobs の構造、配信履歴・失敗管理・定期削除（purge）、SQLite / PostgreSQL のスキーマとホストポリシー、テスト実行方法を解説します。
---

Hikyaku は「トランザクションアウトボックスパターン」を採用しており、通知レコード（`hikyaku_deliveries`）とジョブキュー（`tehai_jobs`）を同じデータベース上で整合的に管理します。

## 状態モデルと `tehai_jobs` の連携

`hikyaku_deliveries` テーブル自体は `waiting` や `failed` といった状態列を持ちません。状態（`State`）は `sent_at` と `tehai_jobs` の `LEFT JOIN` から導出されるため、2 つのテーブルの状態が食い違うことがありません。

| `State` | 判定条件 | 説明 |
| --- | --- | --- |
| `State.Sent` | `d.sent_at IS NOT NULL` | 送信完了（アプリ内通知は登録直後からこの状態） |
| `State.Waiting` | `d.sent_at IS NULL` かつ `j.state IN ('ready', 'running')` | 送信待ち、またはワーカーが現在送信中 |
| `State.Failed` | 上記以外（`d.sent_at IS NULL` かつジョブが `failed` 等） | 最大試行回数を使い切った配信 |

送信成功時、`Courier` は 1 つのトランザクション内で `hikyaku_sent`（`sent_at` と `attempts` の記録）と `tehai.finish_in(tx, job)` を同時にコミットします。リースを失ったワーカーはどちらも更新できないため、完了記録の整合性が保たれます。

## 配信履歴の閲覧と失敗管理

`Outbox` は配信履歴の確認、失敗配信の再送・破棄、古い履歴の削除メソッドを提供します。

| メソッド | 説明 |
| --- | --- |
| `outbox.history(before, limit)` | 全配信履歴を新しい順（`id DESC`）に取得 |
| `outbox.history_about(key, before, limit)` | `.about(key)` を付けたお知らせの履歴を新しい順に取得 |
| `outbox.failures(before, limit)` | 試行回数を使い切った失敗配信を新しい順に取得 |
| `outbox.retry(id)` | 失敗した配信をもう一度最初から再試行キューに戻す（失敗状態でなければ `false`） |
| `outbox.discard(id)` | 失敗した配信と対応する `tehai` ジョブを削除する（送信済み・待機中なら `false`） |
| `outbox.purge(age_ms)` | 送信完了から `age_ms` ミリ秒を過ぎた配信と対応ジョブを削除し、削除件数を返す |

### ページネーションの仕組み

`history`・`history_about`・`failures`・`inbox` はすべてカーソル方式です。

- 最初のページは `before` に `None` を渡します（内部で `9223372036854775807` として評価されます）。
- 続きを取得するときは、前のページの最後の要素の `id` を `Some(last.id)` として渡します。
- `limit` は `1`〜`1000` の範囲で指定します。範囲外は `Err(db.Query(...))` になります。

### 失敗した配信の再送と破棄

```shiki
import std.db
import hikyaku

async fn retry_all_failures(outbox: hikyaku.Outbox) -> Result[Unit, db.DbError] effects { Async, Clock, Database } {
  let failed = await outbox.failures(None, 100)?
  for item in failed {
    // 失敗理由を確認したうえで再送する
    let _ = await outbox.retry(item.id)?
  }
  Ok(())
}
```

待機中（`State.Waiting`）や送信済み（`State.Sent`）の配信に対して `retry` や `discard` を呼んでも何も変更せず `Ok(false)` を返します。

### 古い履歴の定期削除（`purge`）

配信履歴は自動では削除されません。日次バッチなどで `outbox.purge(age_ms)` を定期的に呼び出してください。

```shiki
// 送信から 30 日以上経過した履歴を削除する
let removed = await outbox.purge(30 * 24 * 60 * 60 * 1000)?
```

`purge(age_ms)` の削除対象には以下の保護ルールがあります。

- **削除されるもの**: `sent_at < now - age_ms` のメール・Webhook 配信、および `sent_at < now - age_ms` かつ `read_at < now - age_ms` の既読アプリ内通知。同時に `hikyaku-email` と `hikyaku-webhook` の `tehai` 完了済みジョブも `age_ms` でパージされます。
- **残るもの**: **未読のアプリ内通知**（`read_at IS NULL`）、**送信待ちの配信**、**失敗した配信**。

## SQLite / PostgreSQL スキーマ

`hikyaku.sqlite_schema()` および `hikyaku.postgres_schema()` は、`tehai_jobs` の定義に続けて `hikyaku_deliveries` テーブルと 4 つのインデックスを作成します。

```sql
-- 主キーは SQLite: INTEGER PRIMARY KEY AUTOINCREMENT
--         PostgreSQL: BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY
CREATE TABLE hikyaku_deliveries(
  id ...,
  job_id BIGINT UNIQUE,
  channel TEXT NOT NULL CHECK (channel IN ('inbox', 'email', 'webhook')),
  address TEXT NOT NULL,
  kind TEXT NOT NULL,
  about TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  data TEXT,
  attempts BIGINT NOT NULL,
  created_at BIGINT NOT NULL,
  sent_at BIGINT,
  read_at BIGINT
);
CREATE INDEX hikyaku_about ON hikyaku_deliveries(about, id);
CREATE INDEX hikyaku_inbox ON hikyaku_deliveries(address, id) WHERE channel = 'inbox';
CREATE INDEX hikyaku_unread ON hikyaku_deliveries(address, id) WHERE channel = 'inbox' AND read_at IS NULL;
CREATE INDEX hikyaku_unsent ON hikyaku_deliveries(id) WHERE sent_at IS NULL;
```

### 名前付き SQL（`sqlite_statements` / `postgres_statements`）

どちらも `tehai` の 10 本と Hikyaku 独自の 13 本（計 23 本）の名前付き SQL を返します。プレースホルダは SQLite が `?1`, `?2`, ...、PostgreSQL が `$1`, `$2`, ... であり、PostgreSQL 版の `tehai_take` には `FOR UPDATE SKIP LOCKED` が含まれます。

Hikyaku 独自の 13 ステートメントは以下の通りです。

- `hikyaku_add` / `hikyaku_load` / `hikyaku_sent`
- `hikyaku_history` / `hikyaku_history_about` / `hikyaku_failures`
- `hikyaku_job` / `hikyaku_discard` / `hikyaku_purge`
- `hikyaku_inbox` / `hikyaku_unread` / `hikyaku_read` / `hikyaku_read_through`

## ホストポリシーの設定

データベース設定に加えて、時刻取得（`clock`）と外部接続（`dns` / `network` / `tls` / `smtp`）をホストポリシーで許可します。SMTP の認証情報はアプリコードに渡さず、ポリシーの `username_env` / `password_env` に環境変数名を指定します。

```json
{
  "clock": true,
  "dns": ["chat.example.com"],
  "network": ["192.0.2.25:587", "203.0.113.7:443"],
  "tls": [{ "name": "chat.example.com", "address": "203.0.113.7:443" }],
  "smtp": [{
    "address": "192.0.2.25:587",
    "name": "smtp.example.com",
    "security": "starttls",
    "username_env": "SMTP_USER",
    "password_env": "SMTP_PASSWORD",
    "senders": ["desk@example.com"]
  }]
}
```

:::caution[Shiki 0.14.1 における接続ポリシーとネイティブ版の制約]
- **IP アドレス固定の制約**: Shiki 0.14.1 のポリシーはホスト名だけでは外部接続を許可できません。IP アドレスが動的に変わる外部サービスへ配信するには、固定 IP を持つ中継サーバーを経由してください（[shiki-lang #1127](https://github.com/ks250206/shiki-lang/issues/1127)）。
- **SMTP タイムアウト**: SMTP 送信は `Courier.timeout` に加えて、ホストポリシーの `timeout_ms`（既定 10 秒）でも打ち切られます。
- **SQLite + Native AOT**: Shiki 0.14.1 のネイティブ実行ファイルで SQLite を使うと最初の DB アクセスで終了する既知の制約があります（[shiki-lang #1064](https://github.com/ks250206/shiki-lang/issues/1064)）。ネイティブビルドで運用する場合は PostgreSQL を使用してください。
:::

## テストと検証の実行

リポジトリには単体テストと実 DB・ローカル受信サーバーを使った配信テストが用意されています。

```sh
# フォーマット・型検査・リント・単体テスト（Webhook 署名検証、URL/鍵検証、SQL 整合性）
scripts/check.sh

# SQLite（インタプリタ）での総合配信テスト
scripts/check-delivery.sh sqlite

# PostgreSQL（インタプリタ / ネイティブ）での総合配信テスト
HIKYAKU_PG_PASSWORD=... scripts/check-delivery.sh postgres
HIKYAKU_PG_PASSWORD=... scripts/check-delivery.sh postgres native
```

PostgreSQL のテストには `psql` と `127.0.0.1:5432` で稼働するサーバーが必要です。ロール名 `hikyaku` と空のデータベース `hikyaku` を使用し、テスト実行後に作成されたテーブルはそのまま残ります。

なお、同梱の検証スクリプトでは次の項目は対象外です。

- 実際の外部メールサービスへの送信（テスト用サーバーは暗号化・認証なし）
- PostgreSQL への TLS 接続
- SQLite を使うネイティブ版実行ファイル（上記 shiki-lang #1064 のため）
