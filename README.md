# hikyaku（飛脚）

[Shiki](https://github.com/ks250206/shiki-lang) Edition 2026 向けの通知ライブラリです。1つのお知らせを、アプリ内通知、メール、Webhook にまとめて送ります。

- 業務データの更新と同じトランザクションで登録するので、お知らせだけが漏れたり残ったりしません。
- 送信に失敗すると、間隔を延ばしながら再試行します。サーバーを再起動しても続きから送ります。
- 送り先ごとの配信履歴、アプリ内通知の一覧と既読を、SQLite または PostgreSQL に保存します。
- Webhook には [Standard Webhooks](https://www.standardwebhooks.com/) の署名を付けます。

送信待ちの管理には、ジョブキューの [tehai](https://github.com/ks250206/tehai) を使います。

## 同じお知らせが2回届くことがあります

送信の直後にサーバーが止まると、届いたことを記録できず、次の起動後に送り直します。受信側で重複を見分けられるように、何度送っても同じ番号を付けます。

| 送り先 | 番号 |
| --- | --- |
| メール | `Message-ID` ヘッダー |
| Webhook | `webhook-id` ヘッダー |

アプリ内通知は登録と同時に表示できる状態になり、重複しません。

## サンプルを試す

[Shiki CLI 0.14.1](https://github.com/ks250206/shiki-lang/releases/tag/v0.14.1)、Bash、`sqlite3` CLI、OpenSSL、Python 3 を使います。

```sh
git clone https://github.com/ks250206/hikyaku.git
cd hikyaku
scripts/check-delivery.sh sqlite
```

[問い合わせ窓口のサンプル](examples/desk/src/main.shiki)から、手元で起動したメールサーバーと Webhook の受信側へ送ります。外部には何も送りません。受信側が一度断った後の再試行と、失敗が続いた後の再送も確認します。数分かかります。

## 導入

アプリと同じ親ディレクトリにこのリポジトリを置き、アプリ側で実行します。

```sh
shiki add hikyaku --path ../hikyaku
```

DB には次の2つを用意します。[サンプルの setup](examples/desk/src/setup.shiki) は、両方をまとめて出力する例です。

| 用意するもの | SQLite | PostgreSQL |
| --- | --- | --- |
| テーブル定義。マイグレーションに加えます | `sqlite_schema()` | `postgres_schema()` |
| 名前付き SQL。ポリシーの `statements` に加えます | `sqlite_statements()` | `postgres_statements()` |

どちらにも tehai の分が含まれます。アプリで tehai をすでに使っている場合は、`tehai_jobs` の定義と `tehai_` で始まる SQL を重ねて追加しないでください。

## お知らせを登録する

```shiki
let outbox = hikyaku.outbox("app")?
let notice = hikyaku.notice("ticket.answered", "お問い合わせに回答しました", text)
  .about("ticket-12")

let tx = db.check(await Db.begin("app"))?
let _ = db.check(await Db.execute_in(tx, "ticket_answer", (12, text)))?
let ids = await outbox.send_in(tx, notice, [
  hikyaku.Destination.Inbox("hana"),
  hikyaku.Destination.Email("hana@example.com"),
  hikyaku.Destination.Webhook("chat"),
])?
db.check(await Db.commit(tx))?
```

`"app"` はポリシーに書いた DB の名前です。トランザクションが不要なら `outbox.send(notice, to)` を使います。

| 指定 | 意味 |
| --- | --- |
| `notice(kind, title, body)` | 種類、件名、本文。種類は `ticket.answered` のように、プログラムが見分けるための名前です |
| `.about(key)` | 何についてのお知らせか。`history_about` で探せます |
| `.with_data(json)` | プログラム向けの JSON。Webhook の `data` とアプリ内通知の `data` に入ります |
| `outbox.attempts(n)?` | 送り先ごとの最大の試行回数（1〜1000、既定は12回） |

形の正しくないメールアドレス、件名の改行、壊れた JSON は、登録時に `Err` になります。送り先のどれかが正しくなければ、何も登録しません。

## 送信する

```shiki
let server = email.smtp_server("smtp.example.com", "192.0.2.25:587")
let from = email.address("サポート窓口", "desk@example.com")?
let courier = hikyaku.courier(outbox)
  .with_email(server, from)
  .with_webhook("chat", "https://chat.example.com/hooks/desk", secret)?
(await courier.run(1000)).map_err(db.describe)?
```

- `run(idle_ms)` は動き続け、送るものがなければ `idle_ms` ごとに確認します。既定のポリシーで指定できるのは10秒までです。HTTP サーバーと同じプロセスで動かすなら、`Task.select` で並べます。
- cron などから起動する場合は `drain()` を使います。その時点で送れるものを送り終えると、試行した回数を返して終了します。
- `run` はメールと Webhook を並行して送るので、片方が遅くても、もう片方は待ちません。それぞれの中では1件ずつ送ります。
- `with_email` を付けなければメールは送らず、送信待ちのまま残します。メール用と Webhook 用のプロセスを分けることもできます。
- 1回の試行は30秒で打ち切り、5秒から1時間まで間隔を延ばしながら再試行します。`.timeout(ms)` と `.backoff(base_ms, max_ms)` で変更できます。既定の12回を使い切るまでに、およそ1〜2時間半かかります。
- 複数のサーバーで動かす場合は、時計を合わせてください。

## 配信履歴を見る

| 関数 | 内容 |
| --- | --- |
| `outbox.history(before, limit)` | 新しい順の配信履歴。送り先、状態、試行回数、最後のエラーを含みます |
| `outbox.history_about(key, before, limit)` | `.about(key)` を付けたお知らせの履歴 |
| `outbox.failures(before, limit)` | 試行回数を使い切った配信 |
| `outbox.retry(id)` | 失敗した配信を、もう一度最初から試す |
| `outbox.discard(id)` | 失敗した配信を削除する |
| `outbox.purge(age_ms)` | 送信から `age_ms` を過ぎた配信を削除する。未読のアプリ内通知と、失敗した配信は残ります |

`before` は、最初のページでは `None`、続きを取るときは前のページの最後の `id` です。配信履歴は自動では消えないので、`purge` を定期的に呼んでください。

メールの「送信済み」は、SMTP サーバーが受け取ったことを表します。その後に宛先不明で戻ってきたメールは分かりません。

## アプリ内通知を表示する

| 関数 | 内容 |
| --- | --- |
| `outbox.inbox(user, before, limit)` | 利用者宛ての通知を新しい順に取得 |
| `outbox.unread(user)` | 未読の件数 |
| `outbox.read(user, id)` | 1件を既読にする。ほかの利用者の通知なら `false` を返し、何も変えません |
| `outbox.read_through(user, id)` | 表示中の一番新しい `id` までを既読にする。その後に届いた通知は未読のままです |

`user` には、ログイン中の利用者の ID をサーバー側で渡してください。リクエストの値をそのまま渡すと、他人の通知を読めてしまいます。

## Webhook

本文は次の形の JSON です。`with_data` を付けなければ、`data` には `title` と `body` が入ります。

```json
{ "type": "ticket.answered", "timestamp": "2026-12-30T01:23:45.678Z", "data": { "id": 12 } }
```

- 秘密鍵は24〜64バイトの乱数を Base64 にしたもので、`whsec_` を付けても付けなくても使えます。`openssl rand -base64 32` で作れます。DB には保存しません。
- 200番台以外の応答は失敗として再試行します。リダイレクトには従いません。
- 送り先の URL はアプリの設定として渡します。利用者が入力した URL をそのまま使わないでください。社内のサーバーなどへ送らされるおそれがあります。

受け取る側も Shiki なら、`verify` で署名を確認できます。本文は、受け取った文字列をそのまま渡します。5分より古いリクエストは `false` になります。

```shiki
let trusted = hikyaku.verify(secret, req.headers, body, await Clock.now_millis()?)?
```

## 接続の設定

DB のほかに、時計と接続先の許可が必要です。SMTP の資格情報はポリシーで環境変数の名前を指定し、アプリには渡しません。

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

- **Shiki 0.14.1 のポリシーは、ホスト名だけでは外部への接続を許可できません。** IP アドレスが変わるサービスへ送るには、固定の IP アドレスを持つ中継サーバーが必要です（[shiki-lang #1127](https://github.com/ks250206/shiki-lang/issues/1127)）。
- SMTP の送信は、ポリシーの `timeout_ms`（既定10秒）でも打ち切られます。
- 最後のエラーは DB に保存されます。Webhook のエラーには登録名と応答コードだけが入り、URL や秘密鍵は入りません。

## 対象外

- スマートフォンへのプッシュ通知、SMS
- 利用者ごとの受信設定と、配信停止
- HTML メールと添付ファイル。必要なら tehai と `std.email` を直接使ってください
- Webhook の送り先を DB で管理する機能

## 開発

```sh
scripts/check.sh
scripts/check-delivery.sh sqlite
HIKYAKU_PG_PASSWORD=... scripts/check-delivery.sh postgres
HIKYAKU_PG_PASSWORD=... scripts/check-delivery.sh postgres native
```

PostgreSQL の検査には `psql` と、`127.0.0.1:5432` で動くサーバーが必要です。名前が `hikyaku` のロールと空のデータベースを使い、作成したテーブルは残ります。

次のものは検査していません。

- 実際のメールサービスへの送信。検査用のサーバーは暗号化と認証を行いません
- PostgreSQL への TLS 接続
- SQLite を使うネイティブ版。Shiki 0.14.1 では最初の DB アクセスで落ちます（[shiki-lang #1064](https://github.com/ks250206/shiki-lang/issues/1064)）

## ライセンス

[MIT](LICENSE)
