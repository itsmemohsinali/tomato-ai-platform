#!/usr/bin/env bash
# Starts the refund agent next to a running stack and asks it one question:
#   bash infra/start-agent.sh
# The first run creates its team, route, prompt and sample orders, and saves its API key in .env
# (never printed). Running it again is safe. No other service is restarted.
set -euo pipefail
cd "$(dirname "$0")/.."

dc() { docker compose --env-file .env -f infra/docker-compose.yml --profile agent "$@"; }

if ! grep -q '^TOMATO_AGENT_API_KEY=.' .env; then
  echo "Creating the agent's team, route and prompt..."
  KEY=$(dc exec -T control-plane python - < infra/seed/agent/setup.py)
  printf '\nTOMATO_AGENT_API_KEY=%s\n' "$KEY" >> .env
fi

echo "Preparing the sample orders..."
# A Postgres volume older than the agent has no orders database yet.
HAS_ORDERS=$(dc exec -T postgres psql -U tomato -d tomato -tAc \
  "SELECT count(*) FROM pg_database WHERE datname = 'orders'" </dev/null)
if [ "$HAS_ORDERS" = "0" ]; then
  dc exec -T postgres createdb -U tomato orders </dev/null
fi
dc build --quiet migrate-orders seed-orders refund-agent
dc run --rm --no-deps -T migrate-orders </dev/null
dc run --rm --no-deps -T seed-orders </dev/null

echo "Starting the agent..."
dc up -d --wait --no-deps refund-agent

echo "Asking it: Where is my order TMT-2007?"
dc exec -T refund-agent python - <<'PY'
import json
import urllib.error
import urllib.request


def post(path, body):
    request = urllib.request.Request(
        f"http://127.0.0.1:8000{path}",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    return json.load(urllib.request.urlopen(request, timeout=120))


try:
    session = post("/agent/sessions", {"customer_id": "CUST-02"})["session_id"]
    turn = post(f"/agent/sessions/{session}/messages", {"text": "Where is my order TMT-2007?"})
except urllib.error.HTTPError as error:
    raise SystemExit(f"The agent could not answer: {error.read().decode()}") from None
print("Tools used:", ", ".join(step["tool"] for step in turn["steps"]) or "none")
print("Answer:", turn["reply"])
PY
