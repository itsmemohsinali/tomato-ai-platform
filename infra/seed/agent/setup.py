"""Gives the refund agent its team, route and prompt through the admin API, and prints an API key.

Run by infra/start-agent.sh inside the control-plane container. Running it again reuses what
exists and only issues a new key. Standard library only; progress goes to stderr, so stdout is
the key alone.
"""

import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

API = os.environ.get("TOMATO_SETUP_API_URL", "http://127.0.0.1:8000/api/v1")
TEAM = "Refund Agent"
ROUTE = PROMPT = "refund-agent"
# Anyone with the demo's test login can chat with the agent, so its spend is capped.
MONTHLY_BUDGET_INR = 200


def call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    request = urllib.request.Request(  # noqa: S310 - the address is ours
        f"{API}{path}",
        None if body is None else json.dumps(body).encode(),
        {
            "Authorization": f"Bearer {os.environ['TOMATO_ADMIN_TOKEN']}",
            "Content-Type": "application/json",
        },
        method=method,
    )
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
        return json.load(response)


def main() -> None:
    names = call("GET", "/team-names?limit=50&q=Refund%20Agent")["teams"]
    team_id = next((team["id"] for team in names if team["name"] == TEAM), None)
    if team_id is None:
        created = call("POST", "/teams", {"name": TEAM, "budget_inr": MONTHLY_BUDGET_INR})
        team_id, api_key = created["team"]["id"], created["api_key"]
    else:
        api_key = call("POST", f"/teams/{team_id}/keys", {"name": "refund-agent"})["api_key"]
    call("PUT", f"/teams/{team_id}/routes/{ROUTE}", {"strategy": "cheapest"})

    prompts = call("GET", f"/teams/{team_id}/prompts")["prompts"]
    prompt = next((prompt for prompt in prompts if prompt["name"] == PROMPT), None)
    if prompt is None:
        draft = {"name": PROMPT, "description": "Answers customers about orders and refunds"}
        prompt = call("POST", f"/teams/{team_id}/prompts", draft)
    if prompt["latest_version"] is None:
        version = json.loads(Path("infra/seed/agent/refund-agent.v1.json").read_text("utf-8"))
        prompt = call("POST", f"/prompts/{prompt['id']}/versions", version)
    if "production" not in prompt["labels"]:
        call("PUT", f"/prompts/{prompt['id']}/labels/production", {"version": 1})
    sys.stderr.write("Team, route and prompt are ready.\n")
    sys.stdout.write(f"{api_key}\n")


if __name__ == "__main__":
    main()
