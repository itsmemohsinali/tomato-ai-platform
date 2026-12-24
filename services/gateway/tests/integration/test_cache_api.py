"""The exact response cache seen through the chat endpoint (M4a "done when")."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any

import httpx
import orjson
import pytest
import respx
from openai import AsyncOpenAI
from redis.asyncio import Redis

from tomato_common.projection import (
    BudgetPolicy,
    CachePolicy,
    RoutePolicy,
    TeamConfig,
    team_config_key,
)
from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, CacheStatus, TraceEvent
from tomato_gateway.limits import BudgetPeriod

pytestmark = pytest.mark.integration

OPENAI_URL = "https://openai.test/v1/chat/completions"
QUESTION = "Where is order 4521?"
CHAT = {"model": "auto", "messages": [{"role": "user", "content": QUESTION}]}
ANSWER_TEXT = "Order 4521 is on its way and arrives in about ten minutes."
# OpenAI costs 1 micro-INR per token in the test catalog: this answer costs 13.
USAGE = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
COMPLETION = {
    "id": "chatcmpl-provider",
    "object": "chat.completion",
    "created": 1,
    "model": "gpt-4.1-mini",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": ANSWER_TEXT},
            "finish_reason": "stop",
        }
    ],
    "usage": USAGE,
}
TEAM = TeamConfig(
    version=1,
    team_id="team-1",
    org_id="org-1",
    is_active=True,
    routes={"default": RoutePolicy(), "support": RoutePolicy()},
)
StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


def _auth(issue_key: Callable[..., str], **claims: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_key(**claims)}"}


def _chunk(delta: dict[str, Any], finish_reason: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-provider",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-4.1-mini",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


def _sse(*chunks: dict[str, Any], done: bool = True) -> bytes:
    events = b"".join(b"data: " + orjson.dumps(chunk) + b"\n\n" for chunk in chunks)
    return events + (b"data: [DONE]\n\n" if done else b"")


def _provider_stream(text: str = ANSWER_TEXT, finish_reason: str = "stop") -> bytes:
    half = len(text) // 2
    return _sse(
        _chunk({"role": "assistant", "content": text[:half]}),
        _chunk({"content": text[half:]}),
        _chunk({}, finish_reason),
        {**_chunk({}), "choices": [], "usage": USAGE},
    )


def _mock_provider(completion: dict[str, Any] = COMPLETION) -> respx.Route:
    """OpenAI answering in the form it was asked for, streamed or not."""
    finish_reason = completion["choices"][0]["finish_reason"]
    text = completion["choices"][0]["message"]["content"]
    return respx.post(OPENAI_URL).mock(
        side_effect=lambda request: httpx.Response(
            200,
            content=_provider_stream(text, finish_reason)
            if orjson.loads(request.content).get("stream")
            else orjson.dumps(completion),
        )
    )


def _events(response: httpx.Response) -> list[str]:
    return [line.removeprefix("data: ") for line in response.text.split("\n\n") if line]


def _streamed_text(response: httpx.Response) -> str:
    chunks = [orjson.loads(event) for event in _events(response)[:-1]]
    return "".join(
        choice["delta"].get("content") or "" for chunk in chunks for choice in chunk["choices"]
    )


async def _cached_keys(redis: Redis) -> list[bytes]:
    return [key async for key in redis.scan_iter("cache:x:*")]


async def _wait_for_cached(redis: Redis, count: int = 1) -> None:
    """The cache write runs after the response, so wait for it briefly."""
    for _ in range(200):
        if len(await _cached_keys(redis)) >= count:
            return
        await asyncio.sleep(0.01)
    assert len(await _cached_keys(redis)) >= count


async def _settled(redis: Redis) -> None:
    """Gives background work (cache write, settlement, trace) time to land."""
    await asyncio.sleep(0.1)


async def _traces(redis: Redis, expected: int) -> list[TraceEvent]:
    for _ in range(200):
        if await redis.xlen(TRACE_STREAM) >= expected:
            break
        await asyncio.sleep(0.01)
    entries = await redis.xrange(TRACE_STREAM)
    events = [TraceEvent.decode(fields[TRACE_FIELD.encode()]) for _, fields in entries]
    return sorted(events, key=lambda event: event.ts)


def _budget_key() -> str:
    return f"budget:{{team-1}}:{BudgetPeriod.containing(datetime.now(UTC)).name}"


@pytest.fixture
def cached_gateway(start_gateway: StartGateway, redis_url: str) -> StartGateway:
    """A gateway with the cache on; the local stand-in Redis serves both instances."""

    def start(team: TeamConfig = TEAM, **overrides: Any) -> Any:
        settings = {
            "redis_cache_url": redis_url,
            # The local stand-in Redis is slower than the production timeouts allow.
            "redis_cache_timeout_s": 2.0,
            "trace_emit_timeout_s": 2.0,
            "retry_backoff_base_s": 0.001,
            "retry_backoff_cap_s": 0.002,
            **overrides,
        }
        return start_gateway(team, **settings)

    return start


@pytest.fixture
async def gateway(cached_gateway: StartGateway) -> AsyncIterator[httpx.AsyncClient]:
    async with cached_gateway() as http:
        yield http


async def _ask(http: httpx.AsyncClient, auth: dict[str, str], **extra: Any) -> httpx.Response:
    request_headers = {**auth, **extra.pop("headers", {})}
    return await http.post("/v1/chat/completions", json={**CHAT, **extra}, headers=request_headers)


# Exact repeats


@respx.mock
async def test_identical_repeat_is_served_from_cache_without_a_provider_call(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_provider()

    first = await _ask(gateway, _auth(issue_key))
    await _wait_for_cached(redis)
    second = await _ask(gateway, _auth(issue_key))

    assert first.headers["x-tomato-cache"] == CacheStatus.MISS
    assert second.headers["x-tomato-cache"] == CacheStatus.EXACT
    assert provider.call_count == 1
    assert second.json()["choices"][0]["message"]["content"] == ANSWER_TEXT
    usage_fields = ("prompt_tokens", "completion_tokens", "total_tokens")
    assert [second.json()["usage"][field] for field in usage_fields] == [9, 4, 13]
    assert second.headers["x-tomato-attempts"] == "0"
    assert "x-tomato-provider" not in second.headers
    assert second.json()["id"] == f"chatcmpl-{second.headers['x-tomato-trace-id']}"


@respx.mock
@pytest.mark.parametrize("stream", [False, True], ids=["non-stream", "stream"])
async def test_cache_hit_is_parsed_by_the_openai_sdk(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis, *, stream: bool
) -> None:
    _mock_provider()
    client = AsyncOpenAI(
        api_key=issue_key(), base_url="http://gateway/v1", http_client=gateway, max_retries=0
    )
    await client.chat.completions.create(model="auto", messages=CHAT["messages"])
    await _wait_for_cached(redis)

    if stream:
        chunks = [
            chunk
            async for chunk in await client.chat.completions.create(
                model="auto",
                messages=CHAT["messages"],
                stream=True,
                stream_options={"include_usage": True},
            )
        ]
        text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
        assert chunks[-1].usage is not None
        assert chunks[-1].usage.total_tokens == 13
    else:
        completion = await client.chat.completions.create(model="auto", messages=CHAT["messages"])
        text = completion.choices[0].message.content or ""

    assert text == ANSWER_TEXT


@respx.mock
async def test_non_stream_answer_is_replayed_as_a_valid_stream(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_provider()
    await _ask(gateway, _auth(issue_key))
    await _wait_for_cached(redis)

    replay = await _ask(gateway, _auth(issue_key), stream=True)

    assert replay.headers["x-tomato-cache"] == CacheStatus.EXACT
    assert replay.headers["content-type"].startswith("text/event-stream")
    assert replay.text.endswith("data: [DONE]\n\n")
    assert all(event.endswith("\n\n") for event in replay.text.split("data: ")[1:])
    assert _streamed_text(replay) == ANSWER_TEXT
    assert all("usage" not in orjson.loads(event) for event in _events(replay)[:-1])


@respx.mock
async def test_streamed_answer_is_kept_and_served_as_json(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_provider()
    streamed = await _ask(gateway, _auth(issue_key), stream=True)
    await _wait_for_cached(redis)

    hit = await _ask(gateway, _auth(issue_key))

    assert streamed.headers["x-tomato-cache"] == CacheStatus.MISS
    assert hit.headers["x-tomato-cache"] == CacheStatus.EXACT
    assert hit.json()["choices"][0]["message"]["content"] == ANSWER_TEXT
    assert hit.json()["usage"]["total_tokens"] == 13
    assert provider.call_count == 1


@respx.mock
async def test_hindi_and_emoji_answer_is_replayed_unchanged(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    text = "आपका ऑर्डर 4521 रास्ते में है, लगभग दस मिनट में पहुँचेगा 🍕🛵 धन्यवाद!"
    _mock_provider(
        {**COMPLETION, "choices": [{**COMPLETION["choices"][0], "message": {"content": text}}]}
    )
    await _ask(gateway, _auth(issue_key))
    await _wait_for_cached(redis)

    replay = await _ask(gateway, _auth(issue_key), stream=True)

    assert _streamed_text(replay) == text


# Isolation and context


@respx.mock
async def test_another_teams_identical_question_is_not_served_from_the_cache(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_provider()
    other_team = TEAM.model_copy(update={"team_id": "team-2"})
    await redis.set(team_config_key("team-2"), other_team.model_dump_json())
    await _ask(gateway, _auth(issue_key))
    await _wait_for_cached(redis)

    other = await _ask(gateway, _auth(issue_key, team_id="team-2"))

    assert other.headers["x-tomato-cache"] == CacheStatus.MISS
    assert provider.call_count == 2


@respx.mock
@pytest.mark.parametrize(
    "change",
    [
        {
            "messages": [
                {"role": "system", "content": "Answer in Hindi."},
                {"role": "user", "content": QUESTION},
            ]
        },
        {
            "messages": [
                {"role": "user", "content": "Hi"},
                {"role": "assistant", "content": "Hello! How can I help?"},
                {"role": "user", "content": QUESTION},
            ]
        },
        {"headers": {"X-Tomato-Route": "support"}},
        {"messages": [{"role": "user", "content": "Where is order 4512?"}]},
    ],
    ids=["system-prompt", "earlier-turn", "route", "other-order-number"],
)
async def test_same_question_in_another_context_misses(
    gateway: httpx.AsyncClient,
    issue_key: Callable[..., str],
    redis: Redis,
    change: dict[str, Any],
) -> None:
    provider = _mock_provider()
    await _ask(gateway, _auth(issue_key))
    await _wait_for_cached(redis)

    other = await _ask(gateway, _auth(issue_key), **change)

    assert other.headers["x-tomato-cache"] == CacheStatus.MISS
    assert provider.call_count == 2


# Never cached


@respx.mock
@pytest.mark.parametrize(
    "extra",
    [
        {"tools": [{"type": "function", "function": {"name": "get_order"}}]},
        {"temperature": 0.9},
        {"response_format": {"type": "json_object"}},
        {"headers": {"X-Tomato-Cache-Control": "no-cache"}},
        {"headers": {"X-Tomato-Chaos": "fail-provider=anthropic"}},
    ],
    ids=["tools", "high-temperature", "json", "no-cache", "chaos"],
)
async def test_request_that_must_not_use_the_cache_is_never_read_or_written(
    cached_gateway: StartGateway,
    issue_key: Callable[..., str],
    redis: Redis,
    extra: dict[str, Any],
) -> None:
    # A JSON request is checked, so its answer must be JSON to be served at all.
    text = '{"status": "on the way"}' if "response_format" in extra else ANSWER_TEXT
    provider = _mock_provider(
        {**COMPLETION, "choices": [{**COMPLETION["choices"][0], "message": {"content": text}}]}
    )
    async with cached_gateway(test_hooks_enabled=True) as http:
        first = await _ask(http, _auth(issue_key), **dict(extra))
        await _settled(redis)
        second = await _ask(http, _auth(issue_key), **dict(extra))
        await _settled(redis)

    assert first.headers["x-tomato-cache"] == second.headers["x-tomato-cache"] == "bypass"
    assert provider.call_count == 2
    assert await _cached_keys(redis) == []


@respx.mock
async def test_route_with_the_cache_disabled_is_bypassed(
    cached_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_provider()
    no_cache = TEAM.model_copy(
        update={"routes": {"default": RoutePolicy(cache=CachePolicy(enabled=False))}}
    )
    async with cached_gateway(no_cache) as http:
        for _ in range(2):
            response = await _ask(http, _auth(issue_key))
            assert response.headers["x-tomato-cache"] == "bypass"
            await _settled(redis)

    assert provider.call_count == 2
    assert await _cached_keys(redis) == []


@respx.mock
async def test_entry_uses_the_route_ttl(
    cached_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_provider()
    short = TEAM.model_copy(
        update={"routes": {"default": RoutePolicy(cache=CachePolicy(ttl_s=120))}}
    )
    async with cached_gateway(short) as http:
        await _ask(http, _auth(issue_key))
        await _wait_for_cached(redis)

    (key,) = await _cached_keys(redis)
    assert 115 <= await redis.ttl(key) <= 120


@respx.mock
async def test_entry_that_expired_is_a_miss(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_provider()
    await _ask(gateway, _auth(issue_key))
    await _wait_for_cached(redis)
    (key,) = await _cached_keys(redis)
    await redis.pexpire(key, 1)
    await asyncio.sleep(0.05)

    again = await _ask(gateway, _auth(issue_key))

    assert again.headers["x-tomato-cache"] == CacheStatus.MISS
    assert provider.call_count == 2


@respx.mock
@pytest.mark.parametrize("stream", [False, True], ids=["non-stream", "stream"])
async def test_truncated_answer_is_not_kept(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis, *, stream: bool
) -> None:
    truncated = {
        **COMPLETION,
        "choices": [{**COMPLETION["choices"][0], "finish_reason": "length"}],
    }
    _mock_provider(truncated)

    response = await _ask(gateway, _auth(issue_key), stream=stream)
    await _settled(redis)

    assert response.status_code == 200
    assert await _cached_keys(redis) == []


@respx.mock
async def test_failed_request_is_not_kept(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(500))
    respx.post("https://anthropic.test/v1/messages").mock(return_value=httpx.Response(500))

    response = await _ask(gateway, _auth(issue_key))
    await _settled(redis)

    assert response.status_code == 503
    assert await _cached_keys(redis) == []


@respx.mock
async def test_interrupted_stream_is_not_kept(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    async def drops_midway() -> AsyncIterator[bytes]:
        yield _sse(_chunk({"role": "assistant", "content": "Order 4521 is"}), done=False)
        raise httpx.ReadError("connection reset")

    respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, content=drops_midway()))

    response = await _ask(gateway, _auth(issue_key), stream=True)
    await _settled(redis)

    assert "stream_interrupted" in response.text
    assert await _cached_keys(redis) == []


# Money and limits


@respx.mock
async def test_cache_hit_is_free_and_records_what_it_saved(
    cached_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_provider()
    budgeted = TEAM.model_copy(update={"budget": BudgetPolicy(limit_micro_inr=1_000_000)})
    async with cached_gateway(budgeted) as http:
        await _ask(http, _auth(issue_key))
        await _wait_for_cached(redis)
        await _settled(redis)
        spent_before = int(await redis.hget(_budget_key(), "spent_micro_inr") or 0)

        hit = await _ask(http, _auth(issue_key))
        await _settled(redis)

    assert hit.headers["x-tomato-cache"] == CacheStatus.EXACT
    assert spent_before == 13
    assert int(await redis.hget(_budget_key(), "spent_micro_inr") or 0) == 13
    assert await redis.hlen(_budget_key() + ":resv") == 0
    miss_trace, hit_trace = await _traces(redis, expected=2)
    assert (miss_trace.cache, miss_trace.cost_micro_inr) == (CacheStatus.MISS, 13)
    assert hit_trace.cache == CacheStatus.EXACT
    assert (hit_trace.cost_micro_inr, hit_trace.saved_micro_inr) == (0, 13)
    assert (hit_trace.attempts, hit_trace.served_provider) == ((), "")
    assert hit_trace.trace_id == hit.headers["x-tomato-trace-id"]


@respx.mock
async def test_bypassed_request_is_traced_as_bypass(
    gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_provider()

    await _ask(gateway, _auth(issue_key), headers={"X-Tomato-Cache-Control": "no-cache"})

    (trace,) = await _traces(redis, expected=1)
    assert trace.cache == CacheStatus.BYPASS


@respx.mock
async def test_rate_limited_request_is_refused_even_when_its_answer_is_cached(
    cached_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_provider()
    limited = TEAM.model_copy(update={"key_rpm": {"key-1": 1}})
    async with cached_gateway(limited) as http:
        await _ask(http, _auth(issue_key))
        await _wait_for_cached(redis)

        refused = await _ask(http, _auth(issue_key))

    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limit_exceeded"


@respx.mock
async def test_team_out_of_budget_gets_no_cached_answer(
    cached_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_provider()
    async with cached_gateway() as http:
        await _ask(http, _auth(issue_key))
        await _wait_for_cached(redis)
    broke = TEAM.model_copy(update={"version": 2, "budget": BudgetPolicy(limit_micro_inr=0)})

    async with cached_gateway(broke) as http:
        refused = await _ask(http, _auth(issue_key))

    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "budget_exceeded"


# Degradation


@respx.mock
async def test_requests_are_served_normally_when_the_cache_redis_is_down(
    cached_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_provider()
    async with cached_gateway(
        redis_cache_url="redis://127.0.0.1:1/0", redis_cache_timeout_s=0.2
    ) as http:
        responses = [await _ask(http, _auth(issue_key)) for _ in range(2)]

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.headers["x-tomato-cache"] for response in responses] == ["miss", "miss"]
    assert provider.call_count == 2


@respx.mock
async def test_without_a_cache_redis_no_cache_header_is_sent(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_provider()
    async with start_gateway(TEAM) as http:
        responses = [await _ask(http, _auth(issue_key)) for _ in range(2)]

    assert all("x-tomato-cache" not in response.headers for response in responses)
    assert provider.call_count == 2
