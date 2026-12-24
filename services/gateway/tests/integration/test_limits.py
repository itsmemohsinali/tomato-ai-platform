"""Admission and settlement Lua scripts against a real Redis."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from tomato_common.projection import BudgetPolicy, TeamConfig, revoked_api_key_key
from tomato_gateway.accounting import Estimate, MeteredUsage
from tomato_gateway.errors import (
    ApiKeyRevokedError,
    BudgetExceededError,
    RateLimitExceededError,
    StateStoreUnavailableError,
)
from tomato_gateway.limits import Admission, LimitsClient
from tomato_gateway.schemas import TokenUsage

pytestmark = pytest.mark.integration

TEAM_ID = "team-l"
DECEMBER = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
BUDGET_KEY = "budget:{team-l}:2026-12"
RESERVATIONS_KEY = "budget:{team-l}:2026-12:resv"
SMALL = Estimate(cost_micro_inr=60, tokens=600)


def _team(*, rpm: dict[str, int] | None = None, budget: BudgetPolicy | None = None) -> TeamConfig:
    return TeamConfig(
        version=1,
        team_id=TEAM_ID,
        org_id="org",
        is_active=True,
        key_rpm=rpm or {},
        budget=budget,
    )


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(DECEMBER)


@pytest.fixture
def limits(redis: Redis, clock: Clock) -> LimitsClient:
    return LimitsClient(redis, reservation_ttl_s=300, budget_fail_open_s=60, clock=clock)


Admit = Callable[..., Any]


@pytest.fixture
def admit(redis: Redis, limits: LimitsClient) -> Admit:
    counter = 0

    async def run(team: TeamConfig, key_id: str = "key-1", estimate: Estimate = SMALL) -> Admission:
        nonlocal counter
        counter += 1
        async with redis.pipeline(transaction=False) as pipe:
            admission_from = await limits.queue_preflight(
                pipe, team, key_id, estimate, f"trace-{counter}"
            )
            results = await pipe.execute()
        return admission_from(results)

    return run


def _metered(cost: int, tokens: int) -> MeteredUsage:
    return MeteredUsage(TokenUsage(prompt_tokens=tokens), cost, is_estimated=False)


async def test_rpm_allows_n_requests_then_refuses_with_retry_after(admit: Admit) -> None:
    team = _team(rpm={"key-1": 2})

    first = await admit(team)
    second = await admit(team)
    with pytest.raises(RateLimitExceededError) as refused:
        await admit(team)

    assert first.rate_limit.remaining == 1
    assert second.rate_limit.remaining == 0
    assert 1 <= (refused.value.retry_after_s or 0) <= 30
    assert refused.value.headers["X-RateLimit-Remaining-Requests"] == "0"
    assert refused.value.headers["X-RateLimit-Limit-Requests"] == "2"


async def test_rpm_allows_a_request_again_after_one_interval(admit: Admit) -> None:
    team = _team(rpm={"key-1": 60})
    for _ in range(60):
        await admit(team)
    with pytest.raises(RateLimitExceededError):
        await admit(team)

    await asyncio.sleep(1.05)

    await admit(team)
    with pytest.raises(RateLimitExceededError):
        await admit(team)


async def test_refused_requests_do_not_use_up_rate_limit_slots(admit: Admit) -> None:
    team = _team(rpm={"key-1": 60})
    for _ in range(60):
        await admit(team)
    for _ in range(5):
        with pytest.raises(RateLimitExceededError):
            await admit(team)

    await asyncio.sleep(1.05)

    await admit(team)


async def test_each_key_of_a_team_has_its_own_rate_limit(admit: Admit) -> None:
    team = _team(rpm={"key-1": 1, "key-2": 1})

    await admit(team, "key-1")
    await admit(team, "key-2")
    with pytest.raises(RateLimitExceededError):
        await admit(team, "key-1")


async def test_key_without_a_limit_is_never_rate_limited(admit: Admit) -> None:
    team = _team(rpm={"other-key": 1})

    for _ in range(20):
        admission = await admit(team)

    assert admission.rate_limit is None


@pytest.mark.parametrize(
    ("spent", "admitted"),
    [(999, True), (1_000, False), (1_001, False)],
    ids=["limit-minus-one", "at-limit", "over-limit"],
)
async def test_budget_boundaries(redis: Redis, admit: Admit, spent: int, admitted: bool) -> None:
    await redis.hset(BUDGET_KEY, "spent_micro_inr", spent)
    team = _team(budget=BudgetPolicy(limit_micro_inr=1_000))

    if admitted:
        admission = await admit(team)
        assert admission.reserved_micro_inr == 1
    else:
        with pytest.raises(BudgetExceededError):
            await admit(team)


async def test_in_flight_reservations_count_against_the_budget(admit: Admit) -> None:
    team = _team(budget=BudgetPolicy(limit_micro_inr=100))

    first = await admit(team)
    second = await admit(team)
    with pytest.raises(BudgetExceededError):
        await admit(team)

    assert (first.reserved_micro_inr, second.reserved_micro_inr) == (60, 40)


async def test_strict_budget_refuses_a_request_whose_estimate_does_not_fit(admit: Admit) -> None:
    team = _team(budget=BudgetPolicy(limit_micro_inr=100, strict=True))

    await admit(team)
    with pytest.raises(BudgetExceededError):
        await admit(team)


async def test_zero_budget_refuses_the_first_request(admit: Admit) -> None:
    with pytest.raises(BudgetExceededError, match=r"₹0\.00 .* \(December 2026\)"):
        await admit(_team(budget=BudgetPolicy(limit_micro_inr=0)))


async def test_token_budget_is_enforced_without_a_rupee_budget(redis: Redis, admit: Admit) -> None:
    await redis.hset(BUDGET_KEY, mapping={"spent_micro_inr": 10**12, "spent_tokens": 1_000})
    team = _team(budget=BudgetPolicy(limit_tokens=1_000))

    with pytest.raises(BudgetExceededError, match="1,000 tokens") as refused:
        await admit(team)

    assert refused.value.code == "budget_exceeded"


async def test_budget_error_names_the_reset_and_retry_after_counts_down_to_it(
    admit: Admit,
) -> None:
    with pytest.raises(BudgetExceededError) as refused:
        await admit(_team(budget=BudgetPolicy(limit_micro_inr=0)))

    assert "It resets on 1 January 2027 at 00:00 IST." in refused.value.message
    # From 10 December 12:00 UTC to 31 December 18:30 UTC.
    assert refused.value.retry_after_s == (21 * 24 * 3600) + (6 * 3600) + 1800
    assert refused.value.status_code == 429


async def test_settle_charges_actual_usage_and_frees_the_reservation(
    redis: Redis, limits: LimitsClient, admit: Admit
) -> None:
    team = _team(budget=BudgetPolicy(limit_micro_inr=100))
    admission = await admit(team)

    await limits.settle(admission, _metered(cost=10, tokens=7))

    assert await redis.hgetall(BUDGET_KEY) == {b"spent_micro_inr": b"10", b"spent_tokens": b"7"}
    assert await redis.hlen(RESERVATIONS_KEY) == 0
    assert (await admit(team)).reserved_micro_inr == 60
    assert await redis.pttl(BUDGET_KEY) > 0


async def test_settle_without_usage_only_frees_the_reservation(
    redis: Redis, limits: LimitsClient, admit: Admit
) -> None:
    admission = await admit(_team(budget=BudgetPolicy(limit_micro_inr=100)))

    await limits.settle(admission, None)

    assert await redis.exists(BUDGET_KEY, RESERVATIONS_KEY) == 0


async def test_spend_is_counted_for_a_team_without_a_budget(
    redis: Redis, limits: LimitsClient, admit: Admit
) -> None:
    admission = await admit(_team())

    await limits.settle(admission, _metered(cost=25, tokens=3))

    assert await redis.hget(BUDGET_KEY, "spent_micro_inr") == b"25"


async def test_reservation_of_a_crashed_request_expires_by_itself(
    redis: Redis, clock: Clock, admit: Admit
) -> None:
    limits = LimitsClient(redis, reservation_ttl_s=1, budget_fail_open_s=60, clock=clock)
    team = _team(budget=BudgetPolicy(limit_micro_inr=60))
    async with redis.pipeline(transaction=False) as pipe:
        admission_from = await limits.queue_preflight(pipe, team, "key-1", SMALL, "crashed")
        admission_from(await pipe.execute())
    with pytest.raises(BudgetExceededError):
        await admit(team)

    await asyncio.sleep(1.2)

    assert (await admit(team)).reserved_micro_inr == 60


async def test_revoked_key_is_refused_and_nothing_is_written(redis: Redis, admit: Admit) -> None:
    await redis.set(revoked_api_key_key(TEAM_ID, "key-1"), 1)

    with pytest.raises(ApiKeyRevokedError):
        await admit(_team(rpm={"key-1": 5}, budget=BudgetPolicy(limit_micro_inr=100)))

    assert await redis.exists("rl:{team-l}:key-1", RESERVATIONS_KEY) == 0


async def test_request_refused_by_budget_uses_no_rate_limit_slot(
    redis: Redis, admit: Admit
) -> None:
    with pytest.raises(BudgetExceededError):
        await admit(_team(rpm={"key-1": 5}, budget=BudgetPolicy(limit_micro_inr=0)))

    assert await redis.exists("rl:{team-l}:key-1") == 0


async def test_a_new_month_starts_with_nothing_spent(
    redis: Redis, clock: Clock, limits: LimitsClient, admit: Admit
) -> None:
    team = _team(budget=BudgetPolicy(limit_micro_inr=100))
    admission = await admit(team)
    await limits.settle(admission, _metered(cost=100, tokens=1))
    with pytest.raises(BudgetExceededError):
        await admit(team)

    clock.now = datetime(2026, 12, 31, 18, 30, tzinfo=UTC)

    assert (await admit(team)).period.name == "2027-01"
    assert await redis.hget(BUDGET_KEY, "spent_micro_inr") == b"100"


async def test_a_successful_admission_resets_the_fail_open_window(
    redis: Redis, clock: Clock, admit: Admit
) -> None:
    now = [0.0]
    limits = LimitsClient(
        redis, reservation_ttl_s=300, budget_fail_open_s=60, clock=clock, monotonic=lambda: now[0]
    )
    team = _team(budget=BudgetPolicy(limit_micro_inr=1_000))
    down = RedisConnectionError("down")
    limits.admit_without_redis(team, "a", down)
    now[0] = 59.0
    async with redis.pipeline(transaction=False) as pipe:
        admission_from = await limits.queue_preflight(pipe, team, "key-1", SMALL, "b")
        admission_from(await pipe.execute())

    now[0] = 61.0
    limits.admit_without_redis(team, "c", down)
    now[0] = 121.0
    with pytest.raises(StateStoreUnavailableError):
        limits.admit_without_redis(team, "d", down)
