#!/usr/bin/env bash
# Measures the gateway on this machine with fake providers, in a temporary copy of the stack:
#   bash infra/loadtest.sh
# The copy has its own project name, network and volumes and is removed at the end. A live stack
# on the same machine keeps running untouched, but shares the CPU for about two minutes.
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT=tomato-load
dc() {
  docker compose -p "$PROJECT" --env-file .env \
    -f infra/docker-compose.yml -f infra/docker-compose.loadtest.yml "$@"
}
cleanup() { dc down --volumes --rmi local >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "Building and starting the temporary copy..."
dc build --quiet migrate seed-catalog control-plane gateway mock-provider
dc up -d --wait --no-deps postgres redis-state redis-cache
dc run --rm --no-deps -T migrate >/dev/null
dc run --rm --no-deps -T seed-catalog >/dev/null
dc up -d --wait --no-deps mock-provider control-plane gateway

KEY=$(dc exec -T control-plane python -c '
import json, urllib.request
request = urllib.request.Request(
    "http://127.0.0.1:8000/api/eval/team", b"{}", {"Content-Type": "application/json"})
print(json.load(urllib.request.urlopen(request))["api_key"])')

measure() {
  dc run --rm --no-deps -T -v "$PWD/tools/loadtest:/loadtest:ro" -e TOMATO_LOADTEST_API_KEY="$KEY" \
    gateway python /loadtest/stream_load.py --brief --duration-s 20 \
    --gateway-url "http://$PROJECT-gateway-1:8000" "http://$PROJECT-gateway-2:8000" \
    --metrics-url "http://$PROJECT-gateway-1:9100/metrics" "http://$PROJECT-gateway-2:9100/metrics" \
    --mock-url http://mock-provider:8000 "$@"
}

echo "Measuring..."
measure --concurrency 1
measure --concurrency 10
measure --concurrency 50 --answer-words 200
measure --concurrency 50
dropped=$(dc logs gateway 2>/dev/null | grep -c trace_event_dropped || true)
echo "Traces lost: $dropped"
