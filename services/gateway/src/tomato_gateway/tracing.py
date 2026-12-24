"""Hands trace events to the trace pipeline without ever slowing a request down."""

import asyncio

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, TraceEvent
from tomato_gateway.background import BackgroundTasks

logger = structlog.get_logger(__name__)


class TraceEmitter:
    """Appends events to a capped Redis stream in the background.

    The cap (`MAXLEN ~`) keeps a stopped trace worker from filling Redis; past it the oldest
    events go. A slow or failing write drops the event: traces are observability, never a
    reason to delay or fail a request.
    """

    def __init__(
        self, redis: Redis, background: BackgroundTasks, *, max_len: int, timeout_s: float
    ) -> None:
        self._redis = redis
        self._background = background
        self._max_len = max_len
        self._timeout_s = timeout_s

    def emit(self, event: TraceEvent) -> None:
        self._background.spawn(self._write(event), "emit_trace")

    async def _write(self, event: TraceEvent) -> None:
        try:
            async with asyncio.timeout(self._timeout_s):
                await self._redis.xadd(
                    TRACE_STREAM,
                    {TRACE_FIELD: event.encode()},
                    maxlen=self._max_len,
                    approximate=True,
                )
        except (RedisError, TimeoutError) as exc:
            logger.warning("trace_event_dropped", trace_id=event.trace_id, error=repr(exc))
