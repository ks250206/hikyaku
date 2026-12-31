---
title: Webhook の署名と検証
description: Standard Webhooks v1 署名の仕様、送信ヘッダーと JSON ペイロード形式、hikyaku.verify による受信側検証、セキュリティ上の注意点を解説します。
---

Hikyaku の Webhook 配信は [Standard Webhooks](https://www.standardwebhooks.com/) 仕様（対称鍵 HMAC-SHA256、`v1`）に準拠しています。送信時の自動署名に加えて、Shiki で受信側を実装するときに使える `hikyaku.sign` / `hikyaku.verify` を提供しています。

## 送信される HTTP リクエスト

`Courier` は登録されたエンドポイントへ `POST` リクエストを送信します。

### HTTP ヘッダー

| ヘッダー | 値 |
| --- | --- |
| `Content-Type` | `application/json` |
| `webhook-id` | `msg_{created_at}-{delivery_id}`（同じ配信の再試行でも常に同一） |
| `webhook-timestamp` | 送信試行時の Unix 秒（整数文字列） |
| `webhook-signature` | `v1,<Base64(HMAC-SHA256(key, "{id}.{timestamp}.{body}"))>` |

### JSON ペイロード

本文は以下の 3 フィールドを持つ JSON オブジェクトです。`timestamp` は通知が登録された `created_at` の UTC（ミリ秒精度）です。

```json
{
  "type": "ticket.answered",
  "timestamp": "2026-12-30T01:23:45.678Z",
  "data": { "id": 12, "asker": "hana", "mail": "hana@example.com" }
}
```

- `Notice.with_data(json)` を指定した場合、その JSON をパースした値が `data` に入ります。
- `with_data` を指定しなかった場合、`data` には自動で `{ "title": notice.title, "body": notice.body }` が入ります。

### 応答の扱いとリダイレクト禁止

- **成功条件**: HTTP ステータスコードが `200`〜`299` のときだけ成功とみなします。
- **リダイレクト非追従**: `301` / `302` / `307` などの 3xx 応答には従わず、失敗として再試行します。
- **レスポンス本文の破棄**: 受信側の応答ステータスだけを確認し、レスポンスストリームは直ちに破棄（`web.abort_stream`）します。大きな応答本文が返されてもメモリを圧迫しません。
- **エラー記録**: 200 番台以外の応答時は `the webhook <name> answered <status>` のみが `last_error` に記録されます。URL や秘密鍵は DB に保存されません。

## 秘密鍵の形式と URL 制約

`Courier.with_webhook(name, url, secret)` および `hikyaku.sign` / `hikyaku.verify` で使う秘密鍵には以下のルールがあります。

- **秘密鍵**: **24〜64 バイトの乱数を Base64 エンコードした文字列**。先頭に `whsec_` が付いていても付いていなくても受理されます。
- **生成方法**: OpenSSL で次のように生成できます。

```sh
echo "whsec_$(openssl rand -base64 32)"
```

- **URL の制約**:
  - スキームは `http` または `https` のみ許可されます（`ftp://` などは拒否）。
  - ホストが空の URL、認証情報を含む URL（`https://user:pass@...`）、フラグメント（`#...`）を含む URL は拒否されます。
  - クエリ文字列（例: `https://example.com/hook?team=1`）はそのまま保持されます。
  - 同じ `Courier` に同じ `name` の Webhook を二重登録するとエラーになります。

:::caution[SSRF 対策：URL はアプリの設定から渡す]
Webhook の送り先 URL は必ずアプリ側の設定や環境変数として渡してください。利用者が入力した任意の URL をそのまま `with_webhook` に渡すと、社内ネットワークやメタデータエンドポイントへリクエストを送らされる（SSRF）おそれがあります。秘密鍵も DB には保存せず環境変数などで管理してください。
:::

## 署名の計算仕様

Standard Webhooks v1 の署名対象文字列は次の連結です（UTF-8 バイト列）。

```text
{webhook-id}.{webhook-timestamp}.{raw_body}
```

これを秘密鍵（`whsec_` を除いて Base64 デコードした 24〜64 バイト）で HMAC-SHA256 計算し、ダイジェストを Base64 エンコードして先頭に `v1,` を付けます。`hikyaku.sign` を使うと直接生成できます。

```shiki
import hikyaku

let sig = hikyaku.sign(
  "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw",
  "msg_p5jXN8AQM9LWM0D4loKWxJek",
  1614265330,
  "{\"test\": 2432232314}",
)?
// => "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
```

## 受信側の実装例（`hikyaku.verify`）

受信側も Shiki で書く場合は `hikyaku.verify(secret, headers, body, now_ms)` を呼び出すだけで署名とタイムスタンプを検証できます。

```shiki
import std.http
import hikyaku

async fn handle_webhook(
  secret: String,
  req: http.Request,
  raw_body: String,
) -> Result[http.Response, String] effects { Async, Clock } {
  let now_ms = await Clock.now_millis()?
  let trusted = hikyaku.verify(secret, req.headers, raw_body, now_ms)?
  if !trusted {
    return Ok(http.response(401).with_text("invalid webhook signature"))
  }

  // 重複排除が必要なら webhook-id ヘッダーをキーに処理済みチェックを行う
  let event_id = http.header(req.headers, "webhook-id").unwrap_or("")
  process_event(event_id, raw_body)

  Ok(http.response(200).with_text("ok"))
}
```

### `verify` の検証動作

1. **秘密鍵の検証**: `secret` 自体が不正（Base64 でない、または 24〜64 バイトの範囲外）なら `Err` を返します。
2. **ヘッダーの存在確認**: `webhook-id`・`webhook-timestamp`・`webhook-signature` を大文字・小文字を区別せず探索します。いずれかが欠けているか、タイムスタンプが整数でない場合は `Ok(false)` を返します。
3. **リプレイ攻撃の防止（±5 分）**: `webhook-timestamp` が `now_ms / 1000` から **前後 300 秒（5 分）を超えている場合** は `Ok(false)` を返します（ちょうど 300 秒差は受理されます）。
4. **複数署名と鍵ローテーション対応**: `webhook-signature` を空白（`" "`）で分割し、`v1,` で始まり 32 バイトの Base64 タグを持つ項目のうち **1 つでも** `crypto.hmac_sha256_verify` で一致すれば `Ok(true)` を返します。`v2,` など未対応バージョンや不正な要素は無視されます。
5. **生の本文を渡す**: `body` には JSON パース・再整形する前の、受信したそのままの文字列を渡してください。空白 1 文字でも異なると検証は `false` になります。

### 他言語での受信検証

Hikyaku は標準の Standard Webhooks v1 形式を送るため、受信側が Shiki 以外の言語（Python / TypeScript / Go など）であっても、Standard Webhooks の公式ライブラリや通常の HMAC-SHA256 実装でそのまま検証できます。

```python
import base64, hashlib, hmac

key = base64.b64decode(secret.removeprefix("whsec_"))
msg = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + raw_body
expected = "v1," + base64.b64encode(hmac.new(key, msg, hashlib.sha256).digest()).decode()
is_valid = any(hmac.compare_digest(expected, item) for item in headers["webhook-signature"].split(" "))
```
