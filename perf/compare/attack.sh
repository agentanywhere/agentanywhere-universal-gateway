#!/bin/bash
# One constant-rate run with vegeta against a comparison target, summarised over the
# steady-state window.   attack.sh <url> <rate> <duration-s> <warmup-s> <outfile-prefix> <header-prefix> [<json-body>]
# <header-prefix> is "X-API-Key:" or "Authorization: Bearer"; the key is read from ~/run/key.
# With a <json-body> the request is a POST of that body, otherwise a GET.
set -euo pipefail
URL=$1; RATE=$2; DUR=$3; WARM=$4; OUT=$5; HDR=$6; BODY=${7:-}
mkdir -p "$(dirname "$OUT")"
TARGETS=$(mktemp)
if [ -n "$BODY" ]; then
  BODYFILE=$(mktemp); printf %s "$BODY" > "$BODYFILE"
  printf 'POST %s\n%s %s\nContent-Type: application/json\n@%s\n' "$URL" "$HDR" "$(cat ~/run/key)" "$BODYFILE" > "$TARGETS"
else
  printf 'GET %s\n%s %s\n' "$URL" "$HDR" "$(cat ~/run/key)" > "$TARGETS"
fi
ulimit -n 1048576 2>/dev/null || ulimit -n 65535
vegeta attack -targets="$TARGETS" -rate="$RATE" -duration="${DUR}s" -timeout=10s -max-workers=8000 -workers=200 \
  -keepalive=true > "$OUT.bin"
# Encode after the run, so the load generator spends its CPU on sending during it.
vegeta encode --to json < "$OUT.bin" > "$OUT.ndjson"
rm -f "$OUT.bin"
rm -f "$TARGETS" ${BODYFILE:+"$BODYFILE"}
python3 ~/gw/perf/fleet/summarize.py --warmup "$WARM" --rate "$RATE" "$OUT.ndjson"
rm -f "$OUT.ndjson"
