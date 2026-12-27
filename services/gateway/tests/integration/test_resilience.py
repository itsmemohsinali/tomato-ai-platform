"""M2 behaviour through the real API: chaos, retries, fallback, timeouts and the breaker."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import orjson
import pytest
import respx
from redis.asyncio import Redis

from tomato_common.projection import DEFAULT_ROUTE, RoutePolicy, RoutingStrategy, TeamConfig
from tomato_gateway.settings import BreakerSettings

pytestmark = pytest.mark.integration

OPENAI_URL = "https://openai.test/v1/chat/completions"
ANTHROPIC_URL = "https://anthropic.test/v1/messages"
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "Where is order 4521?"}]}
STREAM_CHAT = {**CHAT, "stream": True}
OPENAI_COMPLETION = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "model": "gpt-4.1-mini",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "From OpenAI."},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
}
ANTHROPIC_MESSAGE = {
    "id": "msg_1",
    "model": "claude-haiku-5-5",
    "stop_reason": "end_turn",
    "content": [{"type": "text", "text": "From Anthropic."}],
    "usage": {"input_tokens": 8, "output_tokens": 2},
}
OPENAI_CHUNK = {
    "id": "c1",
    "object": "chat.completion.chunk",
    "choices": [{"index": 0, "delta": {"content": "From OpenAI."}, "finish_reason": None}],
}
ANTHROPIC_EVENTS = [
    {"type": "message_start", "message": {"id": "m1", "model": "claude-haiku-5-5", "usage": {}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": "From Anthropic."},
    },
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}},
    {"type": "message_stop"},
]
StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]
TEAM = TeamConfig(version=1, team_id="team-1", org_id="org-1", is_active=True)
FAST_RETRIES = {"retry_backoff_base_s": 0.001, "retry_backoff_cap_s": 0.002}


def _auth(issue_key: Callable[..., str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_key()}"}


def _openai_sse(*chunks: dict[str, Any]) -> bytes:
    return b"".join(b"data: " + orjson.dumps(chunk) + b"\n\n" for chunk in chunks) + (
        b"data: [DONE]\n\n"
    )


def _anthropic_sse() -> bytes:
    return b"".join(
        f"event: {event['type']}\n".encode() + b"data: " + orjson.dumps(event) + b"\n\n"
        for event in ANTHROPIC_EVENTS
    )


def _mock_openai_ok() -> respx.Route:
    return respx.post(OPENAI_URL).mock(
        side_effect=lambda request: httpx.Response(
            200,
            content=_openai_sse(OPENAI_CHUNK)
            if orjson.loads(request.content).get("stream")
            else orjson.dumps(OPENAI_COMPLETION),
        )
    )


def _mock_anthropic_ok() -> respx.Route:
    return respx.post(ANTHROPIC_URL).mock(
        side_effect=lambda request: httpx.Response(
            200,
            content=_anthropic_sse()
            if orjson.loads(request.content).get("stream")
            else orjson.dumps(ANTHROPIC_MESSAGE),
        )
    )


def _status(code: int, **headers: str) -> httpx.Response:
    return httpx.Response(code, json={"error": {"message": f"upstream {code}"}}, headers=headers)


def _team(**policy: Any) -> TeamConfig:
    return TEAM.model_copy(update={"routes": {DEFAULT_ROUTE: RoutePolicy(**policy)}})


def _answer(response: httpx.Response) -> str:
    if response.headers["content-type"].startswith("text/event-stream"):
        chunks = [
            orjson.loads(line.removeprefix("data: "))
            for line in response.text.split("\n\n")
            if line.startswith("data: {")
        ]
        return "".join(
            c["choices"][0]["delta"].get("content") or "" for c in chunks if c.get("choices")
        )
    content: str = response.json()["choices"][0]["message"]["content"]
    return content


async def _breaker_keys(redis: Redis, provider: str) -> list[bytes]:
    return sorted([key async for key in redis.scan_iter(f"*{{{provider}}}*")])


async def _eventually[T](probe: Callable[[], Any], expected: T) -> None:
    """Breaker bookkeeping runs after the response, so tests wait for it briefly."""
    for _ in range(100):
        if await probe() == expected:
            return
        await asyncio.sleep(0.01)
    assert await probe() == expected


@pytest.fixture
async def chaos_gateway(start_gateway: StartGateway) -> AsyncIterator[httpx.AsyncClient]:
    async with start_gateway(test_hooks_enabled=True, **FAST_RETRIES) as http:
        yield http


# Chaos hook


@respx.mock
@pytest.mark.parametrize("payload", [CHAT, STREAM_CHAT], ids=["non-stream", "stream"])
@pytest.mark.parametrize(
    ("failed", "served", "answer"),
    [("openai", "anthropic", "From Anthropic."), ("anthropic", "openai", "From OpenAI.")],
)
async def test_chaos_on_a_provider_is_served_by_another_provider(
    chaos_gateway: httpx.AsyncClient,
    issue_key: Callable[..., str],
    redis: Redis,
    payload: dict[str, Any],
    failed: str,
    served: str,
    answer: str,
) -> None:
    routes = {"openai": _mock_openai_ok(), "anthropic": _mock_anthropic_ok()}

    response = await chaos_gateway.post(
        "/v1/chat/completions",
        json=payload,
        headers={**_auth(issue_key), "X-Tomato-Chaos": f"fail-provider={failed}"},
    )

    assert response.status_code == 200
    assert response.headers["x-tomato-provider"] == served
    assert response.headers["x-tomato-attempts"] == "1"
    assert _answer(response) == answer
    assert not routes[failed].called
    assert await _breaker_keys(redis, failed) == []


@respx.mock
async def test_chaos_on_every_provider_returns_503(
    chaos_gateway: httpx.AsyncClient, issue_key: Callable[..., str], redis: Redis
) -> None:
    openai, anthropic = _mock_openai_ok(), _mock_anthropic_ok()

    response = await chaos_gateway.post(
        "/v1/chat/completions",
        json=CHAT,
        headers={**_auth(issue_key), "X-Tomato-Chaos": "fail-provider=openai, Anthropic"},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "all_providers_unavailable"
    assert not openai.called and not anthropic.called
    assert await _breaker_keys(redis, "openai") == await _breaker_keys(redis, "anthropic") == []


@respx.mock
async def test_chaos_header_is_ignored_when_test_hooks_are_off(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    _mock_openai_ok()

    response = await client.post(
        "/v1/chat/completions",
        json=CHAT,
        headers={**_auth(issue_key), "X-Tomato-Chaos": "fail-provider=openai"},
    )

    assert response.headers["x-tomato-provider"] == "openai"


# Retries and fallback


@respx.mock
async def test_one_server_error_is_retried_on_the_same_provider_without_fallback(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    openai = respx.post(OPENAI_URL).mock(
        side_effect=[_status(503), httpx.Response(200, json=OPENAI_COMPLETION)]
    )
    anthropic = _mock_anthropic_ok()

    async with start_gateway(**FAST_RETRIES) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.status_code == 200
    assert response.headers["x-tomato-provider"] == "openai"
    assert response.headers["x-tomato-attempts"] == "2"
    assert openai.call_count == 2
    assert not anthropic.called


@respx.mock
@pytest.mark.parametrize("payload", [CHAT, STREAM_CHAT], ids=["non-stream", "stream"])
async def test_repeated_server_errors_fall_back_to_the_next_provider(
    start_gateway: StartGateway, issue_key: Callable[..., str], payload: dict[str, Any]
) -> None:
    openai = respx.post(OPENAI_URL).mock(return_value=_status(502))
    _mock_anthropic_ok()

    async with start_gateway(**FAST_RETRIES) as gateway:
        response = await gateway.post(
            "/v1/chat/completions", json=payload, headers=_auth(issue_key)
        )

    assert response.status_code == 200
    assert response.headers["x-tomato-provider"] == "anthropic"
    assert response.headers["x-tomato-attempts"] == "3"
    assert _answer(response) == "From Anthropic."
    assert openai.call_count == 2


@respx.mock
async def test_rate_limit_falls_back_at_once_and_cools_the_provider_down(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    openai = respx.post(OPENAI_URL).mock(return_value=_status(429, **{"Retry-After": "7"}))
    _mock_anthropic_ok()

    async with start_gateway(**FAST_RETRIES) as gateway:
        first = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        await _eventually(lambda: redis.exists("cooldown:{openai}"), 1)
        second = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert first.headers["x-tomato-provider"] == "anthropic"
    assert first.headers["x-tomato-attempts"] == "2"
    assert second.headers["x-tomato-attempts"] == "1"
    assert openai.call_count == 1
    assert 6_000 < await redis.pttl("cooldown:{openai}") <= 7_000
    assert await redis.exists("cb:{openai}:win", "cb:{openai}") == 0


@respx.mock
@pytest.mark.parametrize("payload", [CHAT, STREAM_CHAT], ids=["non-stream", "stream"])
async def test_provider_too_slow_to_answer_falls_back_without_retrying_it(
    start_gateway: StartGateway, issue_key: Callable[..., str], payload: dict[str, Any]
) -> None:
    calls: list[httpx.Request] = []

    async def hang(request: httpx.Request) -> httpx.Response:
        calls.append(request)  # respx only counts calls that return, and this one is cancelled
        await asyncio.sleep(5)
        return httpx.Response(200, json=OPENAI_COMPLETION)

    respx.post(OPENAI_URL).mock(side_effect=hang)
    _mock_anthropic_ok()
    team = _team(per_attempt_timeout_ms=200, ttft_timeout_ms=200, total_deadline_ms=5_000)

    async with start_gateway(team=team, **FAST_RETRIES) as gateway:
        started = time.monotonic()
        response = await gateway.post(
            "/v1/chat/completions", json=payload, headers=_auth(issue_key)
        )

    assert response.status_code == 200
    assert response.headers["x-tomato-provider"] == "anthropic"
    assert len(calls) == 1
    assert time.monotonic() - started < 1.5


@respx.mock
async def test_total_deadline_is_never_exceeded_across_attempts(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    respx.post(OPENAI_URL).mock(side_effect=hang)
    respx.post(ANTHROPIC_URL).mock(side_effect=hang)
    team = _team(per_attempt_timeout_ms=250, ttft_timeout_ms=250, total_deadline_ms=400)

    async with start_gateway(team=team, **FAST_RETRIES) as gateway:
        started = time.monotonic()
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        elapsed = time.monotonic() - started

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "deadline_exceeded"
    assert elapsed < 0.4 + 0.3


@respx.mock
async def test_bad_request_is_returned_without_fallback_or_breaker_change(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(OPENAI_URL).mock(return_value=_status(400))
    anthropic = _mock_anthropic_ok()

    async with start_gateway(**FAST_RETRIES) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        await asyncio.sleep(0.05)

    assert response.status_code == 400
    assert not anthropic.called
    assert await _breaker_keys(redis, "openai") == []


@respx.mock
async def test_prompt_too_long_moves_to_a_model_with_a_larger_context_window(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(
            400, json={"error": {"code": "context_length_exceeded", "message": "too long"}}
        )
    )
    _mock_anthropic_ok()

    async with start_gateway(**FAST_RETRIES) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.status_code == 200
    assert response.headers["x-tomato-provider"] == "anthropic"


@respx.mock
async def test_rejected_gateway_credentials_fall_back_to_another_provider(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    openai = respx.post(OPENAI_URL).mock(return_value=_status(401))
    _mock_anthropic_ok()

    async with start_gateway(**FAST_RETRIES) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.headers["x-tomato-provider"] == "anthropic"
    assert openai.call_count == 1


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "Your credit balance is too low to access the API."),
        (404, "This model is no longer available to new users."),
    ],
)
@respx.mock
async def test_no_credit_or_a_retired_model_falls_back_to_another_provider(
    start_gateway: StartGateway, issue_key: Callable[..., str], status: int, message: str
) -> None:
    openai = respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(status, json={"error": {"message": message}})
    )
    _mock_anthropic_ok()

    async with start_gateway(**FAST_RETRIES) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.status_code == 200
    assert response.headers["x-tomato-provider"] == "anthropic"
    assert openai.call_count == 1


@respx.mock
async def test_the_preferred_provider_is_asked_first_and_the_others_back_it_up(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    _mock_openai_ok()
    anthropic = _mock_anthropic_ok()

    async with start_gateway(preferred_provider="anthropic", **FAST_RETRIES) as gateway:
        first = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        anthropic.mock(return_value=_status(429))
        second = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert first.headers["x-tomato-provider"] == "anthropic"
    assert second.headers["x-tomato-provider"] == "openai"


@respx.mock
async def test_rejected_credentials_everywhere_return_502(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    respx.post(OPENAI_URL).mock(return_value=_status(401))
    respx.post(ANTHROPIC_URL).mock(return_value=_status(403))

    async with start_gateway(**FAST_RETRIES) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "provider_error"


@respx.mock
async def test_max_attempts_bounds_network_calls(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    openai = respx.post(OPENAI_URL).mock(return_value=_status(500))
    anthropic = respx.post(ANTHROPIC_URL).mock(return_value=_status(500))

    async with start_gateway(team=_team(max_attempts=3), **FAST_RETRIES) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.status_code == 503
    assert openai.call_count + anthropic.call_count == 3


@respx.mock
async def test_failure_after_first_chunk_ends_stream_without_content_from_another_provider(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    async def drops_midway() -> AsyncIterator[bytes]:
        yield _openai_sse(OPENAI_CHUNK).removesuffix(b"data: [DONE]\n\n")
        raise httpx.ReadError("connection reset")

    respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, content=drops_midway()))
    anthropic = _mock_anthropic_ok()

    async with start_gateway(**FAST_RETRIES) as gateway:
        response = await gateway.post(
            "/v1/chat/completions", json=STREAM_CHAT, headers=_auth(issue_key)
        )
        await _eventually(lambda: redis.hget("cb:{openai}", "consecutive_failures"), b"1")

    frames = response.text.split("\n\n")
    assert response.status_code == 200
    assert _answer(response) == "From OpenAI."
    assert '"stream_interrupted"' in frames[-3]
    assert frames[-2] == "data: [DONE]"
    assert not anthropic.called


# Routes


@respx.mock
async def test_route_header_selects_that_routes_policy(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    _mock_openai_ok()
    _mock_anthropic_ok()
    best = RoutePolicy(
        strategy=RoutingStrategy.BEST_QUALITY, candidates=("anthropic/claude-haiku-5-5",)
    )
    team = TEAM.model_copy(update={"routes": {DEFAULT_ROUTE: RoutePolicy(), "refund-agent": best}})

    async with start_gateway(team=team) as gateway:
        default = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        refund = await gateway.post(
            "/v1/chat/completions",
            json=CHAT,
            headers={**_auth(issue_key), "X-Tomato-Route": "refund-agent"},
        )

    assert default.headers["x-tomato-provider"] == "openai"
    assert refund.headers["x-tomato-provider"] == "anthropic"


async def test_unknown_route_is_rejected_with_400(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    response = await client.post(
        "/v1/chat/completions",
        json=CHAT,
        headers={**_auth(issue_key), "X-Tomato-Route": "nope"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["param"] == "X-Tomato-Route"


@respx.mock
async def test_strict_model_does_not_fall_back_to_another_model(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    respx.post(OPENAI_URL).mock(return_value=_status(503))
    anthropic = _mock_anthropic_ok()

    async with start_gateway(team=_team(strict_model=True), **FAST_RETRIES) as gateway:
        response = await gateway.post(
            "/v1/chat/completions",
            json={**CHAT, "model": "gpt-4.1-mini"},
            headers=_auth(issue_key),
        )

    assert response.status_code == 503
    assert not anthropic.called


# Circuit breaker through the API


TRIP_FAST = BreakerSettings(
    min_calls=100, consecutive_failures=2, cooldown_ms=200, probe_successes=2
)


@respx.mock
async def test_breaker_opened_on_one_replica_is_honoured_by_another(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    openai = respx.post(OPENAI_URL).mock(return_value=_status(503))
    _mock_anthropic_ok()

    async with (
        start_gateway(breaker=TRIP_FAST, **FAST_RETRIES) as replica_a,
        start_gateway(breaker=TRIP_FAST, **FAST_RETRIES) as replica_b,
    ):
        first = await replica_a.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        await _eventually(lambda: redis.exists("cb:{openai}:open"), 1)
        second = await replica_b.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert first.headers["x-tomato-provider"] == second.headers["x-tomato-provider"] == "anthropic"
    assert openai.call_count == 2
    assert second.headers["x-tomato-attempts"] == "1"


@respx.mock
async def test_half_open_probes_close_the_breaker_once_the_provider_recovers(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    openai = respx.post(OPENAI_URL).mock(return_value=_status(503))
    _mock_anthropic_ok()

    async with start_gateway(breaker=TRIP_FAST, **FAST_RETRIES) as gateway:
        await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        await _eventually(lambda: redis.exists("cb:{openai}:open"), 1)
        openai.mock(return_value=httpx.Response(200, json=OPENAI_COMPLETION))
        await _eventually(lambda: redis.exists("cb:{openai}:open"), 0)

        providers = []
        for _ in range(2):
            response = await gateway.post(
                "/v1/chat/completions", json=CHAT, headers=_auth(issue_key)
            )
            providers.append(response.headers["x-tomato-provider"])
            await _eventually(lambda: redis.exists("cb:{openai}:probe"), 0)
        await _eventually(lambda: redis.exists("cb:{openai}"), 0)

    assert providers == ["openai", "openai"]
