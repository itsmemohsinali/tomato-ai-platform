"""M3 "done when" checks against the running stack (compose + test overlay, two gateways).

Run:  TOMATO_E2E_BASE_URL=http://localhost \
      TOMATO_E2E_CLICKHOUSE_URL=http://tomato:<CLICKHOUSE_PASSWORD>@localhost:8124/tomato \
      uv run pytest tests/e2e
"""

import asyncio
import base64
import os
from collections.abc import AsyncIterator, Iterator
from typing import Any

import clickhouse_connect
import docker
import httpx
import orjson
import pytest
from clickhouse_connect.driver.asyncclient import AsyncClient

BASE_URL = os.environ.get("TOMATO_E2E_BASE_URL")
CLICKHOUSE_URL = os.environ.get("TOMATO_E2E_CLICKHOUSE_URL")
COMPOSE_PROJECT = os.environ.get("TOMATO_E2E_COMPOSE_PROJECT")
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "Where is order 4521?"}]}
# The mock provider reports this usage for every answer.
PROVIDER_USAGE = {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}
# These checks count spend and usage; a cached answer is free and calls no provider.
NO_CACHE = {"X-Tomato-Cache-Control": "no-cache"}
# The worker flushes at least once a second; this leaves room for a busy CI machine.
TRACE_WAIT_S = 30

pytestmark = pytest.mark.skipif(
    not (BASE_URL and CLICKHOUSE_URL),
    reason="set TOMATO_E2E_BASE_URL and TOMATO_E2E_CLICKHOUSE_URL",
)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=str(BASE_URL), timeout=30) as client:
        yield client


@pytest.fixture
async def clickhouse() -> AsyncIterator[AsyncClient]:
    client = await clickhouse_connect.get_async_client(dsn=CLICKHOUSE_URL)
    yield client
    await client.close()


@pytest.fixture
def trace_worker() -> Iterator[Any]:
    """The compose trace-worker container, running again after the test whatever happens."""
    containers = docker.from_env().containers.list(
        all=True,
        filters={
            "label": [
                f"com.docker.compose.project={COMPOSE_PROJECT}",
                "com.docker.compose.service=trace-worker",
            ]
        },
    )
    assert containers, "trace-worker container not found"
    yield containers[0]
    containers[0].start()


async def _team(http: httpx.AsyncClient, **limits: Any) -> tuple[str, dict[str, str]]:
    """A hook-created team: its id and the auth header of its key."""
    api_key: str = (await http.post("/api/eval/team", json=limits)).json()["api_key"]
    claims = api_key.removeprefix("tmt_live_").split(".")[1]
    team_id: str = orjson.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["team"]
    return team_id, {"Authorization": f"Bearer {api_key}"}


async def _chat(http: httpx.AsyncClient, headers: dict[str, str], **extra: Any) -> httpx.Response:
    return await http.post(
        "/v1/chat/completions", json={**CHAT, **extra}, headers={**headers, **NO_CACHE}
    )


async def _traces(clickhouse: AsyncClient, team_id: str, expected: int) -> list[dict[str, Any]]:
    """The team's trace rows, once `expected` of them have arrived."""
    rows: list[dict[str, Any]] = []
    for _ in range(TRACE_WAIT_S * 10):
        result = await clickhouse.query(
            "SELECT trace_id, status_code, error_code, prompt_tokens, completion_tokens,"
            " cost_micro_inr FROM traces FINAL WHERE team_id = {team:String}",
            parameters={"team": team_id},
        )
        rows = list(result.named_results())
        if len(rows) >= expected:
            break
        await asyncio.sleep(0.1)
    return rows


async def test_third_request_in_a_minute_is_429_whichever_replica_serves_it(
    http: httpx.AsyncClient,
) -> None:
    _, headers = await _team(http, rpm=2)

    statuses = [(await _chat(http, headers)).status_code for _ in range(3)]
    refused = await _chat(http, headers)

    assert statuses == [200, 200, 429]
    assert refused.json()["error"]["code"] == "rate_limit_exceeded"
    assert int(refused.headers["Retry-After"]) >= 1
    assert refused.headers["X-RateLimit-Limit-Requests"] == "2"
    assert refused.headers["X-RateLimit-Remaining-Requests"] == "0"


async def test_tiny_budget_is_exhausted_across_replicas_without_overspend(
    http: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    limit_micro_inr = 2_000
    team_id, headers = await _team(http, budget_inr="0.002")

    burst = await asyncio.gather(*(_chat(http, headers, max_tokens=4) for _ in range(20)))
    sequential = []
    for _ in range(20):
        sequential.append(await _chat(http, headers, max_tokens=4))
        if sequential[-1].status_code == 429:
            break
    responses = [*burst, *sequential]

    refused = sequential[-1]
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "budget_exceeded"
    assert "Monthly budget of ₹0.002 for this team is used up" in refused.json()["error"]["message"]
    rows = await _traces(clickhouse, team_id, expected=len(responses))
    served_costs = [row["cost_micro_inr"] for row in rows if row["status_code"] == 200]
    # Documented bound: a soft budget overshoots by at most the request that took its last slice.
    assert sum(served_costs) <= limit_micro_inr + max(served_costs)


async def test_trace_rows_carry_the_usage_the_client_received(
    http: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    team_id, headers = await _team(http)

    answers = [await _chat(http, headers) for _ in range(4)]

    # The gateway may add details, such as the cached token count, to the provider's figures.
    assert all(answer.json()["usage"].items() >= PROVIDER_USAGE.items() for answer in answers)
    rows = {row["trace_id"]: row for row in await _traces(clickhouse, team_id, expected=4)}
    for answer in answers:
        row = rows[answer.headers["X-Tomato-Trace-Id"]]
        assert (row["prompt_tokens"], row["completion_tokens"]) == (11, 4)
        assert row["cost_micro_inr"] > 0


@pytest.mark.skipif(
    not COMPOSE_PROJECT,
    reason="set TOMATO_E2E_COMPOSE_PROJECT: another stack may run on this Docker host",
)
async def test_requests_are_served_while_the_trace_worker_is_stopped(
    http: httpx.AsyncClient, clickhouse: AsyncClient, trace_worker: Any
) -> None:
    team_id, headers = await _team(http)
    trace_worker.stop()

    answers = [await _chat(http, headers) for _ in range(3)]
    trace_worker.start()

    assert [answer.status_code for answer in answers] == [200, 200, 200]
    rows = await _traces(clickhouse, team_id, expected=3)
    assert {row["trace_id"] for row in rows} == {
        answer.headers["X-Tomato-Trace-Id"] for answer in answers
    }
