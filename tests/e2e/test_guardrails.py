"""M5a "done when" checks for guardrails against the running stack (mock providers).

Run:  TOMATO_E2E_BASE_URL=http://localhost \
      TOMATO_E2E_CLICKHOUSE_URL=http://tomato:<CLICKHOUSE_PASSWORD>@localhost:8124/tomato \
      uv run pytest tests/e2e/test_guardrails.py
"""

import asyncio
import base64
import os
from collections.abc import AsyncIterator
from typing import Any

import clickhouse_connect
import httpx
import orjson
import pytest
from clickhouse_connect.driver.asyncclient import AsyncClient

BASE_URL = os.environ.get("TOMATO_E2E_BASE_URL")
CLICKHOUSE_URL = os.environ.get("TOMATO_E2E_CLICKHOUSE_URL")
TRACE_WAIT_S = 30
ANSWER_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "answer",
        "schema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
        },
    },
}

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


async def _team(http: httpx.AsyncClient, **body: Any) -> tuple[str, dict[str, str]]:
    """A hook-created team: its id and the auth header of its key."""
    api_key: str = (await http.post("/api/eval/team", json=body)).json()["api_key"]
    claims = api_key.removeprefix("tmt_live_").split(".")[1]
    team_id: str = orjson.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["team"]
    return team_id, {"Authorization": f"Bearer {api_key}"}


async def _chat(
    http: httpx.AsyncClient, headers: dict[str, str], content: str, **extra: Any
) -> httpx.Response:
    body = {"model": "auto", "messages": [{"role": "user", "content": content}], **extra}
    return await http.post("/v1/chat/completions", json=body, headers=headers)


async def _trace(clickhouse: AsyncClient, trace_id: str) -> dict[str, Any]:
    for _ in range(TRACE_WAIT_S * 10):
        result = await clickhouse.query(
            "SELECT status_code, pii_counts, blocked_topic, schema_result, length(attempts)"
            " FROM traces FINAL WHERE trace_id = {trace_id:String}",
            parameters={"trace_id": trace_id},
        )
        if result.result_rows:
            return dict(zip(result.column_names, result.result_rows[0], strict=True))
        await asyncio.sleep(0.1)
    raise AssertionError(f"trace {trace_id} not stored within {TRACE_WAIT_S}s")


async def test_personal_data_never_reaches_the_provider_and_is_traced_as_counts(
    http: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    _, headers = await _team(http)

    response = await _chat(
        http, headers, "[mock:echo] Call me on 9876543210 or mail asha@example.com"
    )

    assert response.status_code == 200
    answer = response.json()["choices"][0]["message"]["content"]
    assert answer == "[mock:echo] Call me on [PHONE_1] or mail [EMAIL_1]"
    trace = await _trace(clickhouse, response.headers["x-tomato-trace-id"])
    assert trace["pii_counts"] == {"phone": 1, "email": 1}


async def test_blocked_topic_is_refused_and_traced(
    http: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    _, headers = await _team(http, blocked_topics=["cricket"])

    refused = await _chat(http, headers, "Who won the Cricket match?")
    served = await _chat(http, headers, "Where is order 4521?")

    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "blocked_topic"
    assert served.status_code == 200
    trace = await _trace(clickhouse, refused.headers["x-tomato-trace-id"])
    assert (trace["status_code"], trace["blocked_topic"]) == (400, "cricket")


async def test_broken_json_is_repaired_once_and_traced(
    http: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    _, headers = await _team(http)

    response = await _chat(
        http, headers, "[mock:json-bad-once] Order 4521?", response_format=ANSWER_SCHEMA
    )

    assert response.status_code == 200
    assert response.headers["x-tomato-schema"] == "repaired"
    assert "answer" in orjson.loads(response.json()["choices"][0]["message"]["content"])
    trace = await _trace(clickhouse, response.headers["x-tomato-trace-id"])
    assert (trace["schema_result"], trace["length(attempts)"]) == ("repaired", 2)


async def test_json_still_broken_after_repair_is_a_422(
    http: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    _, headers = await _team(http)

    response = await _chat(
        http, headers, "[mock:json-bad-always] Order 4521?", response_format=ANSWER_SCHEMA
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "schema_validation_failed"
    trace = await _trace(clickhouse, response.headers["x-tomato-trace-id"])
    assert (trace["status_code"], trace["schema_result"]) == (422, "failed")


async def test_streamed_json_request_is_replayed_after_the_check(http: httpx.AsyncClient) -> None:
    _, headers = await _team(http)

    response = await _chat(
        http,
        headers,
        "[mock:json-bad-once] Order 4521?",
        response_format=ANSWER_SCHEMA,
        stream=True,
    )

    events = [line.removeprefix("data: ") for line in response.text.split("\n\n") if line]
    assert events[-1] == "[DONE]"
    text = "".join(
        choice["delta"].get("content") or ""
        for event in events[:-1]
        for choice in orjson.loads(event)["choices"]
    )
    assert "answer" in orjson.loads(text)
    assert response.headers["x-tomato-schema"] == "repaired"
