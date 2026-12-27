"""What the tools return. Money is in rupees, exact; days and times are Indian."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from tomato_common.money import MICRO_INR_PER_INR
from tomato_mcp.periods import IST, Period


class Usage(BaseModel):
    requests: int
    spend_inr: Decimal
    # What answers from the cache would have cost.
    saved_by_cache_inr: Decimal
    tokens: int
    failed_requests: int
    failed_percent: float
    cache_hit_percent: float
    typical_latency_ms: int
    # 95 of 100 requests were faster than this.
    p95_latency_ms: int


class TeamSpend(Usage):
    team: str
    team_id: str


class DaySpend(Usage):
    day: date


class Answer(BaseModel):
    first_day: date
    last_day: date
    # Set when the period has no requests: says so, and names the last day that has some.
    note: str = ""


class SpendByTeam(Answer):
    all_teams: Usage
    # Biggest spender first.
    teams: list[TeamSpend]


class SpendByDay(Answer):
    team: str
    # Days without any request are left out.
    days: list[DaySpend]


class BudgetStatus(BaseModel):
    """The team's budget for the current calendar month, whatever period was asked for."""

    limit_inr: Decimal | None
    used_inr: Decimal
    remaining_inr: Decimal | None
    used_percent: float | None
    limit_tokens: int | None
    used_tokens: int


class TeamReport(Answer):
    team: str
    team_id: str
    is_active: bool
    usage: Usage
    # None: the team has no budget.
    budget_this_month: BudgetStatus | None


class RequestSummary(BaseModel):
    trace_id: str
    at: datetime
    team: str
    route: str
    provider: str
    model: str
    status_code: int
    error_code: str
    latency_ms: int
    cost_inr: Decimal
    used_fallback: bool


class ProblemRequests(Answer):
    requests: list[RequestSummary]


class Attempt(BaseModel):
    model: str
    provider: str
    outcome: str
    status_code: int | None
    latency_ms: int | None


class RequestDetails(RequestSummary):
    # In order: every provider call that was made or skipped.
    attempts: list[Attempt]
    requested_model: str
    prompt_tokens: int
    completion_tokens: int
    cache: str
    blocked_topic: str
    # How many values of each kind of personal data were hidden, never the values.
    personal_data_hidden: dict[str, int]


class ProviderHealth(BaseModel):
    name: str
    # One of: ready, no_key, paused (busy), failing, disabled, unknown.
    status: str
    models: list[str]


class Providers(BaseModel):
    providers: list[ProviderHealth]


class Team(BaseModel):
    id: str
    name: str


class Teams(BaseModel):
    teams: list[Team]


def rupees(micro_inr: int) -> Decimal:
    return Decimal(micro_inr) / MICRO_INR_PER_INR


def usage_fields(row: dict[str, Any]) -> dict[str, Any]:
    requests = row["requests"]
    failed = row["client_errors"] + row["server_errors"]
    # With no rows the store returns NaN for the quantiles.
    typical, p95 = row["latency"] if requests else (0, 0)
    return {
        "requests": requests,
        "spend_inr": rupees(row["spend_micro_inr"]),
        "saved_by_cache_inr": rupees(row["saved_micro_inr"]),
        "tokens": row["prompt_tokens"] + row["completion_tokens"],
        "failed_requests": failed,
        "failed_percent": percent(failed, requests),
        "cache_hit_percent": percent(row["cache_hits"], requests),
        "typical_latency_ms": round(typical),
        "p95_latency_ms": round(p95),
    }


def request_fields(row: dict[str, Any], team: str, at: datetime) -> dict[str, Any]:
    return {
        "trace_id": row["trace_id"],
        "at": at.astimezone(IST),
        "team": team,
        "route": row["route"],
        "provider": row["served_provider"],
        "model": row["served_model"],
        "status_code": row["status_code"],
        "error_code": row["error_code"],
        "latency_ms": row["latency_ms"],
        "cost_inr": rupees(row["cost_micro_inr"]),
        "used_fallback": row["fallback_used"],
    }


def period_fields(period: Period) -> dict[str, Any]:
    return {"first_day": period.first_day, "last_day": period.last_day}


def percent(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0
