"""Every request leaves exactly one trace event on the trace stream, refused ones included."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import orjson
import pytest
import respx
from redis.asyncio import Redis

from tomato_common.projection import TeamConfig
from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, TraceEvent
from tomato_gateway.background import BackgroundTasks
from tomato_gateway.tracing import TraceEmitter

pytestmark = pytest.mark.integration

OPENAI_URL = "https://openai.test/v1/chat/completions"
ANTHROPIC_URL = "https://anthropic.test/v1/messages"
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "Where is order 4521?"}]}
STREAM_CHAT = {**CHAT, "stream": True}
# OpenAI costs 1 micro-INR per token in the test catalog, Anthropic 5.
OPENAI_USAGE = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
OPENAI_COMPLETION = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "model": "gpt-4.1-mini",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "Hi."}, "finish_reason": "stop"}
    ],
    "usage": OPENAI_USAGE,
}
ANTHROPIC_MESSAGE = {
    "id": "msg_1",
    "model": "claude-haiku-5-5",
    "stop_reason": "end_turn",
    "content": [{"type": "text", "text": "From Anthropic."}],
    "usage": {"input_tokens": 8, "output_tokens": 2},
}
# The production write timeout (50 ms) is too tight for the local stand-in Redis; these tests
# check what the event says, so they give the write more time.
SETTINGS = {
    "retry_backoff_base_s": 0.001,
    "retry_backoff_cap_s": 0.002,
    "trace_emit_timeout_s": 2.0,
    "test_hooks_enabled": True,
}
StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]
TEAM = TeamConfig(version=1, team_id="team-1", org_id="org-1", is_active=True)


def _auth(issue_key: Callable[..., str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_key()}"}


def _chunk(**fields: Any) -> dict[str, Any]:
    return {"id": "c1", "object": "chat.completion.chunk", "choices": [], **fields}


def _openai_stream(*, finished: bool = True) -> bytes:
    chunks = [_chunk(choices=[{"index": 0, "delta": {"content": "Hi."}, "finish_reason": None}])]
    if finished:
        chunks.append(_chunk(usage=OPENAI_USAGE))
    events = b"".join(b"data: " + orjson.dumps(chunk) + b"\n\n" for chunk in chunks)
    return events + (b"data: [DONE]\n\n" if finished else b"")


def _mock_openai_ok() -> respx.Route:
    return respx.post(OPENAI_URL).mock(
        side_effect=lambda request: httpx.Response(
            200,
            content=_openai_stream()
            if orjson.loads(request.content).get("stream")
            else orjson.dumps(OPENAI_COMPLETION),
        )
    )


async def _traces(redis: Redis, expected: int = 1) -> list[TraceEvent]:
    """Events in request order; each is written after its response, so wait for them briefly.

    Background writes of two requests can reach the stream in either order, hence the sort.
    """
    for _ in range(200):
        if await redis.xlen(TRACE_STREAM) >= expected:
            break
        await asyncio.sleep(0.01)
    entries = await redis.xrange(TRACE_STREAM)
    events = [TraceEvent.decode(fields[TRACE_FIELD.encode()]) for _, fields in entries]
    return sorted(events, key=lambda event: event.ts)


async def _only_trace(redis: Redis) -> TraceEvent:
    traces = await _traces(redis)
    await asyncio.sleep(0.05)  # a second event, if one were (wrongly) written, lands by now
    assert len(traces) == 1 == await redis.xlen(TRACE_STREAM)
    return traces[0]


def _assert_matches(trace: TraceEvent, response: httpx.Response) -> None:
    """The event records what the client was told."""
    assert trace.status_code == response.status_code
    if response.status_code >= 400:
        assert trace.error_code == response.json()["error"]["code"]
    assert trace.trace_id == response.headers["x-tomato-trace-id"]


@pytest.fixture
async def gateway(start_gateway: StartGateway) -> AsyncIterator[httpx.AsyncClient]:
    async with start_gateway(**SETTINGS) as http:
        yield http


@respx.mock
async def test_served_request_trace_carries_provider_usage_and_cost(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai_ok()

    response = await gateway.post(
        "/v1/chat/completions", json=CHAT, headers={**_auth(issue_key), "X-Tomato-Route": "default"}
    )

    trace = await _only_trace(redis)
    _assert_matches(trace, response)
    assert trace.trace_id == response.headers["x-tomato-trace-id"]
    assert (trace.org_id, trace.team_id, trace.key_id, trace.route) == (
        "org-1",
        "team-1",
        "key-1",
        "default",
    )
    assert (trace.requested_model, trace.strategy) == ("auto", "cheapest")
    assert (trace.served_provider, trace.served_model) == ("openai", "gpt-4.1-mini")
    assert (trace.prompt_tokens, trace.completion_tokens) == (9, 4)
    assert trace.cost_micro_inr == 13
    assert not trace.usage_estimated
    assert not trace.stream
    assert trace.ttft_ms is None
    assert trace.error_code == ""
    assert [(a.deployment, a.outcome) for a in trace.attempts] == [
        ("openai/gpt-4.1-mini", "succeeded")
    ]
    assert not trace.fallback_used


@respx.mock
async def test_streamed_request_trace_has_usage_and_time_to_first_token(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai_ok()

    response = await gateway.post(
        "/v1/chat/completions", json=STREAM_CHAT, headers=_auth(issue_key)
    )

    trace = await _only_trace(redis)
    _assert_matches(trace, response)
    assert trace.stream
    assert (trace.prompt_tokens, trace.completion_tokens, trace.cost_micro_inr) == (9, 4, 13)
    assert trace.ttft_ms is not None
    assert trace.ttft_ms <= trace.latency_ms


@respx.mock
async def test_chaos_fallback_shows_in_trace_attempts(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(200, json=ANTHROPIC_MESSAGE))

    response = await gateway.post(
        "/v1/chat/completions",
        json=CHAT,
        headers={**_auth(issue_key), "X-Tomato-Chaos": "fail-provider=openai"},
    )

    trace = await _only_trace(redis)
    _assert_matches(trace, response)
    assert [(a.provider, a.outcome) for a in trace.attempts] == [
        ("openai", "chaos_failed"),
        ("anthropic", "succeeded"),
    ]
    assert trace.fallback_used
    assert trace.served_provider == "anthropic"
    assert (trace.prompt_tokens, trace.completion_tokens, trace.cost_micro_inr) == (8, 2, 50)


@respx.mock
async def test_retry_on_the_same_deployment_is_not_a_fallback(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(OPENAI_URL).mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=OPENAI_COMPLETION)]
    )

    response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    trace = await _only_trace(redis)
    _assert_matches(trace, response)
    assert [(a.deployment, a.outcome) for a in trace.attempts] == [
        ("openai/gpt-4.1-mini", "failed"),
        ("openai/gpt-4.1-mini", "succeeded"),
    ]
    assert not trace.fallback_used


@respx.mock
async def test_provider_failure_trace_lists_every_failed_attempt(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(503))
    respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(503))

    response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    trace = await _only_trace(redis)
    assert response.status_code >= 500
    _assert_matches(trace, response)
    assert trace.attempts
    assert all(a.outcome == "failed" and a.status_code == 503 for a in trace.attempts)
    assert {a.provider for a in trace.attempts} == {"openai", "anthropic"}
    assert (trace.served_provider, trace.cost_micro_inr, trace.prompt_tokens) == ("", 0, 0)


@respx.mock
async def test_interrupted_stream_trace_is_marked_and_estimated(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    async def drops_midway() -> AsyncIterator[bytes]:
        yield _openai_stream(finished=False)
        raise httpx.ReadError("connection reset")

    respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, content=drops_midway()))

    response = await gateway.post(
        "/v1/chat/completions", json=STREAM_CHAT, headers=_auth(issue_key)
    )

    trace = await _only_trace(redis)
    assert (trace.status_code, trace.error_code) == (200, "stream_interrupted")
    assert response.status_code == 200
    assert trace.usage_estimated
    assert trace.cost_micro_inr > 0


@respx.mock
async def test_rate_limited_request_is_traced_without_attempts(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai_ok()

    async with start_gateway(
        team=TEAM.model_copy(update={"key_rpm": {"key-1": 1}}), **SETTINGS
    ) as gateway:
        await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        refused = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    traces = await _traces(redis, expected=2)
    assert [trace.status_code for trace in traces] == [200, 429]
    _assert_matches(traces[1], refused)
    assert traces[1].error_code == "rate_limit_exceeded"
    assert traces[1].attempts == ()
    assert traces[1].cost_micro_inr == 0


@pytest.mark.parametrize(
    ("body", "headers", "status", "code"),
    [
        (b"{not json", {}, 400, "invalid_request"),
        (orjson.dumps({"model": "auto"}), {}, 400, "invalid_request"),
        (orjson.dumps(CHAT), {"X-Tomato-Route": "ghost"}, 400, "invalid_request"),
    ],
    ids=["bad-json", "missing-messages", "unknown-route"],
)
async def test_rejected_request_is_traced(
    gateway: httpx.AsyncClient,
    issue_key: Callable[..., str],
    redis: Redis,
    body: bytes,
    headers: dict[str, str],
    status: int,
    code: str,
) -> None:
    response = await gateway.post(
        "/v1/chat/completions",
        content=body,
        headers={**_auth(issue_key), "Content-Type": "application/json", **headers},
    )

    trace = await _only_trace(redis)
    assert (response.status_code, trace.status_code, trace.error_code) == (status, status, code)
    _assert_matches(trace, response)


async def test_revoked_key_is_traced_but_an_invalid_key_is_not(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    await redis.set("revoked:{team-1}:key-1", "1")

    revoked = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
    invalid = await gateway.post(
        "/v1/chat/completions", json=CHAT, headers={"Authorization": "Bearer not-a-key"}
    )

    trace = await _only_trace(redis)
    assert (revoked.status_code, invalid.status_code) == (401, 401)
    assert (trace.status_code, trace.error_code) == (401, "api_key_revoked")


@respx.mock
async def test_requests_are_served_when_the_trace_stream_cannot_be_written(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai_ok()
    # A key of the wrong type makes every XADD fail, as a broken stream would.
    await redis.set(TRACE_STREAM, "not a stream")

    response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.status_code == 200
    assert response.json()["usage"] == OPENAI_USAGE


async def test_trace_stream_stays_capped_when_nobody_reads_it(redis: Redis) -> None:
    background = BackgroundTasks(limit=10_000)
    emitter = TraceEmitter(redis, background, max_len=100, timeout_s=1)
    event = TraceEvent(
        trace_id="t",
        ts="2026-12-23T00:00:00Z",
        org_id="org-1",
        team_id="team-1",
        key_id="key-1",
        route="default",
        latency_ms=1,
        status_code=200,
    )

    for index in range(2_000):
        emitter.emit(event.model_copy(update={"trace_id": f"t-{index}"}))
    await background.drain(timeout_s=10)

    # `MAXLEN ~` trims in whole blocks, so the length sits near the cap rather than on it.
    assert 0 < await redis.xlen(TRACE_STREAM) < 300
