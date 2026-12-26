"""Shadow events are replayed on their candidate through the gateway and stored once each."""

import random
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import orjson
import pytest
from clickhouse_connect.driver.asyncclient import AsyncClient
from redis.asyncio import Redis

from tomato_common.money import TokenPrices
from tomato_common.projection import CATALOG_KEY, CatalogConfig, DeploymentConfig
from tomato_common.shadow import SHADOW_DLQ_STREAM, SHADOW_FIELD, SHADOW_STREAM, ShadowEvent
from tomato_common.streams import ConsumerOptions, StoreUnavailableError, StreamMessage
from tomato_workers.shadow import SHADOW_GROUP, ShadowReplayer, agreement

pytestmark = pytest.mark.integration

OPTIONS = ConsumerOptions(
    block_ms=10, claim_idle_ms=0, retry_backoff_base_s=0.001, retry_backoff_cap_s=0.002
)
T0 = datetime(2026, 12, 26, 10, 0, 5, 123_000, tzinfo=UTC)
CANDIDATE = "anthropic/claude-haiku-5-5"
API_KEY = "shadow-team-key"
PRIMARY_ANSWER = "Order 4521 is on its way."
CATALOG = CatalogConfig(
    version=1,
    providers=(),
    deployments=(
        DeploymentConfig(
            id=CANDIDATE,
            provider="anthropic",
            model_id="claude-haiku-5-5",
            tier="small",
            context_window=200_000,
            max_output_tokens=8_192,
            supports_tools=True,
            supports_vision=False,
            supports_forced_tool_choice=True,
            # 2 micro-INR per input token, 10 per output token.
            prices=TokenPrices(input=2_000_000, output=10_000_000, cached_input=200_000),
            quality_score=0.8,
        ),
    ),
)
Handler = Callable[[httpx.Request], httpx.Response]


def _event(trace_id: str = "trace-1", **fields: Any) -> ShadowEvent:
    values: dict[str, Any] = {
        "trace_id": trace_id,
        "ts": T0,
        "org_id": "org-1",
        "team_id": "team-a",
        "route": "default",
        "candidate": CANDIDATE,
        "request": {
            "messages": [{"role": "user", "content": "Where is order 4521?"}],
            "temperature": 0.2,
        },
        "primary_deployment": "openai/gpt-4.1-mini",
        "primary_output": PRIMARY_ANSWER,
        "primary_latency_ms": 300,
        "primary_cost_micro_inr": 13,
        "primary_prompt_tokens": 9,
        "primary_completion_tokens": 4,
    }
    values.update(fields)
    return ShadowEvent.model_validate(values)


def _answer(content: str, *, model: str = "claude-haiku-5-5", status: int = 200) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status, json={"error": {"code": "budget_exceeded"}})
        body = {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
        headers = {
            "X-Tomato-Trace-Id": "shadow-trace",
            "X-Tomato-Provider": "anthropic" if model == "claude-haiku-5-5" else "openai",
            "X-Tomato-Model": model,
        }
        return httpx.Response(200, json=body, headers=headers)

    return handle


async def _replayer(
    redis: Redis, clickhouse: AsyncClient, handler: Handler, *, catalog: bool = True
) -> ShadowReplayer:
    if catalog:
        await redis.set(CATALOG_KEY, CATALOG.model_dump_json())
    gateway = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://gateway")
    replayer = ShadowReplayer(
        redis,
        clickhouse,
        gateway,
        api_key=API_KEY,
        concurrency=4,
        consumer="shadow-1",
        options=OPTIONS,
        rng=random.Random(0),
    )
    await replayer.create_group()
    return replayer


async def _publish(redis: Redis, *events: ShadowEvent) -> list[StreamMessage]:
    for event in events:
        await redis.xadd(SHADOW_STREAM, {SHADOW_FIELD: event.encode()})
    return [
        StreamMessage(id=entry_id.decode(), fields=fields)
        for entry_id, fields in await redis.xrange(SHADOW_STREAM)
    ]


async def _rows(clickhouse: AsyncClient) -> list[dict[str, Any]]:
    result = await clickhouse.query(
        "SELECT * EXCEPT shadowed_at FROM shadow_results FINAL ORDER BY trace_id"
    )
    return list(result.named_results())


def test_agreement_ignores_case_and_punctuation_and_scores_word_overlap() -> None:
    same = agreement("Order 4521 is on its way.", "order 4521 IS on its way")
    assert (same.exact_match, same.overlap) == (True, 1.0)
    # {order, 4521, is, late} vs {order, 4521, arrives, late}: 3 shared of 5.
    partial = agreement("Order 4521 is late", "Order 4521 arrives late")
    assert (partial.exact_match, partial.overlap) == (False, pytest.approx(0.6))
    reordered = agreement("late is order", "order is late")
    assert (reordered.exact_match, reordered.overlap) == (False, 1.0)
    assert agreement("yes", "no").overlap == 0.0


async def test_each_event_is_replayed_on_the_candidate_and_stored_with_its_comparison(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    sent: list[httpx.Request] = []
    answer = _answer("Order 4521 is late")

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request)

    replayer = await _replayer(redis, clickhouse, handle)
    await _publish(redis, _event("trace-1"), _event("trace-2", primary_output="Order 4521 is late"))

    assert await replayer.process_next_batch() == 2

    first = sent[0]
    assert first.headers["Authorization"] == f"Bearer {API_KEY}"
    assert first.headers["X-Tomato-Shadow"] == "1"
    assert first.headers["X-Tomato-Cache-Control"] == "no-cache"
    assert orjson.loads(first.content) == {
        "messages": [{"role": "user", "content": "Where is order 4521?"}],
        "temperature": 0.2,
        "model": CANDIDATE,
        "stream": False,
    }
    one, two = await _rows(clickhouse)
    assert one["message_id"] and one["ts"].replace(tzinfo=UTC) == T0
    assert (one["team_id"], one["route"], one["candidate"]) == ("team-a", "default", CANDIDATE)
    assert (one["primary_deployment"], one["primary_output"]) == (
        "openai/gpt-4.1-mini",
        PRIMARY_ANSWER,
    )
    assert (one["primary_latency_ms"], one["primary_cost_micro_inr"]) == (300, 13)
    assert (one["shadow_status"], one["shadow_error"], one["shadow_trace_id"]) == (
        200,
        "",
        "shadow-trace",
    )
    assert one["shadow_output"] == "Order 4521 is late"
    # 10 input tokens x 2 + 5 output tokens x 10, at the candidate's catalog prices.
    assert (one["shadow_cost_micro_inr"], one["shadow_completion_tokens"]) == (70, 5)
    assert one["shadow_latency_ms"] >= 0
    # {order, 4521, is, on, its, way} vs {order, 4521, is, late}: 3 shared of 7.
    assert (one["exact_match"], one["overlap"]) == (False, pytest.approx(3 / 7))
    assert (two["exact_match"], two["overlap"]) == (True, 1.0)
    assert int((await redis.xpending(SHADOW_STREAM, SHADOW_GROUP))["pending"]) == 0


async def test_a_redelivered_message_leaves_one_row(redis: Redis, clickhouse: AsyncClient) -> None:
    replayer = await _replayer(redis, clickhouse, _answer(PRIMARY_ANSWER))
    messages = await _publish(redis, _event("trace-1"), _event("trace-2"))

    await replayer.handle_batch(messages)
    await replayer.handle_batch(messages[:1])

    assert [row["trace_id"] for row in await _rows(clickhouse)] == ["trace-1", "trace-2"]


@pytest.mark.parametrize(
    ("handler", "status", "error"),
    [
        (_answer("", status=429), 429, "budget_exceeded"),
        (_answer(PRIMARY_ANSWER, model="gpt-4.1-mini"), 200, "served_by_other_model"),
    ],
    ids=["gateway-refused", "fallback-model"],
)
async def test_a_failed_replay_is_stored_as_an_error_without_agreement(
    redis: Redis, clickhouse: AsyncClient, handler: Handler, status: int, error: str
) -> None:
    replayer = await _replayer(redis, clickhouse, handler)
    await _publish(redis, _event())

    await replayer.process_next_batch()

    [row] = await _rows(clickhouse)
    assert (row["shadow_status"], row["shadow_error"]) == (status, error)
    assert (row["exact_match"], row["overlap"]) == (False, 0.0)


async def test_a_timed_out_replay_is_stored_as_a_timeout(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    replayer = await _replayer(redis, clickhouse, slow)
    await _publish(redis, _event())

    await replayer.process_next_batch()

    [row] = await _rows(clickhouse)
    assert (row["shadow_status"], row["shadow_error"]) == (0, "timeout")


async def test_an_unreachable_gateway_or_missing_catalog_stores_nothing_and_retries(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    replayer = await _replayer(redis, clickhouse, down)
    messages = await _publish(redis, _event())
    with pytest.raises(StoreUnavailableError):
        await replayer.handle_batch(messages)

    no_catalog = await _replayer(redis, clickhouse, _answer(PRIMARY_ANSWER), catalog=False)
    await redis.delete(CATALOG_KEY)
    with pytest.raises(StoreUnavailableError):
        await no_catalog.handle_batch(messages)
    assert await _rows(clickhouse) == []


async def test_personal_data_in_either_answer_is_redacted_before_it_is_stored(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    replayer = await _replayer(redis, clickhouse, _answer("Call +91 98765 43210 for help."))
    await _publish(redis, _event(primary_output="Write to asha.verma@example.com today."))

    await replayer.process_next_batch()

    [row] = await _rows(clickhouse)
    stored = row["primary_output"] + row["shadow_output"]
    assert "asha.verma@example.com" not in stored
    assert "98765" not in stored
    assert row["primary_output"].startswith("Write to [")


async def test_undecodable_events_are_dead_lettered_and_the_rest_replayed(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    replayer = await _replayer(redis, clickhouse, _answer(PRIMARY_ANSWER))
    await redis.xadd(SHADOW_STREAM, {SHADOW_FIELD: b"{not json"})
    await _publish(redis, _event())

    await replayer.process_next_batch()

    assert len(await _rows(clickhouse)) == 1
    reasons = [fields[b"reason"] for _, fields in await redis.xrange(SHADOW_DLQ_STREAM)]
    assert reasons == [b"undecodable shadow event (ValidationError)"]
