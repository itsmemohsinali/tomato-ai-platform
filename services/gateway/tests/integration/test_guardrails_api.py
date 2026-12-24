"""Guardrails seen through the chat endpoint (M5a "done when"): personal data is redacted
before any provider, blocked topics are refused, and JSON answers are checked and repaired."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any

import httpx
import orjson
import pytest
import respx
from openai import AsyncOpenAI
from prometheus_client import REGISTRY
from redis.asyncio import Redis

from tomato_common.pii import verhoeff_is_valid
from tomato_common.projection import (
    BudgetPolicy,
    GuardrailPolicy,
    PiiMode,
    RoutePolicy,
    TeamConfig,
)
from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, SchemaResult, TraceEvent
from tomato_gateway.limits import BudgetPeriod

pytestmark = pytest.mark.integration

OPENAI_URL = "https://openai.test/v1/chat/completions"
ANTHROPIC_URL = "https://anthropic.test/v1/messages"
# OpenAI costs 1 micro-INR per token in the test catalog: one answer costs 13.
USAGE = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
TEAM = TeamConfig(version=1, team_id="team-1", org_id="org-1", is_active=True)
ORDER_SCHEMA = {
    "type": "object",
    "properties": {"order_id": {"type": "string"}, "status": {"type": "string"}},
    "required": ["order_id", "status"],
    "additionalProperties": False,
}
JSON_SCHEMA_FORMAT = {
    "type": "json_schema",
    "json_schema": {"name": "order", "schema": ORDER_SCHEMA},
}
VALID_ANSWER = '{"order_id": "4521", "status": "on the way"}'
INVALID_ANSWER = '{"order_id": 4521}'
StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


def _aadhaar(first_eleven: str) -> str:
    return next(
        f"{first_eleven}{d}" for d in "0123456789" if verhoeff_is_valid(f"{first_eleven}{d}")
    )


AADHAAR = _aadhaar("23456789012")
PERSONAL = (
    f"Call me on +91 98765 43210 or mail Asha@Example.com. "
    f"My Aadhaar is {AADHAAR[:4]} {AADHAAR[4:8]} {AADHAAR[8:]} and PAN ABCPE1234F."
)
REDACTED = "Call me on [PHONE_1] or mail [EMAIL_1]. My Aadhaar is [AADHAAR_1] and PAN [PAN_1]."


def _team(**route_fields: Any) -> TeamConfig:
    return TEAM.model_copy(update={"routes": {"default": RoutePolicy(**route_fields)}})


def _auth(issue_key: Callable[..., str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_key()}"}


def _chat(content: str, **extra: Any) -> dict[str, Any]:
    return {"model": "auto", "messages": [{"role": "user", "content": content}], **extra}


def _completion(text: str, usage: dict[str, int] = USAGE) -> dict[str, Any]:
    return {
        "id": "chatcmpl-provider",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4.1-mini",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
        ],
        "usage": usage,
    }


def _sse(text: str) -> bytes:
    chunks = [
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "gpt-4.1-mini",
            "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}],
        },
        {"id": "c1", "object": "chat.completion.chunk", "choices": [], "usage": USAGE},
    ]
    return b"".join(b"data: " + orjson.dumps(c) + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"


def _sent(route: respx.Route, call: int = 0) -> dict[str, Any]:
    return orjson.loads(route.calls[call].request.content)  # type: ignore[no-any-return]


def _mock_openai(*answers: str) -> respx.Route:
    """OpenAI giving the answers in turn, the last one again once they run out."""
    replies = list(answers)

    def reply(request: httpx.Request) -> httpx.Response:
        text = replies.pop(0) if len(replies) > 1 else replies[0]
        if orjson.loads(request.content).get("stream"):
            return httpx.Response(200, content=_sse(text))
        return httpx.Response(200, content=orjson.dumps(_completion(text)))

    return respx.post(OPENAI_URL).mock(side_effect=reply)


def _mock_echo() -> respx.Route:
    """OpenAI repeating the last user message, as a model asked to repeat it would."""

    def reply(request: httpx.Request) -> httpx.Response:
        text = orjson.loads(request.content)["messages"][-1]["content"]
        return httpx.Response(200, content=orjson.dumps(_completion(text)))

    return respx.post(OPENAI_URL).mock(side_effect=reply)


async def _traces(redis: Redis, expected: int = 1) -> list[TraceEvent]:
    for _ in range(200):
        if await redis.xlen(TRACE_STREAM) >= expected:
            break
        await asyncio.sleep(0.01)
    entries = await redis.xrange(TRACE_STREAM)
    events = [TraceEvent.decode(fields[TRACE_FIELD.encode()]) for _, fields in entries]
    return sorted(events, key=lambda event: event.ts)


def _budget_key() -> str:
    return f"budget:{{team-1}}:{BudgetPeriod.containing(datetime.now(UTC)).name}"


async def _spent(redis: Redis) -> int:
    for _ in range(200):
        if not await redis.hlen(_budget_key() + ":resv"):
            break
        await asyncio.sleep(0.01)
    return int(await redis.hget(_budget_key(), "spent_micro_inr") or 0)


async def _rpm_slots_used(redis: Redis) -> int:
    return sum([await redis.zcard(key) async for key in redis.scan_iter("rpm:*")])


@pytest.fixture
def gateway(start_gateway: StartGateway, redis_url: str) -> StartGateway:
    """A gateway with the cache on, test hooks on, and timeouts the local Redis can meet."""

    def start(team: TeamConfig = TEAM, **overrides: Any) -> Any:
        settings = {
            "redis_cache_url": redis_url,
            "redis_cache_timeout_s": 2.0,
            "trace_emit_timeout_s": 2.0,
            "retry_backoff_base_s": 0.001,
            "retry_backoff_cap_s": 0.002,
            "test_hooks_enabled": True,
            **overrides,
        }
        return start_gateway(team, **settings)

    return start


# Personal data


@respx.mock
@pytest.mark.parametrize("stream", [False, True], ids=["plain", "streamed"])
async def test_provider_receives_placeholders_only(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis, stream: bool
) -> None:
    provider = _mock_openai("Noted.")

    async with gateway() as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat(PERSONAL, stream=stream, user="asha@example.com"),
            headers=_auth(issue_key),
        )

    assert response.status_code == 200
    sent = _sent(provider)
    assert sent["messages"][0]["content"] == REDACTED
    assert sent["user"] == "[EMAIL_1]"
    assert "98765" not in provider.calls[0].request.content.decode()
    trace = (await _traces(redis))[0]
    assert trace.pii_counts == {"phone": 1, "email": 1, "aadhaar": 1, "pan": 1}


@respx.mock
async def test_asking_for_the_number_back_returns_the_placeholder(
    gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    _mock_echo()

    async with gateway() as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat("Repeat my phone number: 9876543210"),
            headers=_auth(issue_key),
        )

    assert (
        response.json()["choices"][0]["message"]["content"] == "Repeat my phone number: [PHONE_1]"
    )


@respx.mock
async def test_block_mode_refuses_without_a_provider_call_or_rate_limit_slot(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_openai("Noted.")
    team = _team(guardrails=GuardrailPolicy(pii_mode=PiiMode.BLOCK)).model_copy(
        update={"key_rpm": {"key-1": 5}}
    )

    async with gateway(team) as http:
        response = await http.post(
            "/v1/chat/completions", json=_chat(PERSONAL), headers=_auth(issue_key)
        )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "pii_detected"
    assert "aadhaar, email, pan, phone" in error["message"]
    assert "98765" not in response.text
    assert not provider.called
    assert await _rpm_slots_used(redis) == 0
    trace = (await _traces(redis))[0]
    assert (trace.status_code, trace.error_code) == (400, "pii_detected")
    assert trace.pii_counts["phone"] == 1


@respx.mock
async def test_requests_differing_only_in_the_phone_number_share_one_cache_entry(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_echo()

    async with gateway() as http:
        first = await http.post(
            "/v1/chat/completions", json=_chat("Call 9876543210"), headers=_auth(issue_key)
        )
        for _ in range(200):
            if [key async for key in redis.scan_iter("cache:x:*")]:
                break
            await asyncio.sleep(0.01)
        second = await http.post(
            "/v1/chat/completions", json=_chat("Call 9123456780"), headers=_auth(issue_key)
        )

    assert provider.call_count == 1
    assert second.headers["x-tomato-cache"] == "exact"
    assert first.json()["choices"][0]["message"]["content"] == "Call [PHONE_1]"
    assert second.json()["choices"][0]["message"]["content"] == "Call [PHONE_1]"


# Blocked topics


@respx.mock
async def test_blocked_topic_is_refused_before_any_cost_and_traced(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_openai("Noted.")
    team = TEAM.model_copy(
        update={"blocked_topics": ("Politics",), "budget": BudgetPolicy(limit_micro_inr=1_000)}
    )

    async with gateway(team) as http:
        refused = await http.post(
            "/v1/chat/completions",
            json=_chat("What do you think about POLITICS today?"),
            headers=_auth(issue_key),
        )
        served = await http.post(
            "/v1/chat/completions", json=_chat("Where is order 4521?"), headers=_auth(issue_key)
        )

    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "blocked_topic"
    assert "Politics" in refused.json()["error"]["message"]
    assert served.status_code == 200
    assert provider.call_count == 1
    assert await _spent(redis) == 13
    traces = await _traces(redis, expected=2)
    assert [(t.status_code, t.blocked_topic) for t in traces] == [(400, "Politics"), (200, "")]


@respx.mock
async def test_newly_blocked_topic_applies_and_its_cached_answer_is_not_served(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    """The control plane re-publishes the team; a gateway reading the new config refuses
    at once, even though an answer to the same question is still in the cache."""
    provider = _mock_openai("Cricket is a bat-and-ball game.")
    question = _chat("Tell me about cricket")

    async with gateway() as http:
        first = await http.post("/v1/chat/completions", json=question, headers=_auth(issue_key))
    for _ in range(200):
        if [key async for key in redis.scan_iter("cache:x:*")]:
            break
        await asyncio.sleep(0.01)
    updated = TEAM.model_copy(update={"version": 2, "blocked_topics": ("cricket",)})
    async with gateway(updated) as http:
        second = await http.post("/v1/chat/completions", json=question, headers=_auth(issue_key))

    assert first.status_code == 200
    assert second.status_code == 400
    assert second.json()["error"]["code"] == "blocked_topic"
    assert provider.call_count == 1


# JSON output


@respx.mock
async def test_valid_json_answer_takes_one_call(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_openai(VALID_ANSWER)

    async with gateway() as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat("Order 4521?", response_format=JSON_SCHEMA_FORMAT),
            headers=_auth(issue_key),
        )

    assert response.status_code == 200
    assert response.headers["x-tomato-schema"] == "valid"
    assert orjson.loads(response.json()["choices"][0]["message"]["content"]) == {
        "order_id": "4521",
        "status": "on the way",
    }
    assert provider.call_count == 1
    assert (await _traces(redis))[0].schema_result is SchemaResult.VALID


@respx.mock
async def test_invalid_then_valid_answer_is_repaired_and_both_calls_are_billed(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_openai(INVALID_ANSWER, f"```json\n{VALID_ANSWER}\n```")
    team = TEAM.model_copy(update={"budget": BudgetPolicy(limit_micro_inr=1_000_000)})

    async with gateway(team) as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat("Order 4521?", response_format=JSON_SCHEMA_FORMAT),
            headers=_auth(issue_key),
        )

    assert response.status_code == 200
    assert response.headers["x-tomato-schema"] == "repaired"
    assert response.json()["choices"][0]["message"]["content"] == VALID_ANSWER
    usage = response.json()["usage"]
    assert (usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"]) == (
        18,
        8,
        26,
    )
    assert provider.call_count == 2
    repair = _sent(provider, 1)
    assert repair["temperature"] == 0
    assert repair["messages"][-2] == {"role": "assistant", "content": INVALID_ANSWER}
    assert "$.order_id" in repair["messages"][-1]["content"]
    assert await _spent(redis) == 26
    trace = (await _traces(redis))[0]
    assert trace.schema_result is SchemaResult.REPAIRED
    assert trace.cost_micro_inr == 26
    assert (trace.prompt_tokens, trace.completion_tokens) == (18, 8)
    assert [attempt.outcome for attempt in trace.attempts] == ["succeeded", "succeeded"]


@respx.mock
async def test_answer_invalid_after_repair_is_a_422_and_both_calls_are_billed(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_openai(INVALID_ANSWER)
    team = TEAM.model_copy(update={"budget": BudgetPolicy(limit_micro_inr=1_000_000)})

    async with gateway(team) as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat("Order 4521?", response_format=JSON_SCHEMA_FORMAT),
            headers=_auth(issue_key),
        )

    assert response.status_code == 422
    error = response.json()["error"]
    assert (error["type"], error["code"]) == ("invalid_response_error", "schema_validation_failed")
    assert "still invalid after one repair" in error["message"]
    assert "$.order_id" in error["message"]
    assert provider.call_count == 2
    assert await _spent(redis) == 26
    trace = (await _traces(redis))[0]
    assert (trace.status_code, trace.schema_result) == (422, SchemaResult.FAILED)


@respx.mock
async def test_repair_that_cannot_be_made_is_a_422(
    gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    calls = 0

    def first_answer_then_outage(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, content=orjson.dumps(_completion(INVALID_ANSWER)))
        return httpx.Response(503)

    respx.post(OPENAI_URL).mock(side_effect=first_answer_then_outage)
    anthropic = respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(503))

    async with gateway() as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat("Order 4521?", response_format=JSON_SCHEMA_FORMAT),
            headers=_auth(issue_key),
        )

    assert response.status_code == 422
    assert "the repair call could not be made" in response.json()["error"]["message"]
    assert anthropic.called


@respx.mock
async def test_route_with_repair_off_refuses_without_a_second_call(
    gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_openai(INVALID_ANSWER, VALID_ANSWER)

    async with gateway(_team(guardrails=GuardrailPolicy(schema_repair=False))) as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat("Order 4521?", response_format=JSON_SCHEMA_FORMAT),
            headers=_auth(issue_key),
        )

    assert response.status_code == 422
    assert "repair is turned off for this route" in response.json()["error"]["message"]
    assert provider.call_count == 1


@respx.mock
async def test_broken_schema_is_refused_before_any_provider_call(
    gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_openai(VALID_ANSWER)
    broken = {"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "nope"}}}

    async with gateway() as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat("Order 4521?", response_format=broken),
            headers=_auth(issue_key),
        )

    assert response.status_code == 400
    assert response.json()["error"]["param"] == "response_format"
    assert not provider.called


@respx.mock
@pytest.mark.parametrize("include_usage", [False, True], ids=["no-usage", "usage"])
async def test_streamed_json_request_gets_the_repaired_answer_replayed(
    gateway: StartGateway, issue_key: Callable[..., str], include_usage: bool
) -> None:
    provider = _mock_openai(INVALID_ANSWER, VALID_ANSWER)
    options = {"stream_options": {"include_usage": True}} if include_usage else {}

    async with gateway() as http:
        client = AsyncOpenAI(api_key=issue_key(), base_url="http://gateway/v1", http_client=http)
        stream = await client.chat.completions.create(
            model="auto",
            messages=[{"role": "user", "content": "Order 4521?"}],
            response_format=JSON_SCHEMA_FORMAT,  # type: ignore[arg-type]
            stream=True,
            **options,  # type: ignore[call-overload]
        )
        chunks = [chunk async for chunk in stream]

    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert orjson.loads(text) == orjson.loads(VALID_ANSWER)
    assert all(not _sent(provider, call).get("stream") for call in range(2))
    usage = [chunk.usage for chunk in chunks if chunk.usage]
    assert [u.total_tokens for u in usage] == ([26] if include_usage else [])


@respx.mock
async def test_json_request_served_by_anthropic_is_instructed_and_checked(
    gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    openai = _mock_openai(VALID_ANSWER)
    anthropic = respx.post(ANTHROPIC_URL).mock(
        return_value=httpx.Response(
            200,
            content=orjson.dumps(
                {
                    "id": "msg_1",
                    "model": "claude-haiku-5-5",
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": VALID_ANSWER}],
                    "usage": {"input_tokens": 8, "output_tokens": 2},
                }
            ),
        )
    )

    async with gateway() as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_chat("Order 4521?", response_format=JSON_SCHEMA_FORMAT),
            headers={**_auth(issue_key), "X-Tomato-Chaos": "fail-provider=openai"},
        )

    assert response.status_code == 200
    assert response.headers["x-tomato-schema"] == "valid"
    assert not openai.called
    system = orjson.loads(anthropic.calls[0].request.content)["system"]
    system_text = system if isinstance(system, str) else system[-1]["text"]
    assert "matches this JSON schema" in system_text
    assert '"order_id"' in system_text
    assert (await _traces(redis))[0].served_provider == "anthropic"


@respx.mock
async def test_strict_budget_that_fits_one_call_but_not_a_repair_refuses_json(
    gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_openai(VALID_ANSWER)
    # One call reserves the prompt plus 100 output tokens (well under 150); with a repair
    # the estimate doubles, past the limit.
    team = TEAM.model_copy(update={"budget": BudgetPolicy(limit_tokens=150, strict=True)})

    async with gateway(team) as http:
        plain = await http.post(
            "/v1/chat/completions", json=_chat("Hi", max_tokens=100), headers=_auth(issue_key)
        )
        json_request = await http.post(
            "/v1/chat/completions",
            json=_chat("Hi", max_tokens=100, response_format={"type": "json_object"}),
            headers=_auth(issue_key),
        )

    assert plain.status_code == 200
    assert json_request.status_code == 429
    assert json_request.json()["error"]["code"] == "budget_exceeded"
    assert provider.call_count == 1


# Metrics


def _counter(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, {"team": "team-1", **labels}) or 0.0


@respx.mock
async def test_guardrail_outcomes_are_counted_per_team(
    gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    # The plain request takes the first answer; the blocked one never reaches a provider.
    _mock_openai("Noted.", INVALID_ANSWER, VALID_ANSWER)
    before = {
        "phone": _counter("pii_redactions_total", type="phone"),
        "email": _counter("pii_redactions_total", type="email"),
        "topic": _counter("topic_blocks_total"),
        "repaired": _counter("schema_checks_total", result="repaired"),
    }
    team = TEAM.model_copy(update={"blocked_topics": ("cricket",)})

    async with gateway(team) as http:
        await http.post(
            "/v1/chat/completions",
            json=_chat("Call 9876543210 or 9123456780, mail a@b.in"),
            headers=_auth(issue_key),
        )
        await http.post(
            "/v1/chat/completions", json=_chat("cricket scores?"), headers=_auth(issue_key)
        )
        await http.post(
            "/v1/chat/completions",
            json=_chat("Order 4521?", response_format=JSON_SCHEMA_FORMAT),
            headers=_auth(issue_key),
        )

    assert _counter("pii_redactions_total", type="phone") - before["phone"] == 2
    assert _counter("pii_redactions_total", type="email") - before["email"] == 1
    assert _counter("topic_blocks_total") - before["topic"] == 1
    assert _counter("schema_checks_total", result="repaired") - before["repaired"] == 1
