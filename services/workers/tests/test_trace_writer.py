"""Trace events reach ClickHouse once each, with the rollup agreeing with the raw rows."""

import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from clickhouse_connect.driver.asyncclient import AsyncClient
from clickhouse_connect.driver.exceptions import OperationalError
from redis.asyncio import Redis

from tomato_common.streams import ConsumerOptions, StreamMessage
from tomato_common.traces import (
    TRACE_DLQ_STREAM,
    TRACE_FIELD,
    TRACE_STREAM,
    CacheStatus,
    SchemaResult,
    TraceAttempt,
    TraceEvent,
)
from tomato_workers.traces import TRACE_GROUP, TraceWriter

pytestmark = pytest.mark.integration

OPTIONS = ConsumerOptions(
    block_ms=10, claim_idle_ms=0, retry_backoff_base_s=0.001, retry_backoff_cap_s=0.002
)
# Whole milliseconds: ClickHouse stores `ts` as DateTime64(3).
T0 = datetime(2026, 12, 24, 10, 0, 5, 123_000, tzinfo=UTC)


def _event(trace_id: str, **fields: Any) -> TraceEvent:
    values: dict[str, Any] = {
        "trace_id": trace_id,
        "ts": T0,
        "org_id": "org-1",
        "team_id": "team-a",
        "key_id": "key-1",
        "route": "default",
        "requested_model": "auto",
        "strategy": "cheapest",
        "served_provider": "openai",
        "served_model": "gpt-4.1-mini",
        "attempts": (
            TraceAttempt(
                deployment="openai/gpt-4.1-mini",
                provider="openai",
                outcome="succeeded",
                status_code=200,
                latency_ms=90,
            ),
        ),
        "prompt_tokens": 9,
        "completion_tokens": 4,
        "cost_micro_inr": 13,
        "latency_ms": 100,
        "status_code": 200,
    }
    values.update(fields)
    return TraceEvent.model_validate(values)


FALLBACK = _event(
    "trace-fallback",
    ts=T0 + timedelta(seconds=10),
    stream=True,
    served_provider="anthropic",
    served_model="claude-haiku-5-5",
    attempts=(
        TraceAttempt(deployment="openai/gpt-4.1-mini", provider="openai", outcome="chaos_failed"),
        TraceAttempt(
            deployment="anthropic/claude-haiku-5-5",
            provider="anthropic",
            outcome="succeeded",
            status_code=200,
            latency_ms=300,
        ),
    ),
    fallback_used=True,
    prompt_tokens=8,
    completion_tokens=2,
    cached_tokens=3,
    cache_write_tokens=1,
    cost_micro_inr=50,
    usage_estimated=True,
    latency_ms=400,
    ttft_ms=250,
)
REFUSED = _event(
    "trace-refused",
    ts=T0 + timedelta(seconds=20),
    strategy="",
    served_provider="",
    served_model="",
    attempts=(),
    prompt_tokens=0,
    completion_tokens=0,
    cost_micro_inr=0,
    latency_ms=2,
    status_code=429,
    error_code="rate_limit_exceeded",
)
SERVED = _event(
    "trace-served",
    prompt_name="support",
    prompt_version=3,
    prompt_label="production",
    session_id="chat-42",
)
EVENTS = (SERVED, FALLBACK, REFUSED)


async def _publish(redis: Redis, *events: TraceEvent) -> None:
    for event in events:
        await redis.xadd(TRACE_STREAM, {TRACE_FIELD: event.encode()})


async def _writer(redis: Redis, clickhouse: AsyncClient, consumer: str = "writer-1") -> TraceWriter:
    writer = TraceWriter(
        redis, clickhouse, consumer=consumer, options=OPTIONS, rng=random.Random(0)
    )
    await writer.create_group()
    return writer


async def _stored(clickhouse: AsyncClient) -> list[TraceEvent]:
    """Rows after deduplication, read back as events."""
    result = await clickhouse.query("SELECT * EXCEPT ingested_at FROM traces FINAL ORDER BY ts")
    events = []
    for row in result.named_results():
        if row["ts"].tzinfo is None:
            row["ts"] = row["ts"].replace(tzinfo=UTC)
        # ClickHouse stores "no JSON output asked for" as an empty string.
        row["schema_result"] = row["schema_result"] or None
        events.append(TraceEvent.model_validate(row))
    return events


async def _count(clickhouse: AsyncClient, sql: str) -> int:
    return int((await clickhouse.query(sql)).result_rows[0][0])


async def _pending(redis: Redis) -> int:
    return int((await redis.xpending(TRACE_STREAM, TRACE_GROUP))["pending"])


async def _messages(redis: Redis) -> list[StreamMessage]:
    return [
        StreamMessage(id=entry_id.decode(), fields=fields)
        for entry_id, fields in await redis.xrange(TRACE_STREAM)
    ]


async def test_batch_is_stored_with_one_insert_then_acknowledged(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    writer = await _writer(redis, clickhouse)
    await _publish(redis, *EVENTS)

    await writer.process_next_batch()

    assert await _stored(clickhouse) == list(EVENTS)
    active_parts = (
        "SELECT count() FROM system.parts "
        "WHERE database = currentDatabase() AND table = 'traces' AND active"
    )
    assert await _count(clickhouse, active_parts) == 1
    assert await _pending(redis) == 0


async def test_same_batch_delivered_twice_is_stored_and_rolled_up_once(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    writer = await _writer(redis, clickhouse)
    await _publish(redis, *EVENTS)
    messages = await _messages(redis)

    await writer.handle_batch(messages)
    await writer.handle_batch(messages)

    assert await _count(clickhouse, "SELECT count() FROM traces") == 3
    assert await _count(clickhouse, "SELECT sum(requests) FROM traces_minute") == 3


async def test_event_redelivered_in_another_batch_leaves_one_row_per_trace(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    writer = await _writer(redis, clickhouse)
    await _publish(redis, *EVENTS)
    messages = await _messages(redis)

    await writer.handle_batch(messages)
    await writer.handle_batch(messages[:1])

    assert await _stored(clickhouse) == list(EVENTS)


async def test_pending_events_of_a_dead_worker_are_stored_once(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    survivor = await _writer(redis, clickhouse, consumer="survivor")
    await _publish(redis, *EVENTS)
    # Another worker reads the batch and dies before inserting or acknowledging it.
    await redis.xreadgroup(TRACE_GROUP, "dead-worker", {TRACE_STREAM: ">"})

    await survivor.process_next_batch()

    assert await _stored(clickhouse) == list(EVENTS)
    assert await _count(clickhouse, "SELECT count() FROM traces") == 3
    assert await _pending(redis) == 0


async def test_undecodable_events_are_dead_lettered_and_the_rest_stored(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    writer = await _writer(redis, clickhouse)
    await redis.xadd(TRACE_STREAM, {TRACE_FIELD: b"{not json"})
    await redis.xadd(TRACE_STREAM, {"unexpected": b"field"})
    await _publish(redis, *EVENTS)

    await writer.process_next_batch()

    assert await _stored(clickhouse) == list(EVENTS)
    reasons = [fields[b"reason"] for _, fields in await redis.xrange(TRACE_DLQ_STREAM)]
    assert reasons == [
        b"undecodable trace event (ValidationError)",
        b"undecodable trace event (KeyError)",
    ]
    assert await _pending(redis) == 0


async def test_minute_rollup_matches_the_raw_rows(redis: Redis, clickhouse: AsyncClient) -> None:
    events = [
        *EVENTS,
        _event("a-next-minute", ts=T0 + timedelta(minutes=1), latency_ms=700, cost_micro_inr=40),
        _event("a-failed", ts=T0 + timedelta(minutes=1, seconds=5), status_code=503),
        _event("b-served", team_id="team-b", latency_ms=55, cost_micro_inr=7),
    ]
    writer = await _writer(redis, clickhouse)
    await _publish(redis, *events)

    await writer.process_next_batch()

    raw = await clickhouse.query(
        "SELECT team_id, toUnixTimestamp(toStartOfMinute(ts)) AS minute, count(),"
        " countIf(status_code >= 400 AND status_code < 500), countIf(status_code >= 500),"
        " countIf(fallback_used), sum(prompt_tokens), sum(completion_tokens),"
        " sum(cost_micro_inr), quantiles(0.5, 0.95)(latency_ms)"
        " FROM traces FINAL GROUP BY team_id, minute ORDER BY team_id, minute"
    )
    rollup = await clickhouse.query(
        "SELECT team_id, toUnixTimestamp(minute) AS minute, sum(requests), sum(client_errors),"
        " sum(server_errors), sum(fallbacks), sum(prompt_tokens), sum(completion_tokens),"
        " sum(cost_micro_inr), quantilesMerge(0.5, 0.95)(latency_ms)"
        " FROM traces_minute GROUP BY team_id, minute ORDER BY team_id, minute"
    )
    assert rollup.result_rows == raw.result_rows
    first_minute = rollup.result_rows[0]
    assert first_minute[2:9] == (3, 1, 0, 1, 17, 6, 63)


class _UnreachableOnce:
    """A ClickHouse client whose first insert fails on the network, as during a restart."""

    def __init__(self, client: AsyncClient) -> None:
        self._client = client
        self.inserts = 0

    async def insert(self, table: str, data: Sequence[Sequence[Any]], **options: Any) -> Any:
        self.inserts += 1
        if self.inserts == 1:
            raise OperationalError("Network Error: connection refused")
        return await self._client.insert(table, data, **options)


async def test_unreachable_clickhouse_is_retried_without_redelivery(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    flaky = _UnreachableOnce(clickhouse)
    writer = TraceWriter(
        redis,
        flaky,  # type: ignore[arg-type]
        consumer="writer-1",
        options=OPTIONS.model_copy(update={"max_deliveries": 1}),
    )
    await writer.create_group()
    await _publish(redis, *EVENTS)

    await writer.process_next_batch()

    assert flaky.inserts == 2
    assert await _stored(clickhouse) == list(EVENTS)
    assert await redis.xlen(TRACE_DLQ_STREAM) == 0
    assert await _pending(redis) == 0


async def test_cache_hits_and_savings_are_stored_and_rolled_up(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    hit = _event(
        "a-hit",
        served_provider="",
        served_model="",
        attempts=(),
        prompt_tokens=0,
        completion_tokens=0,
        cost_micro_inr=0,
        cache=CacheStatus.EXACT,
        saved_micro_inr=13,
    )
    # 0.96875 is exact in a 32-bit float, the column's type.
    reworded = [
        hit.model_copy(
            update={
                "trace_id": f"a-reworded-{n}",
                "cache": CacheStatus.SEMANTIC,
                "cache_similarity": 0.96875,
            }
        )
        for n in range(2)
    ]
    bypass = _event("a-bypass", cache=CacheStatus.BYPASS)
    events = [_event("a-miss"), hit, *reworded, bypass]
    writer = await _writer(redis, clickhouse)
    await _publish(redis, *events)

    await writer.process_next_batch()

    stored = sorted(await _stored(clickhouse), key=lambda event: event.trace_id)
    assert stored == sorted(events, key=lambda event: event.trace_id)
    raw = await clickhouse.query(
        "SELECT team_id, count(), countIf(cache = 'exact'), countIf(cache = 'semantic'),"
        " sum(saved_micro_inr)"
        " FROM traces FINAL GROUP BY team_id"
    )
    rollup = await clickhouse.query(
        "SELECT team_id, sum(requests), sum(exact_hits), sum(semantic_hits), sum(saved_micro_inr)"
        " FROM traces_minute GROUP BY team_id"
    )
    assert rollup.result_rows == raw.result_rows == [("team-a", 5, 1, 2, 39)]


async def test_guardrail_fields_are_stored_and_rolled_up(
    redis: Redis, clickhouse: AsyncClient
) -> None:
    redacted = [_event(f"g-redacted-{n}", pii_counts={"phone": 2, "email": 1}) for n in range(3)]
    blocked = _event(
        "g-blocked",
        served_provider="",
        served_model="",
        attempts=(),
        prompt_tokens=0,
        completion_tokens=0,
        cost_micro_inr=0,
        status_code=400,
        error_code="blocked_topic",
        blocked_topic="Politics",
    )
    # Counts differ per field, so a rollup column fed from the wrong field shows.
    repaired = [_event(f"g-repaired-{n}", schema_result=SchemaResult.REPAIRED) for n in range(2)]
    failed = _event(
        "g-failed",
        status_code=422,
        error_code="schema_validation_failed",
        schema_result=SchemaResult.FAILED,
    )
    valid = _event("g-valid", schema_result=SchemaResult.VALID)
    events = [*redacted, blocked, *repaired, failed, valid]
    writer = await _writer(redis, clickhouse)
    await _publish(redis, *events)

    await writer.process_next_batch()

    stored = sorted(await _stored(clickhouse), key=lambda event: event.trace_id)
    assert stored == sorted(events, key=lambda event: event.trace_id)
    raw = await clickhouse.query(
        "SELECT team_id, countIf(notEmpty(pii_counts)), countIf(blocked_topic != ''),"
        " countIf(schema_result = 'repaired'), countIf(schema_result = 'failed')"
        " FROM traces FINAL GROUP BY team_id"
    )
    rollup = await clickhouse.query(
        "SELECT team_id, sum(pii_requests), sum(blocked_requests), sum(schema_repaired),"
        " sum(schema_failed) FROM traces_minute GROUP BY team_id"
    )
    assert rollup.result_rows == raw.result_rows == [("team-a", 3, 1, 2, 1)]


async def test_schema_files_apply_again_without_error(
    clickhouse: AsyncClient, schema: list[str]
) -> None:
    for statement in schema:
        await clickhouse.command(statement)

    columns = await clickhouse.query("SELECT name FROM system.columns WHERE table = 'traces'")
    assert {"cache", "saved_micro_inr", "pii_counts", "blocked_topic", "schema_result"} <= {
        row[0] for row in columns.result_rows
    }
