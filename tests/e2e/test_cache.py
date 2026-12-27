"""M4 "done when" checks for the response cache against the running stack.

Run:  TOMATO_E2E_BASE_URL=http://localhost \
      TOMATO_E2E_CLICKHOUSE_URL=http://tomato:<CLICKHOUSE_PASSWORD>@localhost:8124/tomato \
      uv run pytest tests/e2e/test_cache.py
"""

import asyncio
import base64
import os
from collections.abc import AsyncIterator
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
# The cache write follows the response; a repeat sent at once may still miss.
CACHE_WAIT_S = 5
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


async def _team(http: httpx.AsyncClient) -> tuple[str, dict[str, str]]:
    """A hook-created team: its id and the auth header of its key."""
    api_key: str = (await http.post("/api/eval/team", json={})).json()["api_key"]
    claims = api_key.removeprefix("tmt_live_").split(".")[1]
    team_id: str = orjson.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["team"]
    return team_id, {"Authorization": f"Bearer {api_key}"}


async def _chat(http: httpx.AsyncClient, headers: dict[str, str], **extra: Any) -> httpx.Response:
    return await http.post("/v1/chat/completions", json={**CHAT, **extra}, headers=headers)


async def _repeat_until_cached(
    http: httpx.AsyncClient, headers: dict[str, str], **extra: Any
) -> httpx.Response:
    for _ in range(CACHE_WAIT_S * 10):
        response = await _chat(http, headers, **extra)
        if response.headers.get("x-tomato-cache") == "exact":
            return response
        await asyncio.sleep(0.1)
    return response


async def test_repeated_question_is_served_from_cache_on_either_replica(
    http: httpx.AsyncClient,
) -> None:
    _, headers = await _team(http)

    first = await _chat(http, headers)
    hit = await _repeat_until_cached(http, headers)
    streamed = await _chat(http, headers, stream=True)

    assert first.headers["x-tomato-cache"] == "miss"
    assert hit.headers["x-tomato-cache"] == "exact"
    assert (
        hit.json()["choices"][0]["message"]["content"]
        == (first.json()["choices"][0]["message"]["content"])
    )
    assert streamed.headers["x-tomato-cache"] == "exact"
    assert streamed.text.endswith("data: [DONE]\n\n")


async def test_another_teams_identical_question_is_not_served_from_the_cache(
    http: httpx.AsyncClient,
) -> None:
    _, first_team = await _team(http)
    _, second_team = await _team(http)
    await _repeat_until_cached(http, first_team)

    other = await _chat(http, second_team)

    assert other.headers["x-tomato-cache"] == "miss"


async def test_another_order_number_is_not_served_the_cached_answer(
    http: httpx.AsyncClient,
) -> None:
    _, headers = await _team(http)
    await _repeat_until_cached(http, headers)

    other = await _chat(
        http, headers, messages=[{"role": "user", "content": "Where is order 4512?"}]
    )

    assert other.headers["x-tomato-cache"] == "miss"


async def test_reworded_question_is_served_and_a_look_alike_is_not(http: httpx.AsyncClient) -> None:
    _, headers = await _team(http)
    _, other_team = await _team(http)
    reworded = [{"role": "user", "content": "Can you tell me where order 4521 is?"}]
    look_alike = [{"role": "user", "content": "Can you tell me where order 4512 is?"}]
    await _chat(http, headers)

    # `no-cache` would hide the hit, and a plain miss would store the reworded question itself,
    # so wait for the background write once instead of repeating.
    await asyncio.sleep(CACHE_WAIT_S)

    assert (await _chat(http, headers, messages=look_alike)).headers["x-tomato-cache"] == "miss"
    assert (await _chat(http, other_team, messages=reworded)).headers["x-tomato-cache"] == "miss"
    assert (await _chat(http, headers, messages=reworded)).headers["x-tomato-cache"] == "semantic"


async def test_cache_hits_show_in_traces_and_the_minute_rollup(
    http: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    team_id, headers = await _team(http)
    await _chat(http, headers)
    hit = await _repeat_until_cached(http, headers)
    assert hit.headers["x-tomato-cache"] == "exact"

    row: dict[str, Any] = {}
    for _ in range(TRACE_WAIT_S * 10):
        result = await clickhouse.query(
            "SELECT cache, cost_micro_inr, saved_micro_inr FROM traces FINAL"
            " WHERE trace_id = {trace:String}",
            parameters={"trace": hit.headers["x-tomato-trace-id"]},
        )
        if rows := list(result.named_results()):
            row = rows[0]
            break
        await asyncio.sleep(0.1)
    # ClickHouse stores the trace first and adds it to the rollup a moment later.
    exact_hits = saved = 0
    for _ in range(TRACE_WAIT_S * 10):
        rollup = await clickhouse.query(
            "SELECT sum(exact_hits), sum(saved_micro_inr) FROM traces_minute"
            " WHERE team_id = {team:String}",
            parameters={"team": team_id},
        )
        exact_hits, saved = rollup.result_rows[0]
        if exact_hits:
            break
        await asyncio.sleep(0.1)

    assert row["cache"] == "exact"
    assert row["cost_micro_inr"] == 0
    assert row["saved_micro_inr"] > 0
    assert exact_hits >= 1
    assert saved >= row["saved_micro_inr"]


@pytest.mark.slow
@pytest.mark.skipif(
    not COMPOSE_PROJECT,
    reason="set TOMATO_E2E_COMPOSE_PROJECT: another stack may run on this Docker host",
)
async def test_cached_answer_expires_after_the_route_ttl(http: httpx.AsyncClient) -> None:
    team_id, headers = await _team(http)
    control_plane = docker.from_env().containers.list(
        filters={
            "label": [
                f"com.docker.compose.project={COMPOSE_PROJECT}",
                "com.docker.compose.service=control-plane",
            ]
        },
    )[0]
    policy = orjson.dumps({"cache": {"ttl_s": 60}}).decode()
    exit_code, output = control_plane.exec_run(
        ["tomato-control", "set-route", team_id, "default", "--policy", policy]
    )
    assert exit_code == 0, output
    await _chat(http, headers)
    assert (await _repeat_until_cached(http, headers)).headers["x-tomato-cache"] == "exact"

    await asyncio.sleep(61)

    assert (await _chat(http, headers)).headers["x-tomato-cache"] == "miss"
