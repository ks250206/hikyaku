#!/usr/bin/env bash
# Send through a local mail server and webhook receiver.
# For postgres, provide an empty database matching files() in
# examples/desk/src/setup.shiki and HIKYAKU_PG_PASSWORD.
# Pass native as the second argument to test a native executable.
set -euo pipefail
cd "$(dirname "$0")/.."
dialect=${1:-sqlite}
mode=${2:-interpreter}
app=examples/desk
tmp=$(mktemp -d)
receiver=
trap 'if [[ -n $receiver ]]; then kill "$receiver" 2>/dev/null || true; wait "$receiver" 2>/dev/null || true; fi; rm -rf "$tmp"' EXIT
case $dialect in
  sqlite) sql() { sqlite3 -batch -bail -init /dev/null "$tmp/app.sqlite3" "$1"; } ;;
  postgres)
    export PGPASSWORD=${HIKYAKU_PG_PASSWORD:?set the password of the hikyaku role}
    sql() { psql -X -q -A -t -v ON_ERROR_STOP=1 -h 127.0.0.1 -U hikyaku -d hikyaku -c "$1"; }
    ;;
  *) echo "usage: $0 [sqlite|postgres] [interpreter|native]" >&2; exit 2 ;;
esac
setup=$(shiki run "$app" --locked -- setup "$dialect")
printf '%s\n' "${setup%%$'\n'*}" >"$tmp/database.json"
# Fails without changes when the tables already exist.
sql "${setup#*$'\n'}"

openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj /CN=hikyaku-check \
  -addext subjectAltName=DNS:localhost -addext basicConstraints=critical,CA:FALSE \
  -keyout "$tmp/key.pem" -out "$tmp/cert.pem" 2>"$tmp/openssl.log"
python3 scripts/receiver.py "$tmp" >"$tmp/receiver.log" 2>&1 &
receiver=$!
for _ in $(seq 50); do
  if grep -q ready "$tmp/receiver.log"; then break; fi
  kill -0 "$receiver" || { cat "$tmp/receiver.log"; exit 1; }
  sleep 0.1
done
# shellcheck source=/dev/null
source "$tmp/env"

shiki check "$app" --locked --policy "$tmp/policy.json"
case $mode in
  interpreter) run() { shiki run "$app" --locked --policy "$tmp/policy.json" -- "$@"; } ;;
  native)
    shiki build "$app" --locked --target native -o "$tmp/desk"
    run() { "$tmp/desk" --policy "$tmp/policy.json" -- "$@"; }
    ;;
  *) echo "usage: $0 [sqlite|postgres] [interpreter|native]" >&2; exit 2 ;;
esac
history() { run history | grep "$1" | cut -f 3-; }
expect() {
  if [[ $2 != "$3" ]]; then
    printf '%s: %s\nexpected:\n%s\nactual:\n%s\n' "$dialect" "$1" "$2" "$3" >&2
    exit 1
  fi
}

run verify

# The first mail and the first webhook are refused once.
echo once >"$tmp/mode"
export DESK_WEBHOOK_URL=$secure
run answer 1 $'再起動すると直ります。\n.先頭の点も届きます。'
expect 'before sending' $'webhook\twaiting\t0\t-\nemail\twaiting\t0\t-\ninbox\tsent\t0\t-' "$(history ticket-1)"
run run 4000
expect 'after sending' $'webhook\tsent\t2\t-\nemail\tsent\t1\t-\ninbox\tsent\t0\t-' "$(history ticket-1)"

# Nobody answers with success until the attempts are used up.
echo refuse >"$tmp/mode"
export DESK_WEBHOOK_URL=$plain
run answer 2
run run 5000
expect 'failed deliveries' $'webhook\tfailed\t3\tthe webhook chat answered 307\nemail\tfailed\t3' "$(history ticket-2 | grep failed | cut -c 1-54 | sed 's/^\(email\tfailed\t3\).*/\1/')"
run history | grep ticket-2
echo ok >"$tmp/mode"
run retry
expect 'attempts of drain' 2 "$(run drain)"
expect 'after the retry' $'webhook\tsent\t1\t-\nemail\tsent\t1\t-\ninbox\tsent\t0\t-' "$(history ticket-2)"
python3 scripts/check-received.py "$tmp/received.jsonl"
echo "$dialect $mode delivery OK"
