"""The response cache in `redis-cache`: a lookup never fails a request, a write never delays one."""

import asyncio
from enum import StrEnum

import structlog
from prometheus_client import Counter
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato_gateway.background import BackgroundTasks
from tomato_gateway.cache_rules import CachedAnswer

logger = structlog.get_logger(__name__)

EXACT_LAYER = "exact"
CACHE_REQUESTS = Counter(
    "cache_requests_total",
    "Response cache lookups by team, layer and result; hit rate is hits over all.",
    ["team", "layer", "result"],
)
CACHE_WRITES = Counter("cache_writes_total", "Response cache writes by result.", ["result"])


class LookupResult(StrEnum):
    HIT = "hit"
    MISS = "miss"
    BYPASS = "bypass"
    ERROR = "error"


class ResponseCache:
    """Answers kept per team under their exact key, each expiring after its route's TTL.

    `redis-cache` evicts and never persists, so any entry may vanish: that is a miss. A slow
    or failing Redis is a miss too, logged and counted, never an error for the caller.
    """

    def __init__(
        self,
        redis: Redis,
        background: BackgroundTasks,
        *,
        timeout_s: float,
        max_entry_bytes: int,
    ) -> None:
        self._redis = redis
        self._background = background
        self._timeout_s = timeout_s
        self._max_entry_bytes = max_entry_bytes

    async def get_exact(self, team_id: str, key: str) -> CachedAnswer | None:
        try:
            async with asyncio.timeout(self._timeout_s):
                payload = await self._redis.get(key)
        except (RedisError, TimeoutError) as exc:
            logger.warning("cache_lookup_failed", layer=EXACT_LAYER, error=repr(exc))
            self._count(team_id, LookupResult.ERROR)
            return None
        if payload is None:
            self._count(team_id, LookupResult.MISS)
            return None
        try:
            answer = CachedAnswer.decode(payload)
        except ValidationError as exc:
            logger.warning("cache_entry_unreadable", layer=EXACT_LAYER, error=repr(exc))
            self._count(team_id, LookupResult.ERROR)
            return None
        self._count(team_id, LookupResult.HIT)
        return answer

    def count_bypass(self, team_id: str) -> None:
        self._count(team_id, LookupResult.BYPASS)

    def store(self, key: str, answer: CachedAnswer, ttl_s: int) -> None:
        self._background.spawn(self._write(key, answer, ttl_s), "cache_write")

    async def _write(self, key: str, answer: CachedAnswer, ttl_s: int) -> None:
        payload = answer.encode()
        if len(payload) > self._max_entry_bytes:
            CACHE_WRITES.labels("too_large").inc()
            return
        try:
            async with asyncio.timeout(self._timeout_s):
                await self._redis.set(key, payload, ex=ttl_s)
        except (RedisError, TimeoutError) as exc:
            logger.warning("cache_write_failed", layer=EXACT_LAYER, error=repr(exc))
            CACHE_WRITES.labels("error").inc()
            return
        CACHE_WRITES.labels("stored").inc()

    @staticmethod
    def _count(team_id: str, result: LookupResult) -> None:
        CACHE_REQUESTS.labels(team_id, EXACT_LAYER, result).inc()
