import random

import pytest
from redis.asyncio import Redis

from tomato_gateway.attempts import full_jitter_backoff_s
from tomato_gateway.breaker import HEALTHY, CircuitBreakerClient
from tomato_gateway.settings import BreakerSettings


@pytest.mark.parametrize(("retry", "ceiling"), [(0, 0.1), (1, 0.2), (3, 0.8), (10, 2.0)])
def test_backoff_stays_within_exponential_ceiling_and_cap(retry: int, ceiling: float) -> None:
    rng = random.Random(7)

    delays = [full_jitter_backoff_s(retry, 0.1, 2.0, rng) for _ in range(500)]

    assert all(0 <= delay <= ceiling for delay in delays)
    # Full jitter: the whole interval is used, not just its upper end.
    assert min(delays) < ceiling * 0.1 < ceiling * 0.9 < max(delays)


def test_backoff_is_deterministic_for_a_seed() -> None:
    first = [full_jitter_backoff_s(n, 0.1, 2.0, random.Random(1)) for n in range(5)]
    second = [full_jitter_backoff_s(n, 0.1, 2.0, random.Random(1)) for n in range(5)]

    assert first == second


async def test_breaker_reads_fail_open_when_redis_is_unreachable() -> None:
    redis = Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2)
    breaker = CircuitBreakerClient(redis, BreakerSettings(), ttft_alpha=0.2, ttft_ttl_s=60)
    try:
        snapshot = await breaker.read_health(["openai"], ["openai/gpt-4.1-mini"])
        acquired = await breaker.try_acquire_probe("openai", "trace")
    finally:
        await redis.aclose()

    assert snapshot.of("openai") == HEALTHY
    assert snapshot.ttft_ms == {}
    assert acquired
