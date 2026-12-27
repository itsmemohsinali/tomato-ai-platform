"""The response cache in `redis-cache`: a lookup never fails a request, a write never delays one."""

import asyncio
import binascii
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

import orjson
import structlog
from prometheus_client import Counter
from pydantic import BaseModel, ConfigDict, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato_common.traces import CacheStatus
from tomato_gateway.background import BackgroundTasks
from tomato_gateway.cache_rules import CachedAnswer, CacheKeys, Question
from tomato_gateway.embeddings import Embedding, EmbeddingClient, EmbeddingError

logger = structlog.get_logger(__name__)

EXACT_LAYER = "exact"
SEMANTIC_LAYER = "semantic"
# A write happens after the response, so it can wait for a busy embedding server.
WRITE_EMBED_TIMEOUT_S = 2.0
CACHE_REQUESTS = Counter(
    "cache_requests_total",
    "Response cache lookups by team, layer and result. The semantic layer is asked only after "
    "an exact miss; hit rate is the hits of both layers over all exact lookups.",
    ["team", "layer", "result"],
)
CACHE_WRITES = Counter(
    "cache_writes_total", "Response cache writes by layer and result.", ["layer", "result"]
)


class LookupResult(StrEnum):
    HIT = "hit"
    MISS = "miss"
    BYPASS = "bypass"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class CacheHit:
    answer: CachedAnswer
    status: CacheStatus
    # How alike the two questions are; None for an exact hit.
    similarity: float | None = None


class _SemanticEntry(BaseModel):
    """The latest answer to a question's telling words, with the vector of its full wording."""

    model_config = ConfigDict(frozen=True)

    vector: str
    answer: CachedAnswer

    def encode(self) -> bytes:
        return orjson.dumps(self.model_dump(mode="json"))

    @classmethod
    def decode(cls, data: bytes | str) -> Self:
        return cls.model_validate_json(data)


class ResponseCache:
    """Answers kept per team, each expiring after its route's TTL.

    An answer is found again by its exact request or, with an embedding server, by the telling
    words of its question when the two wordings also mean the same. `redis-cache` evicts and
    never persists, so any entry may vanish: that is a miss. A slow or failing Redis or
    embedding server is a miss too, logged and counted, never an error for the caller.
    """

    def __init__(
        self,
        redis: Redis,
        background: BackgroundTasks,
        *,
        timeout_s: float,
        max_entry_bytes: int,
        embeddings: EmbeddingClient | None = None,
        embed_timeout_s: float,
    ) -> None:
        self._redis = redis
        self._background = background
        self._timeout_s = timeout_s
        self._max_entry_bytes = max_entry_bytes
        self._embeddings = embeddings
        self._embed_timeout_s = embed_timeout_s

    async def find(self, team_id: str, keys: CacheKeys, threshold: float) -> CacheHit | None:
        """The stored answer to this request, or to the same question in other words.

        Both layers are read in one round trip. The question is embedded only when an answer to
        the same telling words exists, so an ordinary miss never waits for the model.
        """
        question = keys.question if self._embeddings is not None else None
        wanted = [keys.exact] if question is None else [keys.exact, question.key]
        try:
            async with asyncio.timeout(self._timeout_s):
                exact, *similar = await self._redis.mget(wanted)
        except (RedisError, TimeoutError) as exc:
            logger.warning("cache_lookup_failed", layer=EXACT_LAYER, error=repr(exc))
            self._count(team_id, EXACT_LAYER, LookupResult.ERROR)
            return None
        if answer := self._read_exact(team_id, exact):
            return CacheHit(answer, CacheStatus.EXACT)
        if question is None:
            return None
        return await self._match(team_id, question, similar[0], threshold)

    def _read_exact(self, team_id: str, payload: bytes | str | None) -> CachedAnswer | None:
        if payload is None:
            self._count(team_id, EXACT_LAYER, LookupResult.MISS)
            return None
        try:
            answer = CachedAnswer.decode(payload)
        except ValidationError as exc:
            logger.warning("cache_entry_unreadable", layer=EXACT_LAYER, error=repr(exc))
            self._count(team_id, EXACT_LAYER, LookupResult.ERROR)
            return None
        self._count(team_id, EXACT_LAYER, LookupResult.HIT)
        return answer

    async def _match(
        self, team_id: str, question: Question, payload: bytes | str | None, threshold: float
    ) -> CacheHit | None:
        if payload is None or self._embeddings is None:
            self._count(team_id, SEMANTIC_LAYER, LookupResult.MISS)
            return None
        try:
            entry = _SemanticEntry.decode(payload)
            stored = Embedding.decode(entry.vector)
            asked = await self._embeddings.embed(question.text, timeout_s=self._embed_timeout_s)
        except (ValidationError, ValueError, binascii.Error, EmbeddingError) as exc:
            logger.warning("cache_lookup_failed", layer=SEMANTIC_LAYER, error=repr(exc))
            self._count(team_id, SEMANTIC_LAYER, LookupResult.ERROR)
            return None
        similarity = asked.similarity(stored)
        if similarity < threshold:
            self._count(team_id, SEMANTIC_LAYER, LookupResult.MISS)
            return None
        self._count(team_id, SEMANTIC_LAYER, LookupResult.HIT)
        return CacheHit(entry.answer, CacheStatus.SEMANTIC, similarity)

    def count_bypass(self, team_id: str) -> None:
        self._count(team_id, EXACT_LAYER, LookupResult.BYPASS)

    def store(self, keys: CacheKeys, answer: CachedAnswer, ttl_s: int) -> None:
        self._background.spawn(
            self._write(EXACT_LAYER, keys.exact, answer.encode(), ttl_s), "cache_write"
        )
        if keys.question is not None and self._embeddings is not None:
            self._background.spawn(
                self._write_semantic(self._embeddings, keys.question, answer, ttl_s),
                "semantic_cache_write",
            )

    async def _write_semantic(
        self, embeddings: EmbeddingClient, question: Question, answer: CachedAnswer, ttl_s: int
    ) -> None:
        try:
            vector = await embeddings.embed(question.text, timeout_s=WRITE_EMBED_TIMEOUT_S)
        except EmbeddingError as exc:
            logger.warning("cache_write_failed", layer=SEMANTIC_LAYER, error=repr(exc))
            CACHE_WRITES.labels(SEMANTIC_LAYER, "error").inc()
            return
        entry = _SemanticEntry(vector=vector.encode(), answer=answer)
        await self._write(SEMANTIC_LAYER, question.key, entry.encode(), ttl_s)

    async def _write(self, layer: str, key: str, payload: bytes, ttl_s: int) -> None:
        if len(payload) > self._max_entry_bytes:
            CACHE_WRITES.labels(layer, "too_large").inc()
            return
        try:
            async with asyncio.timeout(self._timeout_s):
                await self._redis.set(key, payload, ex=ttl_s)
        except (RedisError, TimeoutError) as exc:
            logger.warning("cache_write_failed", layer=layer, error=repr(exc))
            CACHE_WRITES.labels(layer, "error").inc()
            return
        CACHE_WRITES.labels(layer, "stored").inc()

    @staticmethod
    def _count(team_id: str, layer: str, result: LookupResult) -> None:
        CACHE_REQUESTS.labels(team_id, layer, result).inc()
