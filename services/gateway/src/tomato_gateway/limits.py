"""Per-key rate limits and per-team budgets, enforced atomically in Redis for all replicas.

A request is admitted by one Lua script (revocation, GCRA, budget reservation) that runs in the
same pipeline as the breaker read, so admission costs no extra round trip. After the response,
`settle` frees the reservation and charges what the provider reported.
"""

import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import structlog
from redis.asyncio import Redis
from redis.asyncio.client import Pipeline
from redis.exceptions import RedisError

from tomato_common.money import format_inr
from tomato_common.projection import BudgetPolicy, TeamConfig, revoked_api_key_key
from tomato_gateway.accounting import Estimate, MeteredUsage
from tomato_gateway.errors import (
    ApiKeyRevokedError,
    BudgetExceededError,
    RateLimitExceededError,
    StateStoreUnavailableError,
)

logger = structlog.get_logger(__name__)

SCRIPTS_DIR = Path(__file__).parent / "redis_scripts"
# Tomato's finance month is Indian; IST has no daylight saving, so a fixed offset is exact.
IST = timezone(timedelta(hours=5, minutes=30), "IST")
# Spend counters outlive their month so finance can still read last month's totals.
BUDGET_RETENTION = timedelta(days=35)
NO_LIMIT = -1


def _rate_key(team_id: str, key_id: str) -> str:
    return f"rl:{{{team_id}}}:{key_id}"


def _budget_key(team_id: str, period: str) -> str:
    return f"budget:{{{team_id}}}:{period}"


def _reservations_key(team_id: str, period: str) -> str:
    return f"budget:{{{team_id}}}:{period}:resv"


@dataclass(frozen=True, slots=True)
class BudgetPeriod:
    """One calendar month in IST, e.g. name '2026-12'."""

    name: str
    starts_at: datetime
    ends_at: datetime

    @classmethod
    def containing(cls, moment: datetime) -> "BudgetPeriod":
        local = moment.astimezone(IST)
        starts_at = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        next_year, next_month = divmod(local.month, 12)
        ends_at = starts_at.replace(year=local.year + next_year, month=next_month + 1)
        return cls(f"{local.year:04d}-{local.month:02d}", starts_at, ends_at)

    @property
    def label(self) -> str:
        return self.starts_at.strftime("%B %Y")

    @property
    def reset_label(self) -> str:
        return f"{self.ends_at.day} {self.ends_at.strftime('%B %Y')} at 00:00 IST"


@dataclass(frozen=True, slots=True)
class RateLimitStatus:
    limit: int
    remaining: int
    reset_ms: int

    def headers(self) -> dict[str, str]:
        return {
            "X-RateLimit-Limit-Requests": str(self.limit),
            "X-RateLimit-Remaining-Requests": str(self.remaining),
            "X-RateLimit-Reset-Requests": _duration(self.reset_ms),
        }


@dataclass(frozen=True, slots=True)
class Admission:
    """An admitted request and what it holds until `settle`."""

    team_id: str
    trace_id: str
    period: BudgetPeriod
    rate_limit: RateLimitStatus | None
    reserved_micro_inr: int = 0
    reserved_tokens: int = 0


class LimitsClient:
    def __init__(
        self,
        redis: Redis,
        *,
        reservation_ttl_s: int,
        budget_fail_open_s: float,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._redis = redis
        self._reservation_ttl_ms = reservation_ttl_s * 1000
        self._budget_fail_open_s = budget_fail_open_s
        self._clock = clock
        self._monotonic = monotonic
        # When this replica first saw admission fail; None while Redis answers.
        self._failing_since: float | None = None
        self._preflight = redis.register_script(_load("preflight.lua"))
        self._settle = redis.register_script(_load("settle_budget.lua"))

    async def queue_preflight(
        self,
        pipe: Pipeline,
        team: TeamConfig,
        key_id: str,
        estimate: Estimate,
        trace_id: str,
    ) -> Callable[[Sequence[Any]], Admission]:
        """Add the admission script to `pipe`; the returned function reads its result and
        raises 401/429 when the request is refused."""
        period = BudgetPeriod.containing(self._clock())
        rpm = team.key_rpm.get(key_id, 0)
        budget = team.budget
        # With a pipeline client this only queues the script; the pipeline runs it.
        await self._preflight(
            keys=[
                revoked_api_key_key(team.team_id, key_id),
                _rate_key(team.team_id, key_id),
                _budget_key(team.team_id, period.name),
                _reservations_key(team.team_id, period.name),
            ],
            args=[
                rpm,
                _limit(budget.limit_micro_inr if budget else None),
                _limit(budget.limit_tokens if budget else None),
                1 if budget and budget.strict else 0,
                estimate.cost_micro_inr,
                estimate.tokens,
                trace_id,
                self._reservation_ttl_ms,
            ],
            client=pipe,
        )

        def admission(results: Sequence[Any]) -> Admission:
            self._failing_since = None
            return self._admission(results[0], team, rpm, period, trace_id)

        return admission

    def admit_without_redis(self, team: TeamConfig, trace_id: str, error: RedisError) -> Admission:
        """Redis is unreachable: serve without limits, except that a team with a budget is
        refused once this replica has been unable to check for `budget_fail_open_s`.

        A short blip must not take every team down; a long outage must not become
        unlimited spending. Rate limits stay open: they protect fairness, not money.
        """
        now = self._monotonic()
        if self._failing_since is None:
            self._failing_since = now
        logger.warning("limits_skipped", team_id=team.team_id, error=str(error))
        if team.budget is not None and now - self._failing_since >= self._budget_fail_open_s:
            raise StateStoreUnavailableError(
                "Budgets cannot be checked right now. Retry shortly."
            ) from error
        return Admission(team.team_id, trace_id, BudgetPeriod.containing(self._clock()), None)

    async def settle(self, admission: Admission, metered: MeteredUsage | None) -> None:
        """Free the reservation and charge the actual usage; retried once on a Redis error."""
        cost = metered.cost_micro_inr if metered else 0
        tokens = metered.usage.total_tokens if metered else 0
        period = admission.period
        expire_at_ms = int((period.ends_at + BUDGET_RETENTION).timestamp() * 1000)
        for attempt in (1, 2):
            try:
                await self._settle(
                    keys=[
                        _budget_key(admission.team_id, period.name),
                        _reservations_key(admission.team_id, period.name),
                    ],
                    args=[admission.trace_id, cost, tokens, expire_at_ms],
                )
            except RedisError as exc:
                if attempt == 2:
                    logger.error(
                        "budget_settle_failed",
                        team_id=admission.team_id,
                        cost_micro_inr=cost,
                        tokens=tokens,
                        error=str(exc),
                    )
            else:
                return

    def _admission(
        self,
        result: Sequence[Any],
        team: TeamConfig,
        rpm: int,
        period: BudgetPeriod,
        trace_id: str,
    ) -> Admission:
        status = _text(result[0])
        if status == "revoked":
            raise ApiKeyRevokedError("This API key has been revoked.")
        if status == "rate_limited":
            retry_after_ms, reset_ms = int(result[1]), int(result[2])
            raise RateLimitExceededError.for_key(
                rpm, retry_after_ms, RateLimitStatus(rpm, 0, reset_ms).headers()
            )
        if status == "budget_exceeded":
            raise self._budget_exceeded(team.budget, _text(result[1]), period)
        remaining, reset_ms = int(result[1]), int(result[2])
        return Admission(
            team_id=team.team_id,
            trace_id=trace_id,
            period=period,
            rate_limit=RateLimitStatus(rpm, remaining, reset_ms) if rpm else None,
            reserved_micro_inr=int(result[3]),
            reserved_tokens=int(result[4]),
        )

    def _budget_exceeded(
        self, budget: BudgetPolicy | None, kind: str, period: BudgetPeriod
    ) -> BudgetExceededError:
        budget = budget or BudgetPolicy(limit_micro_inr=0)
        if kind == "tokens":
            limit = f"{budget.limit_tokens or 0:,} tokens"
        else:
            limit = format_inr(budget.limit_micro_inr or 0)
        retry_after_s = math.ceil((period.ends_at - self._clock()).total_seconds())
        return BudgetExceededError(
            f"Monthly budget of {limit} for this team is used up ({period.label}). "
            f"It resets on {period.reset_label}.",
            retry_after_s=max(retry_after_s, 1),
        )


def _limit(value: int | None) -> int:
    return NO_LIMIT if value is None else value


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def _duration(milliseconds: int) -> str:
    """OpenAI's reset format: '21s', '1m0s', '450ms'."""
    if milliseconds < 1000:
        return f"{milliseconds}ms"
    seconds = math.ceil(milliseconds / 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}m{seconds}s" if minutes else f"{seconds}s"


def _load(name: str) -> str:
    return (SCRIPTS_DIR / name).read_text(encoding="utf-8")


def rate_limit_headers(admission: Admission) -> Mapping[str, str]:
    return admission.rate_limit.headers() if admission.rate_limit else {}
