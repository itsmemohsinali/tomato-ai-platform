"""Moves trace events from the Redis stream into ClickHouse, one insert per batch."""

import random
from collections.abc import Mapping, Sequence
from typing import Any

import structlog
from clickhouse_connect.driver.asyncclient import AsyncClient
from clickhouse_connect.driver.exceptions import OperationalError
from pydantic import ValidationError
from redis.asyncio import Redis

from tomato_common.streams import (
    ConsumerOptions,
    StoreUnavailableError,
    StreamConsumer,
    StreamMessage,
)
from tomato_common.traces import TRACE_DLQ_STREAM, TRACE_FIELD, TRACE_STREAM, TraceEvent

logger = structlog.get_logger(__name__)

TRACE_GROUP = "trace-writers"
TRACES_TABLE = "traces"
TRACE_COLUMNS = (
    "trace_id",
    "ts",
    "org_id",
    "team_id",
    "key_id",
    "route",
    "requested_model",
    "stream",
    "strategy",
    "served_provider",
    "served_model",
    "attempts",
    "fallback_used",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "cache_write_tokens",
    "cost_micro_inr",
    "usage_estimated",
    "latency_ms",
    "ttft_ms",
    "status_code",
    "error_code",
    "cache",
    "saved_micro_inr",
    "cache_similarity",
    "pii_counts",
    "blocked_topic",
    "schema_result",
    "prompt_name",
    "prompt_version",
    "prompt_label",
    "session_id",
)
_EVENT_FIELD = TRACE_FIELD.encode()


class TraceWriter(StreamConsumer):
    def __init__(
        self,
        redis: Redis,
        clickhouse: AsyncClient,
        *,
        consumer: str,
        options: ConsumerOptions,
        rng: random.Random | None = None,
    ) -> None:
        super().__init__(
            redis,
            stream=TRACE_STREAM,
            group=TRACE_GROUP,
            consumer=consumer,
            dead_letter_stream=TRACE_DLQ_STREAM,
            options=options,
            rng=rng,
        )
        self._clickhouse = clickhouse

    async def handle_batch(self, messages: Sequence[StreamMessage]) -> Mapping[str, str]:
        rows: list[list[Any]] = []
        rejected: dict[str, str] = {}
        for message in messages:
            try:
                event = TraceEvent.decode(message.fields[_EVENT_FIELD])
            except (KeyError, ValidationError) as exc:
                # The reason names the error type only: the payload is not ours to copy into logs.
                rejected[message.id] = f"undecodable trace event ({type(exc).__name__})"
                continue
            rows.append(_row(event))
        if rows:
            await self._insert(rows)
        return rejected

    async def _insert(self, rows: list[list[Any]]) -> None:
        # A retried batch sends identical rows, which ClickHouse recognises and drops (see the
        # deduplication window in the schema), so a retry after a lost reply stores nothing twice.
        try:
            await self._clickhouse.insert(TRACES_TABLE, rows, column_names=TRACE_COLUMNS)
        except OperationalError as exc:
            raise StoreUnavailableError(str(exc)) from exc
        logger.info("traces_inserted", rows=len(rows))


def _row(event: TraceEvent) -> list[Any]:
    return [
        event.trace_id,
        event.ts,
        event.org_id,
        event.team_id,
        event.key_id,
        event.route,
        event.requested_model,
        event.stream,
        event.strategy,
        event.served_provider,
        event.served_model,
        [
            (
                attempt.deployment,
                attempt.provider,
                attempt.outcome,
                attempt.error_class,
                attempt.status_code,
                attempt.latency_ms,
            )
            for attempt in event.attempts
        ],
        event.fallback_used,
        event.prompt_tokens,
        event.completion_tokens,
        event.cached_tokens,
        event.cache_write_tokens,
        event.cost_micro_inr,
        event.usage_estimated,
        event.latency_ms,
        event.ttft_ms,
        event.status_code,
        event.error_code,
        event.cache,
        event.saved_micro_inr,
        event.cache_similarity,
        event.pii_counts,
        event.blocked_topic,
        event.schema_result or "",
        event.prompt_name,
        event.prompt_version,
        event.prompt_label,
        event.session_id,
    ]
