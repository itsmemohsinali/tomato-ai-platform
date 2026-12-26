"""Copies sampled answers to the shadow stream, after the response, without slowing it."""

import asyncio
import random
from collections.abc import Mapping

import structlog
from prometheus_client import Counter
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato_common.projection import RoutePolicy
from tomato_common.shadow import (
    MAX_SHADOW_EVENT_BYTES,
    SHADOW_FIELD,
    SHADOW_HEADER,
    SHADOW_STREAM,
    ShadowEvent,
)
from tomato_gateway.background import BackgroundTasks

logger = structlog.get_logger(__name__)

SHADOW_SAMPLES = Counter(
    "shadow_samples_total",
    "Sampled answers for shadow traffic, by what became of them.",
    ["outcome"],
)


def shadow_candidate(
    policy: RoutePolicy, headers: Mapping[str, str], rng: random.Random
) -> str | None:
    """The candidate this request is copied to, or None.

    A replay made by the shadow worker is never copied again. Sampling is decided before the
    provider call, so only a sampled request pays for recording its answer.
    """
    shadow = policy.shadow
    if shadow is None or SHADOW_HEADER in headers:
        return None
    return shadow.deployment if rng.random() < shadow.sample_rate else None


class ShadowEmitter:
    """Appends shadow events to a capped Redis stream in the background.

    Like trace events, a slow or failing write drops the event: shadow traffic is a comparison
    for the platform team, never a reason to delay or fail the user's request.
    """

    def __init__(
        self, redis: Redis, background: BackgroundTasks, *, max_len: int, timeout_s: float
    ) -> None:
        self._redis = redis
        self._background = background
        self._max_len = max_len
        self._timeout_s = timeout_s

    def emit(self, event: ShadowEvent) -> None:
        encoded = event.encode()
        if len(encoded) > MAX_SHADOW_EVENT_BYTES:
            SHADOW_SAMPLES.labels(outcome="too_large").inc()
            return
        self._background.spawn(self._write(event.trace_id, encoded), "emit_shadow")

    async def _write(self, trace_id: str, encoded: bytes) -> None:
        try:
            async with asyncio.timeout(self._timeout_s):
                await self._redis.xadd(
                    SHADOW_STREAM,
                    {SHADOW_FIELD: encoded},
                    maxlen=self._max_len,
                    approximate=True,
                )
        except (RedisError, TimeoutError) as exc:
            SHADOW_SAMPLES.labels(outcome="dropped").inc()
            logger.warning("shadow_event_dropped", trace_id=trace_id, error=repr(exc))
            return
        SHADOW_SAMPLES.labels(outcome="sent").inc()
