from datetime import UTC, datetime

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from tomato_common.projection import BudgetPolicy, TeamConfig
from tomato_gateway.errors import RateLimitExceededError, StateStoreUnavailableError
from tomato_gateway.limits import BudgetPeriod, LimitsClient, RateLimitStatus

TEAM = TeamConfig(version=1, team_id="t", org_id="o", is_active=True)
BUDGETED = TEAM.model_copy(update={"budget": BudgetPolicy(limit_micro_inr=1_000)})
REDIS_DOWN = RedisConnectionError("connection refused")


class FakeMonotonic:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _client(monotonic: FakeMonotonic, fail_open_s: float = 60) -> LimitsClient:
    # Never connected: these tests only exercise the decisions taken without Redis.
    return LimitsClient(
        Redis.from_url("redis://127.0.0.1:1/0"),
        reservation_ttl_s=300,
        budget_fail_open_s=fail_open_s,
        monotonic=monotonic,
    )


@pytest.mark.parametrize(
    ("moment", "name"),
    [
        (datetime(2026, 12, 31, 18, 29, 59, tzinfo=UTC), "2026-12"),
        (datetime(2026, 12, 31, 18, 30, 0, tzinfo=UTC), "2027-01"),
        (datetime(2026, 11, 30, 18, 30, 0, tzinfo=UTC), "2026-12"),
    ],
)
def test_budget_month_follows_indian_standard_time(moment: datetime, name: str) -> None:
    assert BudgetPeriod.containing(moment).name == name


def test_budget_period_describes_its_month_and_reset() -> None:
    period = BudgetPeriod.containing(datetime(2026, 12, 15, tzinfo=UTC))

    assert period.label == "December 2026"
    assert period.reset_label == "1 January 2027 at 00:00 IST"
    assert period.ends_at == datetime(2026, 12, 31, 18, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("reset_ms", "expected"), [(450, "450ms"), (1_000, "1s"), (21_400, "22s"), (60_000, "1m0s")]
)
def test_rate_limit_reset_uses_the_openai_duration_format(reset_ms: int, expected: str) -> None:
    status = RateLimitStatus(limit=60, remaining=0, reset_ms=reset_ms)

    assert status.headers()["X-RateLimit-Reset-Requests"] == expected


def test_rate_limit_error_names_the_limit_and_the_wait() -> None:
    error = RateLimitExceededError.for_key(60, retry_after_ms=20_100, headers={})

    expected = "Rate limit of 60 requests/min exceeded for this API key. Retry after 21s."
    assert error.message == expected
    assert error.retry_after_s == 21


def test_without_redis_a_team_without_budget_is_served() -> None:
    monotonic = FakeMonotonic()
    client = _client(monotonic)

    monotonic.now += 3_600
    admission = client.admit_without_redis(TEAM, "trace", REDIS_DOWN)

    assert admission.rate_limit is None
    assert admission.reserved_micro_inr == 0


def test_without_redis_a_budgeted_team_is_served_only_for_the_fail_open_window() -> None:
    monotonic = FakeMonotonic()
    client = _client(monotonic, fail_open_s=60)

    client.admit_without_redis(BUDGETED, "first", REDIS_DOWN)
    monotonic.now += 59
    client.admit_without_redis(BUDGETED, "second", REDIS_DOWN)
    monotonic.now += 1

    with pytest.raises(StateStoreUnavailableError):
        client.admit_without_redis(BUDGETED, "third", REDIS_DOWN)
