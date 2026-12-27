import asyncio
from collections.abc import Callable

import pytest
from prometheus_client import REGISTRY
from redis.asyncio import Redis

from tomato_common.projection import RoutePolicy
from tomato_gateway.background import BackgroundTasks
from tomato_gateway.cache import ResponseCache
from tomato_gateway.cache_rules import CachedAnswer, CacheKeys, exact_key
from tomato_gateway.schemas import ChatCompletionRequest, TokenUsage

pytestmark = pytest.mark.integration

ANSWER = CachedAnswer(
    model="gpt-4.1-mini",
    provider="openai",
    content="On its way.",
    usage=TokenUsage(prompt_tokens=9, completion_tokens=4),
    cost_micro_inr=13,
)


@pytest.fixture
def background() -> BackgroundTasks:
    return BackgroundTasks(limit=100)


@pytest.fixture
def cache(redis: Redis, background: BackgroundTasks) -> ResponseCache:
    return ResponseCache(
        redis, background, timeout_s=2.0, max_entry_bytes=10_000, embed_timeout_s=1.0
    )


@pytest.fixture
def key_for(make_request: Callable[..., ChatCompletionRequest]) -> Callable[[str], str]:
    request = make_request()

    def key(team_id: str) -> str:
        return exact_key(team_id, "default", RoutePolicy(), request)

    return key


def _lookups(team_id: str, result: str) -> float:
    labels = {"team": team_id, "layer": "exact", "result": result}
    return REGISTRY.get_sample_value("cache_requests_total", labels) or 0.0


async def _find(cache: ResponseCache, team_id: str, key: str) -> CachedAnswer | None:
    hit = await cache.find(team_id, CacheKeys(key), threshold=0.9)
    return hit.answer if hit else None


def _writes(result: str) -> float:
    return (
        REGISTRY.get_sample_value("cache_writes_total", {"layer": "exact", "result": result}) or 0.0
    )


async def test_stored_answer_is_found_under_its_key(
    cache: ResponseCache, background: BackgroundTasks, key_for: Callable[[str], str]
) -> None:
    hits_before = _lookups("team-a", "hit")

    cache.store(CacheKeys(key_for("team-a")), ANSWER, ttl_s=60)
    await background.drain(5)

    assert await _find(cache, "team-a", key_for("team-a")) == ANSWER
    assert _lookups("team-a", "hit") == hits_before + 1


async def test_another_teams_identical_request_misses(
    cache: ResponseCache, background: BackgroundTasks, key_for: Callable[[str], str]
) -> None:
    misses_before = _lookups("team-b", "miss")
    cache.store(CacheKeys(key_for("team-a")), ANSWER, ttl_s=60)
    await background.drain(5)

    assert await _find(cache, "team-b", key_for("team-b")) is None
    assert _lookups("team-b", "miss") == misses_before + 1


async def test_entry_expires_after_its_ttl(
    cache: ResponseCache, background: BackgroundTasks, key_for: Callable[[str], str], redis: Redis
) -> None:
    cache.store(CacheKeys(key_for("team-a")), ANSWER, ttl_s=1)
    await background.drain(5)
    assert await redis.ttl(key_for("team-a")) in {0, 1}

    await asyncio.sleep(1.2)

    assert await _find(cache, "team-a", key_for("team-a")) is None


async def test_storing_the_same_request_again_keeps_one_entry(
    cache: ResponseCache, background: BackgroundTasks, key_for: Callable[[str], str], redis: Redis
) -> None:
    newer = ANSWER.model_copy(update={"content": "Delivered."})

    cache.store(CacheKeys(key_for("team-a")), ANSWER, ttl_s=60)
    await background.drain(5)
    cache.store(CacheKeys(key_for("team-a")), newer, ttl_s=60)
    await background.drain(5)

    assert [key async for key in redis.scan_iter("cache:x:*")] == [key_for("team-a").encode()]
    assert await _find(cache, "team-a", key_for("team-a")) == newer


async def test_answer_larger_than_the_entry_cap_is_not_written(
    redis: Redis, background: BackgroundTasks, key_for: Callable[[str], str]
) -> None:
    small_cache = ResponseCache(
        redis, background, timeout_s=2.0, max_entry_bytes=50, embed_timeout_s=1.0
    )
    too_large_before = _writes("too_large")

    small_cache.store(CacheKeys(key_for("team-a")), ANSWER, ttl_s=60)
    await background.drain(5)

    assert await redis.exists(key_for("team-a")) == 0
    assert _writes("too_large") == too_large_before + 1


async def test_unreadable_entry_is_a_miss(
    cache: ResponseCache, redis: Redis, key_for: Callable[[str], str]
) -> None:
    errors_before = _lookups("team-a", "error")
    await redis.set(key_for("team-a"), b"not an answer", ex=60)

    assert await _find(cache, "team-a", key_for("team-a")) is None
    assert _lookups("team-a", "error") == errors_before + 1


async def test_unreachable_redis_is_a_miss_and_a_dropped_write(
    background: BackgroundTasks, key_for: Callable[[str], str]
) -> None:
    unreachable = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    cache = ResponseCache(
        unreachable, background, timeout_s=1.0, max_entry_bytes=10_000, embed_timeout_s=1.0
    )
    errors_before = _lookups("team-a", "error")
    write_errors_before = _writes("error")

    assert await _find(cache, "team-a", key_for("team-a")) is None
    cache.store(CacheKeys(key_for("team-a")), ANSWER, ttl_s=60)
    await background.drain(5)

    assert _lookups("team-a", "error") == errors_before + 1
    assert _writes("error") == write_errors_before + 1
    await unreachable.aclose()


async def test_slow_redis_is_a_miss_within_the_timeout(
    redis: Redis, background: BackgroundTasks, key_for: Callable[[str], str]
) -> None:
    impatient = ResponseCache(
        redis, background, timeout_s=0.000_001, max_entry_bytes=10_000, embed_timeout_s=1.0
    )
    errors_before = _lookups("team-a", "error")

    assert await _find(impatient, "team-a", key_for("team-a")) is None
    assert _lookups("team-a", "error") == errors_before + 1


async def test_bypass_is_counted_for_the_hit_rate(cache: ResponseCache) -> None:
    before = _lookups("team-a", "bypass")

    cache.count_bypass("team-a")

    assert _lookups("team-a", "bypass") == before + 1
