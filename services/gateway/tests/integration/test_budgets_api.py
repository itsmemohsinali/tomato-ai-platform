"""M3 behaviour through the real API: per-key rate limits, team budgets, usage accounting."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any

import httpx
import orjson
import pytest
import respx
from redis.asyncio import Redis

from tomato_common.projection import BudgetPolicy, TeamConfig
from tomato_gateway.limits import BudgetPeriod

pytestmark = pytest.mark.integration

OPENAI_URL = "https://openai.test/v1/chat/completions"
ANTHROPIC_URL = "https://anthropic.test/v1/messages"
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "Where is order 4521?"}]}
STREAM_CHAT = {**CHAT, "stream": True}
# The test catalog prices OpenAI at 1 micro-INR per token, so this answer costs 13.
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
StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]
TEAM = TeamConfig(version=1, team_id="team-1", org_id="org-1", is_active=True)


def _team(**fields: Any) -> TeamConfig:
    return TEAM.model_copy(update=fields)


def _auth(issue_key: Callable[..., str], key_id: str = "key-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_key(key_id=key_id)}"}


def _budget_key() -> str:
    return f"budget:{{team-1}}:{BudgetPeriod.containing(datetime.now(UTC)).name}"


def _openai_sse(*chunks: dict[str, Any]) -> bytes:
    events = b"".join(b"data: " + orjson.dumps(chunk) + b"\n\n" for chunk in chunks)
    return events + b"data: [DONE]\n\n"


def _text_chunk(text: str) -> dict[str, Any]:
    return {
        "id": "c1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }


def _mock_openai_ok() -> respx.Route:
    usage_chunk = {
        "id": "c1",
        "object": "chat.completion.chunk",
        "choices": [],
        "usage": OPENAI_USAGE,
    }
    return respx.post(OPENAI_URL).mock(
        side_effect=lambda request: httpx.Response(
            200,
            content=_openai_sse(_text_chunk("Hi."), usage_chunk)
            if orjson.loads(request.content).get("stream")
            else orjson.dumps(OPENAI_COMPLETION),
        )
    )


async def _eventually(probe: Callable[[], Any], expected: Any) -> None:
    """Settlement runs after the response, so tests wait for it briefly."""
    for _ in range(200):
        if await probe() == expected:
            return
        await asyncio.sleep(0.01)
    assert await probe() == expected


async def _spent(redis: Redis) -> int:
    return int(await redis.hget(_budget_key(), "spent_micro_inr") or 0)


async def _reservations(redis: Redis) -> int:
    return int(await redis.hlen(_budget_key() + ":resv"))


@pytest.fixture
async def limited_gateway(start_gateway: StartGateway) -> AsyncIterator[httpx.AsyncClient]:
    async with start_gateway(team=_team(key_rpm={"key-1": 2})) as http:
        yield http


# Rate limits


@respx.mock
async def test_rpm_limit_rejects_third_request_within_minute_with_429(
    limited_gateway: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    _mock_openai_ok()
    headers = _auth(issue_key)

    first = await limited_gateway.post("/v1/chat/completions", json=CHAT, headers=headers)
    second = await limited_gateway.post("/v1/chat/completions", json=STREAM_CHAT, headers=headers)
    third = await limited_gateway.post("/v1/chat/completions", json=CHAT, headers=headers)

    assert (first.status_code, second.status_code, third.status_code) == (200, 200, 429)
    assert first.headers["X-RateLimit-Limit-Requests"] == "2"
    assert first.headers["X-RateLimit-Remaining-Requests"] == "1"
    assert second.headers["X-RateLimit-Remaining-Requests"] == "0"
    assert third.json() == {
        "error": {
            "message": "Rate limit of 2 requests/min exceeded for this API key. "
            f"Retry after {third.headers['Retry-After']}s.",
            "type": "rate_limit_error",
            "param": None,
            "code": "rate_limit_exceeded",
        }
    }
    assert 1 <= int(third.headers["Retry-After"]) <= 30
    assert third.headers["X-RateLimit-Remaining-Requests"] == "0"


@respx.mock
async def test_another_key_of_the_same_team_has_its_own_counter(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    _mock_openai_ok()
    team = _team(key_rpm={"key-1": 1, "key-2": 1})

    async with start_gateway(team=team) as gateway:
        first = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        other = await gateway.post(
            "/v1/chat/completions", json=CHAT, headers=_auth(issue_key, "key-2")
        )

    assert (first.status_code, other.status_code) == (200, 200)


@respx.mock
async def test_rate_limit_is_shared_by_gateway_replicas(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    _mock_openai_ok()
    team = _team(key_rpm={"key-1": 1})

    async with start_gateway(team=team) as replica_a, start_gateway(team=team) as replica_b:
        first = await replica_a.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        second = await replica_b.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert (first.status_code, second.status_code) == (200, 429)


# Budgets


@respx.mock
async def test_tiny_budget_serves_until_spent_then_refuses_with_429(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai_ok()
    team = _team(budget=BudgetPolicy(limit_micro_inr=30))
    statuses = []

    async with start_gateway(team=team) as gateway:
        for _ in range(4):
            response = await gateway.post(
                "/v1/chat/completions", json=CHAT, headers=_auth(issue_key)
            )
            statuses.append(response.status_code)
            await _eventually(lambda: _reservations(redis), 0)

    assert statuses == [200, 200, 200, 429]
    assert response.json()["error"]["code"] == "budget_exceeded"
    assert response.json()["error"]["type"] == "insufficient_quota"
    assert (
        "Monthly budget of ₹0.00003 for this team is used up" in response.json()["error"]["message"]
    )
    assert int(response.headers["Retry-After"]) > 0
    # Three answers at 13 each: the third started with 4 left, the documented overshoot.
    assert await _spent(redis) == 39


@respx.mock
async def test_zero_budget_refuses_the_very_first_request(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_openai_ok()

    async with start_gateway(team=_team(budget=BudgetPolicy(limit_micro_inr=0))) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "budget_exceeded"
    assert not provider.called


@respx.mock
async def test_concurrent_requests_never_overspend_beyond_one_request(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai_ok()
    limit = 100
    payload = {**CHAT, "max_tokens": 4}

    async with start_gateway(team=_team(budget=BudgetPolicy(limit_micro_inr=limit))) as gateway:
        responses = await asyncio.gather(
            *(
                gateway.post("/v1/chat/completions", json=payload, headers=_auth(issue_key))
                for _ in range(20)
            )
        )
        await _eventually(lambda: _reservations(redis), 0)

    served = [r for r in responses if r.status_code == 200]
    refused = [r for r in responses if r.status_code != 200]
    assert served
    assert [r.json()["error"]["code"] for r in refused] == ["budget_exceeded"] * len(refused), [
        (r.status_code, r.text) for r in refused
    ]
    # Every served answer is charged exactly; only the request holding the last slice can go
    # past the limit, and by at most its own cost.
    assert await _spent(redis) == 13 * len(served)
    assert await _spent(redis) <= limit + 13


@respx.mock
@pytest.mark.parametrize("payload", [CHAT, STREAM_CHAT], ids=["non-stream", "stream"])
async def test_settled_cost_equals_provider_usage_times_prices(
    start_gateway: StartGateway,
    issue_key: Callable[..., str],
    redis: Redis,
    payload: dict[str, Any],
) -> None:
    _mock_openai_ok()

    async with start_gateway(team=_team(budget=BudgetPolicy(limit_micro_inr=10_000))) as gateway:
        response = await gateway.post(
            "/v1/chat/completions", json=payload, headers=_auth(issue_key)
        )
        await _eventually(lambda: _spent(redis), 13)

    assert response.status_code == 200
    assert await redis.hget(_budget_key(), "spent_tokens") == b"13"


@respx.mock
async def test_client_sees_provider_usage_unchanged(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    _mock_openai_ok()

    async with start_gateway() as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))

    assert response.json()["usage"] == OPENAI_USAGE


@respx.mock
async def test_reservation_is_released_without_charge_when_every_provider_fails(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(503))
    respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(503))
    team = _team(budget=BudgetPolicy(limit_micro_inr=10_000))

    async with start_gateway(team=team, retry_backoff_base_s=0.001) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        await _eventually(lambda: _reservations(redis), 0)

    assert response.status_code == 503
    assert await _spent(redis) == 0


@respx.mock
async def test_reservation_is_released_without_charge_on_a_provider_400(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(400, json={"error": {"message": "bad"}})
    )

    async with start_gateway(team=_team(budget=BudgetPolicy(limit_micro_inr=10_000))) as gateway:
        response = await gateway.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key))
        await _eventually(lambda: _reservations(redis), 0)

    assert response.status_code == 400
    assert await _spent(redis) == 0


@respx.mock
async def test_interrupted_stream_is_charged_from_the_text_already_sent(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    async def drops_midway() -> AsyncIterator[bytes]:
        yield _openai_sse(_text_chunk("x" * 40)).removesuffix(b"data: [DONE]\n\n")
        raise httpx.ReadError("connection reset")

    respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, content=drops_midway()))

    async with start_gateway(team=_team(budget=BudgetPolicy(limit_micro_inr=10_000))) as gateway:
        response = await gateway.post(
            "/v1/chat/completions", json=STREAM_CHAT, headers=_auth(issue_key)
        )
        await _eventually(lambda: _reservations(redis), 0)

    assert '"stream_interrupted"' in response.text
    # 20-character prompt (5 tokens) and 40 relayed characters (10 tokens) at 1 micro-INR each.
    assert await _spent(redis) == 15
