"""Check what receiver.py recorded during check-delivery.sh."""
import json
from pathlib import Path
import sys

records = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
mails = [r for r in records if r["channel"] == "email"]
hooks = [r for r in records if r["channel"] == "webhook"]

# Every attempt for one delivery has the same id, and only one is accepted.
for group in (mails, hooks):
    for name in {r["id"] for r in group}:
        assert sum(r["ok"] for r in group if r["id"] == name) == 1, name
assert not mails[0]["ok"] and not hooks[0]["ok"]

# One mail is left over from the scenarios.
assert sorted(r["to"] for r in mails if r["ok"]) == [["ann@example.com"], ["hana@example.com"], ["naoto@example.com"]]
assert len(mails) == 3 + 1 + 3 and len(hooks) == 2 + 1 + 3
hana = next(r for r in mails if r["ok"] and r["to"] == ["hana@example.com"])
assert hana["from"] == "desk@example.com" and hana["header_from"] == "サポート窓口 <desk@example.com>"
assert hana["subject"] == "お問い合わせに回答しました"
assert hana["body"] == "再起動すると直ります。\n.先頭の点も届きます。"
assert hana["id"].endswith("@example.com>") and hana["date"].endswith("+0000")

assert all(r["signed"] and r["recent"] and r["type"].startswith("application/json") for r in hooks)
assert [r["secure"] for r in hooks] == [True, True, False, False, False, False]
assert [r["path"] for r in hooks] == ["/hook?team=1"] * 2 + ["/hook"] * 4
event = hooks[1]["event"]
assert list(event) == ["type", "timestamp", "data"] and event["type"] == "ticket.answered"
assert event["data"] == {"id": 1, "asker": "hana", "mail": "hana@example.com"}
assert hooks[0]["event"] == event
print("retries, ids, signatures and contents OK")
