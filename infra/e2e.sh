#!/usr/bin/env bash
# Runs the end-to-end tests with fake providers, in a temporary copy of the whole stack:
#   bash infra/e2e.sh
# The copy has its own project name, network and volumes and is removed at the end. A live stack
# on the same machine keeps running untouched. Needs about 5 GB of free memory; the embedding
# model (about 490 MB) is downloaded again for each run.
set -euo pipefail
cd "$(dirname "$0")/.."

export COMPOSE_PROJECT_NAME=tomato-e2e
# Tokens of the temporary copy only; the ones in .env are not used.
TOMATO_E2E_ADMIN_TOKEN=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
TOMATO_E2E_MCP_TOKEN=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
export TOMATO_E2E_ADMIN_TOKEN TOMATO_E2E_MCP_TOKEN
dc() {
  docker compose -p "$COMPOSE_PROJECT_NAME" --profile mcp --env-file .env \
    -f infra/docker-compose.yml -f infra/docker-compose.e2e.yml "$@"
}
cleanup() {
  echo "Removing the temporary copy..."
  dc down --volumes --rmi local >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "Building and starting the temporary copy..."
dc build --quiet migrate seed-catalog control-plane gateway trace-worker mock-provider mcp-server e2e
dc up -d --wait --no-deps postgres redis-state redis-cache clickhouse embeddings
dc run --rm --no-deps -T migrate >/dev/null
dc run --rm --no-deps -T clickhouse-schema >/dev/null
dc run --rm --no-deps -T seed-catalog >/dev/null
dc up -d --wait --no-deps mock-provider control-plane gateway trace-worker mcp-server proxy

echo "Testing..."
status=0
dc run --rm --no-deps -T e2e || status=$?
if [ "$status" -ne 0 ]; then
  echo "Warnings and errors from the services:"
  dc logs --no-color gateway control-plane trace-worker mcp-server 2>&1 |
    grep -E '"level": ?"(warning|error|critical)"|Traceback|Error' | tail -40 | cut -c1-400 || true
fi
exit "$status"
