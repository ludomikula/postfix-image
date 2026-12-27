#!/bin/sh
# Pings the monitor named in HEARTBEAT_URL. Sends no data. Without the variable it does nothing.
#   HEARTBEAT_URL=https://... ci/heartbeat.sh
set -eu
[ -n "${HEARTBEAT_URL:-}" ] || { echo "HEARTBEAT_URL is not set, nothing to ping"; exit 0; }
# A file for the answer: curl empties it before a retry, so a cut-off answer is not kept in front of the next one.
body=$(mktemp)
trap 'rm -f "$body"' EXIT
# The messages of curl can contain the address, which is a secret.
code=$(curl --fail --proto '=https' --max-time 15 --retry 4 --retry-all-errors --user-agent heartbeat \
  --output "$body" --write-out '%{http_code}' "$HEARTBEAT_URL" 2>/dev/null) || { echo "the ping failed, curl exit $?" >&2; exit 1; }
answer="$(cat "$body") $code"
# healthchecks.io answers 200 also for an address it does not know: "OK (not found)".
# $(cat) drops a newline at the end of the answer, on purpose: "OK" with one is the same answer.
[ "$answer" = "OK 200" ] || { echo "the monitor did not accept the ping" >&2; exit 1; }
echo "pinged"
