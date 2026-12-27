"""The trace emitter never delays or fails a request."""

import asyncio
from datetime import UTC, datetime

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from structlog.testing import capture_logs

from tomato_common.traces import TraceEvent
from tomato_gateway.background import BackgroundTasks
from tomato_gateway.settings import GatewaySettings
from tomato_gateway.tracing import TraceEmitter

EVENT = TraceEvent(
    trace_id="t-1",
    ts=datetime(2026, 12, 23, tzinfo=UTC),
    org_id="org-1",
    team_id="team-1",
    key_id="key-1",
    route="default",
    latency_ms=12,
    status_code=200,
)


class _BrokenRedis:
    async def xadd(self, *_: object, **__: object) -> None:
        raise RedisConnectionError("Connection refused")


class _SlowRedis:
    async def xadd(self, *_: object, **__: object) -> None:
        await asyncio.sleep(5)


@pytest.mark.parametrize("redis", [_BrokenRedis(), _SlowRedis()], ids=["failing", "slow"])
async def test_event_is_dropped_and_logged_when_redis_fails_or_is_slow(redis: object) -> None:
    background = BackgroundTasks(limit=10)
    emitter = TraceEmitter(redis, background, max_len=100, timeout_s=0.02)  # type: ignore[arg-type]

    with capture_logs() as logs:
        emitter.emit(EVENT)  # returns at once; the write happens in the background
        await background.drain(timeout_s=1)

    assert [log["event"] for log in logs] == ["trace_event_dropped"]
    assert logs[0]["trace_id"] == "t-1"


async def test_a_burst_that_delays_redis_does_not_lose_the_event() -> None:
    class DelayedRedis:
        written = 0

        async def xadd(self, *_: object, **__: object) -> None:
            await asyncio.sleep(0.2)
            self.written += 1

    redis = DelayedRedis()
    background = BackgroundTasks(limit=10)
    timeout_s = GatewaySettings.model_fields["trace_emit_timeout_s"].default
    emitter = TraceEmitter(redis, background, max_len=100, timeout_s=timeout_s)  # type: ignore[arg-type]

    emitter.emit(EVENT)
    await background.drain(timeout_s=1)

    assert redis.written == 1


def test_event_round_trips_through_its_encoding() -> None:
    assert TraceEvent.decode(EVENT.encode()) == EVENT
