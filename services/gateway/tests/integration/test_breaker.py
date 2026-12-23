import asyncio
from collections.abc import AsyncIterator

import pytest
from redis.asyncio import Redis

from tomato_gateway.breaker import BreakerState, CallOutcome, CircuitBreakerClient
from tomato_gateway.settings import BreakerSettings

pytestmark = pytest.mark.integration

PROVIDER = "openai"
SUCCESS, FAILURE = CallOutcome.SUCCESS, CallOutcome.FAILURE
# Redis time cannot be faked, so cooldowns are shortened instead and the tests wait them out.
SHORT_COOLDOWN = BreakerSettings(
    min_calls=10, consecutive_failures=100, cooldown_ms=150, max_cooldown_ms=1_000
)


def _breaker(redis: Redis, settings: BreakerSettings = SHORT_COOLDOWN) -> CircuitBreakerClient:
    return CircuitBreakerClient(redis, settings, ttft_alpha=0.2, ttft_ttl_s=60)


async def _state(breaker: CircuitBreakerClient) -> BreakerState:
    return (await breaker.read_health([PROVIDER], [])).of(PROVIDER).state


async def _record(breaker: CircuitBreakerClient, *outcomes: CallOutcome) -> None:
    for outcome in outcomes:
        await breaker.record_outcome(PROVIDER, outcome)


async def _trip(breaker: CircuitBreakerClient) -> None:
    await _record(breaker, *[FAILURE] * 10)
    assert await _state(breaker) is BreakerState.OPEN


async def _wait_for_half_open(breaker: CircuitBreakerClient) -> None:
    for _ in range(100):
        if await _state(breaker) is BreakerState.HALF_OPEN:
            return
        await asyncio.sleep(0.02)
    pytest.fail("breaker never became half-open")


@pytest.fixture
async def second_redis(redis_url: str) -> AsyncIterator[Redis]:
    client = Redis.from_url(redis_url)
    yield client
    await client.aclose()


async def test_breaker_opens_when_failure_rate_reaches_threshold(redis: Redis) -> None:
    breaker = _breaker(redis)
    await _record(breaker, *[SUCCESS] * 5, *[FAILURE] * 4)
    assert await _state(breaker) is BreakerState.CLOSED

    await _record(breaker, FAILURE)

    assert await _state(breaker) is BreakerState.OPEN


async def test_breaker_stays_closed_below_minimum_calls(redis: Redis) -> None:
    breaker = _breaker(redis)

    await _record(breaker, *[FAILURE] * 9)

    assert await _state(breaker) is BreakerState.CLOSED


async def test_breaker_opens_after_consecutive_failures_below_minimum_calls(redis: Redis) -> None:
    breaker = _breaker(redis, SHORT_COOLDOWN.model_copy(update={"consecutive_failures": 3}))

    await _record(breaker, FAILURE, FAILURE, FAILURE)

    assert await _state(breaker) is BreakerState.OPEN


async def test_success_resets_the_consecutive_failure_count(redis: Redis) -> None:
    breaker = _breaker(redis, SHORT_COOLDOWN.model_copy(update={"consecutive_failures": 3}))

    await _record(breaker, FAILURE, FAILURE, SUCCESS, FAILURE, FAILURE)

    assert await _state(breaker) is BreakerState.CLOSED


async def test_open_breaker_becomes_half_open_when_cooldown_expires(redis: Redis) -> None:
    breaker = _breaker(redis)
    await _trip(breaker)

    await _wait_for_half_open(breaker)


async def test_outcomes_recorded_while_open_change_nothing(redis: Redis) -> None:
    breaker = _breaker(redis)
    await _trip(breaker)

    await _record(breaker, *[SUCCESS] * 5)

    assert await _state(breaker) is BreakerState.OPEN


async def test_only_one_request_wins_the_half_open_probe_slot(redis: Redis) -> None:
    breaker = _breaker(redis)

    results = await asyncio.gather(
        *(breaker.try_acquire_probe(PROVIDER, f"trace-{n}") for n in range(5))
    )

    assert sorted(results) == [False, False, False, False, True]


async def test_probe_successes_close_the_breaker_and_clear_its_state(redis: Redis) -> None:
    breaker = _breaker(redis)
    await _trip(breaker)
    await _wait_for_half_open(breaker)

    for attempt in range(3):
        assert await breaker.try_acquire_probe(PROVIDER, f"probe-{attempt}")
        await breaker.record_outcome(PROVIDER, SUCCESS, probe_token=f"probe-{attempt}")

    assert await _state(breaker) is BreakerState.CLOSED
    assert await redis.exists("cb:{openai}", "cb:{openai}:open", "cb:{openai}:probe") == 0


async def test_non_probe_outcomes_do_not_close_a_half_open_breaker(redis: Redis) -> None:
    breaker = _breaker(redis)
    await _trip(breaker)
    await _wait_for_half_open(breaker)

    await _record(breaker, *[SUCCESS] * 5)

    assert await _state(breaker) is BreakerState.HALF_OPEN


async def test_probe_failure_reopens_with_doubled_cooldown_up_to_the_cap(redis: Redis) -> None:
    settings = SHORT_COOLDOWN.model_copy(update={"cooldown_ms": 150, "max_cooldown_ms": 250})
    breaker = _breaker(redis, settings)
    await _trip(breaker)
    cooldowns = []
    for attempt in range(2):
        await _wait_for_half_open(breaker)
        assert await breaker.try_acquire_probe(PROVIDER, f"probe-{attempt}")
        await breaker.record_outcome(PROVIDER, FAILURE, probe_token=f"probe-{attempt}")
        assert await _state(breaker) is BreakerState.OPEN
        cooldowns.append(int(await redis.hget("cb:{openai}", "cooldown_ms")))

    assert cooldowns == [250, 250]
    assert 0 < await redis.pttl("cb:{openai}:open") <= 250


async def test_first_probe_failure_doubles_the_cooldown(redis: Redis) -> None:
    breaker = _breaker(redis)
    await _trip(breaker)
    await _wait_for_half_open(breaker)
    assert await breaker.try_acquire_probe(PROVIDER, "probe")

    await breaker.record_outcome(PROVIDER, FAILURE, probe_token="probe")

    assert int(await redis.hget("cb:{openai}", "cooldown_ms")) == 300
    assert await redis.exists("cb:{openai}:probe") == 0


async def test_releasing_a_probe_only_frees_the_slot_its_owner_holds(redis: Redis) -> None:
    breaker = _breaker(redis)
    assert await breaker.try_acquire_probe(PROVIDER, "owner")

    await breaker.release_probe(PROVIDER, "someone-else")
    assert not await breaker.try_acquire_probe(PROVIDER, "late")

    await breaker.release_probe(PROVIDER, "owner")
    assert await breaker.try_acquire_probe(PROVIDER, "late")


async def test_rate_limit_cooldown_skips_the_provider_without_tripping_it(redis: Redis) -> None:
    breaker = _breaker(redis)

    await breaker.cool_down(PROVIDER, 0.5)

    health = (await breaker.read_health([PROVIDER], [])).of(PROVIDER)
    assert health.is_cooling_down
    assert health.state is BreakerState.CLOSED
    assert 0 < await redis.pttl("cooldown:{openai}") <= 500


async def test_breaker_state_is_shared_between_gateway_replicas(
    redis: Redis, second_redis: Redis
) -> None:
    replica_a, replica_b = _breaker(redis), _breaker(second_redis)

    await _record(replica_a, *[FAILURE] * 5)
    await _record(replica_b, *[FAILURE] * 5)

    assert await _state(replica_a) is BreakerState.OPEN
    assert await _state(replica_b) is BreakerState.OPEN


async def test_ttft_average_follows_new_samples(redis: Redis) -> None:
    breaker = _breaker(redis)

    await breaker.record_ttft("openai/gpt-4.1-mini", 100)
    await breaker.record_ttft("openai/gpt-4.1-mini", 200)

    snapshot = await breaker.read_health([PROVIDER], ["openai/gpt-4.1-mini", "unmeasured"])
    assert snapshot.ttft_ms == {"openai/gpt-4.1-mini": 120.0}
    assert await redis.pttl("stats:ttft:{openai/gpt-4.1-mini}") > 0
