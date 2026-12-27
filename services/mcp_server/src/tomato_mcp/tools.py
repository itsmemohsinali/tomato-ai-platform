"""The read-only questions an AI app can ask."""

import asyncio
import functools
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Annotated, Any

import structlog
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from tomato_mcp.answers import (
    Attempt,
    BudgetStatus,
    DaySpend,
    ProblemRequests,
    ProviderHealth,
    Providers,
    RequestDetails,
    RequestSummary,
    SpendByDay,
    SpendByTeam,
    Team,
    TeamReport,
    Teams,
    TeamSpend,
    Usage,
    percent,
    period_fields,
    request_fields,
    rupees,
    usage_fields,
)
from tomato_mcp.figures import Figures, FiguresUnavailableError, ProblemKind
from tomato_mcp.periods import InvalidPeriodError, Period, PeriodName, resolve_period
from tomato_mcp.platform_api import (
    PlatformApi,
    PlatformUnavailableError,
    UnknownRequestError,
    UnknownTeamError,
)

logger = structlog.get_logger(__name__)

INSTRUCTIONS = """\
Read-only figures of the Tomato AI Platform, the gateway that all product teams send their AI \
requests through. Money is in Indian rupees (INR). Days are Indian days (IST). When an answer \
has a `note`, tell the user what it says. Nothing can be changed through these tools."""
UNKNOWN_TEAM = "(deleted team)"

# Failures the caller can understand; anything else reaches it only as "error executing tool".
_EXPECTED_ERRORS = (
    FiguresUnavailableError,
    InvalidPeriodError,
    PlatformUnavailableError,
    UnknownRequestError,
    UnknownTeamError,
)

StartDay = Annotated[
    date | None, Field(description="First day, YYYY-MM-DD. Replaces `period`; included.")
]
EndDay = Annotated[date | None, Field(description="Last day, YYYY-MM-DD; included.")]
TeamRef = Annotated[str, Field(description="Team name or id.", max_length=200)]
OptionalTeam = Annotated[
    str, Field(description="Team name or id; empty means all teams.", max_length=200)
]


def add_tools(
    server: MCPServer[Any],
    figures: Figures,
    platform: PlatformApi,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    def tool[**P, R](
        title: str,
    ) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
        def register(function: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
            annotations = ToolAnnotations(
                title=title,
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=False,
            )
            return server.tool(title=title, annotations=annotations)(_logged(function))

        return register

    async def empty_note(period: Period, team_id: str = "") -> str:
        last_day = await figures.last_day(team_id)
        if last_day is None:
            return "There are no requests at all yet."
        days = (
            f"on {period.first_day}"
            if period.first_day == period.last_day
            else f"from {period.first_day} to {period.last_day}"
        )
        return f"There are no requests {days}. The last day with requests is {last_day}."

    async def optional_team(team: str) -> tuple[str, str]:
        """The id and name of the team; both say "all teams" when none was given."""
        if not team.strip():
            return "", "all teams"
        found = await platform.team(team)
        return found["id"], found["name"]

    @tool("Spend by team")
    async def spend_by_team(
        period: PeriodName = "yesterday",
        start: StartDay = None,
        end: EndDay = None,
        top: Annotated[int, Field(ge=1, le=20, description="How many teams.")] = 5,
    ) -> SpendByTeam:
        """Which teams spent the most, biggest spender first, and the total of all teams."""
        window = resolve_period(period, start, end, clock())
        total, rows = await asyncio.gather(figures.total(window), figures.by_team(window, top))
        names = await platform.team_names(row["team_id"] for row in rows)
        return SpendByTeam(
            **period_fields(window),
            note="" if rows else await empty_note(window),
            all_teams=Usage(**usage_fields(total)),
            teams=[
                TeamSpend(
                    team=names.get(row["team_id"], UNKNOWN_TEAM),
                    team_id=row["team_id"],
                    **usage_fields(row),
                )
                for row in rows
            ],
        )

    @tool("Spend by day")
    async def spend_by_day(
        period: PeriodName = "last_7_days",
        start: StartDay = None,
        end: EndDay = None,
        team: OptionalTeam = "",
    ) -> SpendByDay:
        """Spend, requests, failures and speed for each day, for one team or all teams."""
        window = resolve_period(period, start, end, clock())
        team_id, name = await optional_team(team)
        rows = await figures.by_day(window, team_id)
        return SpendByDay(
            **period_fields(window),
            note="" if rows else await empty_note(window, team_id),
            team=name,
            days=[DaySpend(day=row["day"], **usage_fields(row)) for row in rows],
        )

    @tool("Team report")
    async def team_report(
        team: TeamRef,
        period: PeriodName = "this_month",
        start: StartDay = None,
        end: EndDay = None,
    ) -> TeamReport:
        """One team's usage in a period, and how much of this month's budget it has used."""
        now = clock()
        window = resolve_period(period, start, end, now)
        found = await platform.team(team)
        usage, month = await asyncio.gather(
            figures.total(window, found["id"]),
            figures.total(resolve_period("this_month", None, None, now), found["id"]),
        )
        return TeamReport(
            **period_fields(window),
            note="" if usage["requests"] else await empty_note(window, found["id"]),
            team=found["name"],
            team_id=found["id"],
            is_active=found["is_active"],
            usage=Usage(**usage_fields(usage)),
            budget_this_month=_budget(found["budget"], month) if found["budget"] else None,
        )

    @tool("Failed or slowest requests")
    async def problem_requests(
        kind: ProblemKind = "failed",
        period: PeriodName = "today",
        start: StartDay = None,
        end: EndDay = None,
        team: OptionalTeam = "",
        limit: Annotated[int, Field(ge=1, le=20)] = 10,
    ) -> ProblemRequests:
        """The latest failed requests, or the slowest ones. Never contains the prompt or answer."""
        window = resolve_period(period, start, end, clock())
        team_id, _ = await optional_team(team)
        rows = await figures.problems(window, team_id, kind, limit)
        note = ""
        if not rows:
            has_requests = (await figures.total(window, team_id))["requests"]
            note = "No request failed." if has_requests else await empty_note(window, team_id)
        names = await platform.team_names(row["team_id"] for row in rows)
        return ProblemRequests(
            **period_fields(window),
            note=note,
            requests=[
                RequestSummary(
                    **request_fields(
                        row,
                        names.get(row["team_id"], UNKNOWN_TEAM),
                        datetime.fromtimestamp(row["ts_ms"] / 1000, UTC),
                    )
                )
                for row in rows
            ],
        )

    @tool("One request, step by step")
    async def request_details(trace_id: uuid.UUID) -> RequestDetails:
        """What happened to one request: each provider that was tried, cost, speed and cache."""
        trace = await platform.request(trace_id)
        return RequestDetails(
            **request_fields(
                trace, trace["team_name"] or UNKNOWN_TEAM, datetime.fromisoformat(trace["ts"])
            ),
            attempts=[
                Attempt(
                    model=attempt["deployment"],
                    provider=attempt["provider"],
                    outcome=attempt["outcome"],
                    status_code=attempt["status_code"],
                    latency_ms=attempt["latency_ms"],
                )
                for attempt in trace["attempts"]
            ],
            requested_model=trace["requested_model"],
            prompt_tokens=trace["prompt_tokens"],
            completion_tokens=trace["completion_tokens"],
            cache=trace["cache"],
            blocked_topic=trace["blocked_topic"],
            personal_data_hidden=trace["pii_counts"],
        )

    @tool("AI provider health")
    async def provider_health() -> Providers:
        """Whether each AI provider is ready, failing, paused, or has no key, and its models."""
        return Providers(
            providers=[
                ProviderHealth(
                    name=provider["name"],
                    status=provider["status"],
                    models=[model["id"] for model in provider["models"] if model["is_enabled"]],
                )
                for provider in await platform.providers()
            ]
        )

    @tool("Find teams")
    async def list_teams(
        search: Annotated[str, Field(max_length=100, description="Part of a name.")] = "",
    ) -> Teams:
        """Up to 50 teams, by name."""
        return Teams(teams=[Team(**team) for team in await platform.search_teams(search, 50)])


def _budget(budget: dict[str, Any], month: dict[str, Any]) -> BudgetStatus:
    limit, used = budget["limit_micro_inr"], month["spend_micro_inr"]
    return BudgetStatus(
        limit_inr=None if limit is None else rupees(limit),
        used_inr=rupees(used),
        remaining_inr=None if limit is None else rupees(max(0, limit - used)),
        used_percent=None if limit is None else percent(used, limit),
        limit_tokens=budget["limit_tokens"],
        used_tokens=month["prompt_tokens"] + month["completion_tokens"],
    )


def _logged[**P, R](function: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Log each call without its arguments, and turn expected failures into a clear message."""

    @functools.wraps(function)
    async def call(*args: P.args, **kwargs: P.kwargs) -> R:
        started = time.perf_counter()
        outcome = "failed"
        try:
            result = await function(*args, **kwargs)
            outcome = "answered"
        except _EXPECTED_ERRORS as exc:
            outcome = "refused"
            raise ToolError(str(exc)) from exc
        finally:
            logger.info(
                "tool_called",
                tool=function.__name__,
                outcome=outcome,
                duration_ms=round(1000 * (time.perf_counter() - started)),
            )
        return result

    return call
