"""The MCP server through the public proxy: a real MCP client asks about real requests."""

import asyncio
import base64
import os
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import httpx2
import orjson
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

BASE_URL = os.environ.get("TOMATO_E2E_BASE_URL")
MCP_TOKEN = os.environ.get("TOMATO_E2E_MCP_TOKEN")
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "Where is order 4521?"}]}
# The worker flushes at least once a second; this leaves room for a busy machine.
TRACE_WAIT_S = 30

pytestmark = pytest.mark.skipif(
    not (BASE_URL and MCP_TOKEN), reason="set TOMATO_E2E_BASE_URL and TOMATO_E2E_MCP_TOKEN"
)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=str(BASE_URL), timeout=30) as client:
        yield client


async def _ask(tool: str, **arguments: Any) -> dict[str, Any]:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {MCP_TOKEN}"}, timeout=30) as http,
        Client(streamable_http_client(f"{BASE_URL}/mcp", http_client=http)) as client,
    ):
        result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def test_without_the_token_nothing_is_answered(http: httpx.AsyncClient) -> None:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

    refused = await http.post("/mcp", json=body)
    guessed = await http.post("/mcp", json=body, headers={"Authorization": "Bearer guess"})

    assert (refused.status_code, guessed.status_code) == (401, 401)


async def test_a_served_request_shows_up_in_the_answers(http: httpx.AsyncClient) -> None:
    created = await http.post("/api/eval/team", json={"budget_inr": "100"})
    api_key: str = created.json()["api_key"]
    claims = api_key.removeprefix("tmt_live_").split(".")[1]
    team_id: str = orjson.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["team"]
    headers = {"Authorization": f"Bearer {api_key}", "X-Tomato-Cache-Control": "no-cache"}
    served = await http.post("/v1/chat/completions", json=CHAT, headers=headers)
    assert served.status_code == 200

    report: dict[str, Any] = {}
    for _ in range(TRACE_WAIT_S * 2):
        # Seven days, so a run around midnight still finds the request.
        report = await _ask("team_report", team=team_id, period="last_7_days")
        if report["usage"]["requests"]:
            break
        await asyncio.sleep(0.5)

    assert report["usage"]["requests"] == 1
    assert Decimal(report["usage"]["spend_inr"]) > 0
    assert Decimal(report["budget_this_month"]["limit_inr"]) == 100
    details = await _ask("request_details", trace_id=served.headers["X-Tomato-Trace-Id"])
    assert details["cost_inr"] == report["usage"]["spend_inr"]
    assert details["attempts"][-1]["outcome"] == "succeeded"
    top = await _ask("spend_by_team", period="last_7_days", top=20)
    assert Decimal(top["all_teams"]["spend_inr"]) >= Decimal(details["cost_inr"])


async def test_provider_health_is_read_through_the_control_plane() -> None:
    providers = (await _ask("provider_health"))["providers"]

    assert {provider["name"] for provider in providers} >= {"openai", "anthropic", "gemini"}
