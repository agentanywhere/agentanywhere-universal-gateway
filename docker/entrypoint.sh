#!/bin/bash
# Start the gateway in the container.
#
# By default the Rust data plane listens on port 8000 and serves requests itself; the
# Python gateway runs beside it on 127.0.0.1:8001 as the control plane (admin API,
# console, OAuth2, plugins, and every request the data plane hands over). The two share
# a token the data plane reads its snapshot with.
#
# DATAPLANE_ENABLED=false, or no HTTP_BACKEND_URL (the data plane needs one), runs the
# Python gateway alone on port 8000 instead, as images before 0.10 did.
#
# If either process exits, the other is stopped and the container exits with its code,
# so the container's restart policy brings both back.
set -euo pipefail

# Each connection is a file: a client's to the gateway and the gateway's to the backend. The
# usual soft limit of 1024 runs out near 500 concurrent requests, when new connections fail
# before they are made. Raise it to the hard limit for both processes.
ulimit -n "$(ulimit -Hn)" 2>/dev/null || true

PORT=${PORT_IN_CONTAINER:-8000}
CONTROL_PORT=${DATAPLANE_CONTROL_PORT:-8001}
DATAPLANE=${DATAPLANE_BIN:-/usr/local/bin/dataplane}

python_alone() {
  echo "entrypoint: $1; running the Python gateway alone on port $PORT" >&2
  exec uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
}

case "${DATAPLANE_ENABLED:-true}" in
  false|0|no|off) python_alone "DATAPLANE_ENABLED=${DATAPLANE_ENABLED}" ;;
esac
[ -x "$DATAPLANE" ] || python_alone "no data plane binary at $DATAPLANE"
[ -n "${HTTP_BACKEND_URL:-}" ] || python_alone "HTTP_BACKEND_URL is not set, and the data plane needs it"

# A token only these two processes know, unless one was configured.
if [ -z "${DATAPLANE_TOKEN:-}" ]; then
  DATAPLANE_TOKEN=$(python -c 'import secrets; print(secrets.token_hex(32))')
fi
export DATAPLANE_TOKEN

# The Python gateway must trust the data plane's X-Forwarded-For, or every request would
# seem to come from 127.0.0.1 (and IP rules would see the wrong address).
case "${TRUSTED_PROXIES:-}" in
  "") export TRUSTED_PROXIES=127.0.0.1 ;;
  \[*) echo "entrypoint: TRUSTED_PROXIES is a JSON list; make sure it includes 127.0.0.1" >&2 ;;
  *127.0.0.1*) ;;
  *) export TRUSTED_PROXIES="127.0.0.1,${TRUSTED_PROXIES}" ;;
esac

uvicorn app.main:app --host 127.0.0.1 --port "$CONTROL_PORT" --no-access-log &
control=$!

args=(--listen "0.0.0.0:$PORT" --backend "$HTTP_BACKEND_URL"
      --control "http://127.0.0.1:$CONTROL_PORT")
[ -n "${DATAPLANE_WORKERS:-}" ] && args+=(--workers "$DATAPLANE_WORKERS")
[ -n "${DATAPLANE_MAX_BACKEND_CONNECTIONS:-}" ] && args+=(--max-backend-connections "$DATAPLANE_MAX_BACKEND_CONNECTIONS")
[ -n "${DATAPLANE_METRICS_LISTEN:-}" ] && args+=(--metrics-listen "$DATAPLANE_METRICS_LISTEN")
"$DATAPLANE" "${args[@]}" &
dataplane=$!

stop() { kill -TERM "$dataplane" "$control" 2>/dev/null || true; }
trap 'stop; wait' TERM INT

set +e
wait -n "$dataplane" "$control"
code=$?
echo "entrypoint: a gateway process exited ($code); stopping the other" >&2
stop
wait
exit "$code"
