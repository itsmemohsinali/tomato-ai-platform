"""Shadow sampling seen through the chat endpoint (G3): what is copied, when, and that the
user's request never waits for it."""

import asyncio
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import orjson
import pytest
import respx
from redis.asyncio import Redis

from tomato_common.projection import (
    DEFAULT_ROUTE,
    CachePolicy,
    RoutePolicy,
    ShadowPolicy,
    TeamConfig,
)
from tomato_common.shadow import SHADOW_FIELD, SHADOW_HEADER, SHADOW_STREAM, ShadowEvent
from tomato_common.traces import TRACE_STREAM
from tomato_gateway import shadowing

pytestmark = pytest.mark.integration

StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]
OPENAI_URL = "https://openai.test/v1/chat/completions"
ANTHROPIC_URL = "https://anthropic.test/v1/messages"
CANDIDATE = "anthropic/claude-haiku-5-5"
EMAIL = "asha.verma@example.com"
QUESTION = f"Where is order 4521? Reply to {EMAIL}."
ANSWER = "Order 4521 is on its way."
USAGE = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
JSON_FORMAT = {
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
TEAM = TeamConfig(version=1, team_id="team-1", org_id="org-1", is_active=True)


def _team(sample_rate: float = 1.0, **policy: Any) -> TeamConfig:
    shadow = ShadowPolicy(deployment=CANDIDATE, sample_rate=sample_rate)
    route = RoutePolicy(candidates=("openai/gpt-4.1-mini",), shadow=shadow, **policy)
    return TEAM.model_copy(update={"routes": {DEFAULT_ROUTE: route}})


def _completion(content: str = ANSWER) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "gpt-4.1-mini",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": USAGE,
    }


def _sse() -> bytes:
    chunks = [
        {"choices": [{"index": 0, "delta": {"content": "Order 4521 "}, "finish_reason": None}]},
        {
            "choices": [
                {"index": 0, "delta": {"content": "is on its way."}, "finish_reason": "stop"}
            ]
        },
        {"choices": [], "usage": USAGE},
    ]
    events = [
        b"data: " + orjson.dumps({"id": "c1", "object": "chat.completion.chunk", **c})
        for c in chunks
    ]
    return b"\n\n".join([*events, b"data: [DONE]"]) + b"\n\n"


def _mock_openai(content: str = ANSWER) -> None:
    respx.post(OPENAI_URL).mock(
        side_effect=lambda request: httpx.Response(
            200,
            content=_sse()
            if orjson.loads(request.content).get("stream")
            else orjson.dumps(_completion(content)),
        )
    )


def _chat(question: str = QUESTION, **extra: Any) -> dict[str, Any]:
    return {"model": "auto", "messages": [{"role": "user", "content": question}], **extra}


async def _post(
    client: httpx.AsyncClient, key: str, body: dict[str, Any], **headers: str
) -> httpx.Response:
    return await client.post(
        "/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {key}", **headers}
    )


async def _shadow_events(redis: Redis, *, after_traces: int) -> list[ShadowEvent]:
    """The shadow copy is written right after the trace event; once the traces are in, a
    missing copy is really missing."""
    for _ in range(200):
        if await redis.xlen(TRACE_STREAM) >= after_traces:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    entries = await redis.xrange(SHADOW_STREAM)
    return [ShadowEvent.decode(fields[SHADOW_FIELD.encode()]) for _, fields in entries]


@respx.mock
async def test_a_sampled_answer_is_copied_with_the_redacted_request_and_the_answer(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai()
    async with start_gateway(team=_team()) as client:
        response = await _post(client, issue_key(), _chat(temperature=0.2))

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == ANSWER
    [event] = await _shadow_events(redis, after_traces=1)
    assert event.trace_id == response.headers["X-Tomato-Trace-Id"]
    assert (event.team_id, event.route, event.candidate) == ("team-1", DEFAULT_ROUTE, CANDIDATE)
    assert event.primary_deployment == "openai/gpt-4.1-mini"
    assert event.primary_output == ANSWER
    assert event.primary_cost_micro_inr == 13
    assert (event.primary_prompt_tokens, event.primary_completion_tokens) == (9, 4)
    assert event.primary_latency_ms >= 0
    # The provider saw a placeholder, and so does everything stored from the copy.
    assert EMAIL not in event.encode().decode()
    [message] = event.request["messages"]
    assert message["role"] == "user"
    assert "Where is order 4521?" in message["content"]
    assert event.request["temperature"] == 0.2
    assert not {"model", "stream", "stream_options"} & event.request.keys()


@respx.mock
async def test_a_streamed_answer_is_copied_once_the_stream_ends(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai()
    async with start_gateway(team=_team()) as client:
        response = await _post(client, issue_key(), _chat(stream=True))

    assert response.status_code == 200
    [event] = await _shadow_events(redis, after_traces=1)
    assert event.primary_output == ANSWER
    assert event.primary_cost_micro_inr == 13


@respx.mock
async def test_sample_rate_zero_copies_nothing_and_one_copies_everything(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai()
    async with start_gateway(team=_team(sample_rate=0.0)) as client:
        for _ in range(10):
            assert (await _post(client, issue_key(), _chat())).status_code == 200
    assert await _shadow_events(redis, after_traces=10) == []

    async with start_gateway(team=_team(sample_rate=1.0)) as client:
        for _ in range(10):
            assert (await _post(client, issue_key(), _chat())).status_code == 200
    assert len(await _shadow_events(redis, after_traces=20)) == 10


@respx.mock
async def test_a_route_without_a_shadow_candidate_copies_nothing(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai()
    async with start_gateway() as client:
        assert (await _post(client, issue_key(), _chat())).status_code == 200
    assert await _shadow_events(redis, after_traces=1) == []


@respx.mock
async def test_the_shadow_workers_own_replay_is_never_copied_again(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai()
    async with start_gateway(team=_team()) as client:
        response = await _post(client, issue_key(), _chat(), **{SHADOW_HEADER: "1"})
    assert response.status_code == 200
    assert await _shadow_events(redis, after_traces=1) == []


@respx.mock
async def test_failed_requests_are_not_copied(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(400, json={"error": {"message": "no"}}))
    async with start_gateway(team=_team()) as client:
        response = await _post(client, issue_key(), _chat())
    assert response.status_code >= 400
    assert await _shadow_events(redis, after_traces=1) == []


@respx.mock
async def test_json_format_requests_and_tool_call_answers_are_not_copied(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    tool_call = _completion()
    tool_call["choices"][0]["message"] = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
        ],
    }
    tool_call["choices"][0]["finish_reason"] = "tool_calls"
    respx.post(OPENAI_URL).mock(
        side_effect=[
            httpx.Response(200, json=_completion('{"answer": "on its way"}')),
            httpx.Response(200, json=tool_call),
        ]
    )
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    async with start_gateway(team=_team()) as client:
        json_answer = await _post(client, issue_key(), _chat(response_format=JSON_FORMAT))
        tool_answer = await _post(client, issue_key(), _chat(tools=tools))
    assert (json_answer.status_code, tool_answer.status_code) == (200, 200)
    assert await _shadow_events(redis, after_traces=2) == []


@respx.mock
async def test_a_cache_hit_is_not_copied(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis, redis_url: str
) -> None:
    _mock_openai()
    team = _team(cache=CachePolicy(enabled=True))
    async with start_gateway(team=team, redis_cache_url=redis_url) as client:
        first = await _post(client, issue_key(), _chat())
        await _shadow_events(redis, after_traces=1)
        second = await _post(client, issue_key(), _chat())
    assert first.headers["X-Tomato-Cache"] == "miss"
    assert second.headers["X-Tomato-Cache"] == "exact"
    events = await _shadow_events(redis, after_traces=2)
    assert [event.trace_id for event in events] == [first.headers["X-Tomato-Trace-Id"]]


@respx.mock
async def test_a_copy_above_the_size_limit_is_skipped(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    # Request and answer each fit their own limits; together they exceed 64 KB.
    _mock_openai(content="b" * 40_000)
    async with start_gateway(team=_team()) as client:
        response = await _post(client, issue_key(), _chat("a" * 30_000))
    assert response.status_code == 200
    assert await _shadow_events(redis, after_traces=1) == []


@respx.mock
async def test_the_response_never_waits_for_the_shadow_write(
    start_gateway: StartGateway,
    issue_key: Callable[..., str],
    redis: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written = asyncio.Event()

    async def slow_write(self: shadowing.ShadowEmitter, trace_id: str, encoded: bytes) -> None:
        await asyncio.sleep(1.0)
        written.set()

    monkeypatch.setattr(shadowing.ShadowEmitter, "_write", slow_write)
    _mock_openai()
    async with start_gateway(team=_team()) as client:
        started = time.perf_counter()
        response = await _post(client, issue_key(), _chat())
        elapsed = time.perf_counter() - started
        assert response.status_code == 200
        assert elapsed < 0.5
        assert not written.is_set()
        await asyncio.wait_for(written.wait(), timeout=2)
