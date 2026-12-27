"""Read side of the trace store: the dashboard, the trace list and detail, session views and
the shadow traffic report.

Every number is aggregated by ClickHouse; Python only shapes rows. Dashboard figures come from
the per-minute rollup (`traces_minute`), so a 30-day view reads thousands of rows; trace and
session views read `traces FINAL`, which hides redelivered duplicates.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import structlog
from clickhouse_connect.driver.asyncclient import AsyncClient
from clickhouse_connect.driver.exceptions import OperationalError
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.traces import TraceAttempt
from tomato_control.repositories import TeamRepository

logger = structlog.get_logger(__name__)

ClickHouseFactory = Callable[[], Awaitable[AsyncClient]]
TraceStatus = Literal["ok", "client_error", "server_error"]

MAX_SESSION_CALLS = 500
# The dashboard lists the biggest spenders; its totals still cover every team.
MAX_DASHBOARD_TEAMS = 50
SHADOW_SAMPLES_PER_COMPARISON = 5
# Tables holding rows of one team.
TEAM_TABLES = ("traces", "traces_minute", "shadow_results")
# Upper bound of the trace list's time order when no cursor is given (year 2286, inside the
# DateTime64 range).
_NO_CURSOR_MS = 10**13 - 1

# Columns of a trace list row, shared by the list and the session view.
_SUMMARY_COLUMNS = """
    trace_id, toUnixTimestamp64Milli(ts) AS ts_ms, team_id, route, requested_model,
    served_provider, served_model, stream, status_code, error_code, latency_ms, ttft_ms,
    prompt_tokens, completion_tokens, cost_micro_inr, cache, fallback_used, session_id,
    prompt_name, prompt_version"""

_DASHBOARD_TOTALS = """
    sum(requests) AS requests, sum(client_errors) AS client_errors,
    sum(server_errors) AS server_errors, sum(fallbacks) AS fallbacks,
    sum(exact_hits) AS cache_hits, sum(prompt_tokens) AS prompt_tokens,
    sum(completion_tokens) AS completion_tokens, sum(cost_micro_inr) AS spend_micro_inr,
    sum(saved_micro_inr) AS saved_micro_inr, quantilesMerge(0.5, 0.95)(latency_ms) AS latency"""

# The queries below are joined from these constant fragments only; every value a caller gives
# is bound as a typed parameter ({name:Type}), never formatted into the text.
_WINDOW = """
    minute >= toDateTime({since_s:UInt32}, 'UTC')
    AND ({team_id:String} = '' OR team_id = {team_id:String})"""

# GROUPING SETS gives each team's row and the all-teams row (team_id '') in one pass, so the
# overall p50/p95 are merged from the same states rather than averaged across teams.
_DASHBOARD_BY_TEAM = f"""
SELECT team_id, grouping(team_id) = 1 AS is_total, {_DASHBOARD_TOTALS}
FROM traces_minute
WHERE {_WINDOW}
GROUP BY GROUPING SETS ((team_id), ())
ORDER BY is_total DESC, spend_micro_inr DESC, team_id
LIMIT {{rows:UInt32}}"""  # noqa: S608

_DASHBOARD_HOURLY = f"""
SELECT toUnixTimestamp(toStartOfHour(minute)) AS hour_s, {_DASHBOARD_TOTALS}
FROM traces_minute
WHERE {_WINDOW}
GROUP BY hour_s
ORDER BY hour_s"""  # noqa: S608

# The cursor is the (ts, trace_id) of the last row shown: keyset paging, newest first.
_TRACE_LIST = f"""
SELECT {_SUMMARY_COLUMNS}
FROM traces FINAL
WHERE ts >= fromUnixTimestamp64Milli({{since_ms:Int64}}, 'UTC')
    AND (ts, trace_id)
        < (fromUnixTimestamp64Milli({{before_ms:Int64}}, 'UTC'), {{before_id:String}})
    AND ({{team_id:String}} = '' OR team_id = {{team_id:String}})
    AND ({{route:String}} = '' OR route = {{route:String}})
    AND ({{status:String}} = ''
        OR ({{status:String}} = 'ok' AND status_code < 400)
        OR ({{status:String}} = 'client_error' AND status_code >= 400 AND status_code < 500)
        OR ({{status:String}} = 'server_error' AND status_code >= 500))
ORDER BY ts DESC, trace_id DESC
LIMIT {{limit:UInt32}}"""  # noqa: S608

_TRACE_DETAIL = f"""
SELECT {_SUMMARY_COLUMNS}, org_id, key_id, strategy, attempts, cached_tokens,
    cache_write_tokens, usage_estimated, saved_micro_inr, pii_counts, blocked_topic,
    schema_result, prompt_label
FROM traces FINAL
WHERE trace_id = {{trace_id:String}}
LIMIT 1"""  # noqa: S608

# The window functions total the whole conversation in the same read as its calls.
_SESSION = f"""
SELECT {_SUMMARY_COLUMNS}, attempts,
    count() OVER () AS session_calls,
    sum(cost_micro_inr) OVER () AS session_cost_micro_inr,
    sum(prompt_tokens + completion_tokens) OVER () AS session_tokens,
    sum(latency_ms) OVER () AS session_latency_ms
FROM traces FINAL
WHERE session_id = {{session_id:String}}
    AND ({{team_id:String}} = '' OR team_id = {{team_id:String}})
ORDER BY ts, trace_id
LIMIT {{limit:UInt32}}"""  # noqa: S608


# Shadow comparisons per (team, route, candidate). Latency and cost compare the pairs the
# candidate answered, so a failed replay neither flatters nor penalises it.
_SHADOW_WINDOW = """
    ts >= fromUnixTimestamp64Milli({since_ms:Int64}, 'UTC')
    AND ({team_id:String} = '' OR team_id = {team_id:String})
    AND ({route:String} = '' OR route = {route:String})"""

_SHADOW_SUMMARY = f"""
SELECT team_id, route, candidate,
    count() AS pairs,
    countIf(shadow_error = '') AS answered,
    arraySort(groupUniqArray(primary_deployment)) AS primary_deployments,
    quantilesIf(0.5, 0.95)(primary_latency_ms, shadow_error = '') AS primary_latency,
    quantilesIf(0.5, 0.95)(shadow_latency_ms, shadow_error = '') AS shadow_latency,
    sumIf(primary_cost_micro_inr, shadow_error = '') AS primary_cost_micro_inr,
    sumIf(shadow_cost_micro_inr, shadow_error = '') AS shadow_cost_micro_inr,
    avgIf(exact_match, shadow_error = '') AS agreement_rate,
    avgIf(overlap, shadow_error = '') AS mean_overlap
FROM shadow_results FINAL
WHERE {_SHADOW_WINDOW}
GROUP BY team_id, route, candidate
ORDER BY team_id, route, candidate"""  # noqa: S608

_SHADOW_SAMPLES = f"""
SELECT team_id, route, candidate, trace_id, toUnixTimestamp64Milli(ts) AS ts_ms,
    primary_deployment, primary_output, shadow_output, shadow_error, primary_latency_ms,
    shadow_latency_ms, primary_cost_micro_inr, shadow_cost_micro_inr, exact_match, overlap
FROM shadow_results FINAL
WHERE {_SHADOW_WINDOW}
ORDER BY ts DESC, trace_id
LIMIT {{samples:UInt8}} BY team_id, route, candidate"""  # noqa: S608


class AnalyticsUnavailableError(Exception):
    """No trace store is configured, or it cannot be reached."""


class TraceNotFoundError(LookupError):
    pass


class SessionNotFoundError(LookupError):
    pass


class InvalidCursorError(ValueError):
    pass


class Figures(BaseModel):
    requests: int
    client_errors: int
    server_errors: int
    # Share of requests answered 4xx or 5xx.
    error_rate: float
    p50_latency_ms: float
    p95_latency_ms: float
    spend_micro_inr: int
    saved_micro_inr: int
    prompt_tokens: int
    completion_tokens: int
    cache_hit_rate: float
    fallback_rate: float


class TeamFigures(Figures):
    team_id: str
    # Empty for a team id that is not in Postgres (deleted, or written by a test).
    team_name: str


class HourFigures(Figures):
    hour: datetime


class Dashboard(BaseModel):
    since: datetime
    until: datetime
    total: Figures
    teams: list[TeamFigures]
    hourly: list[HourFigures]


class TraceSummary(BaseModel):
    trace_id: str
    ts: datetime
    team_id: str
    team_name: str
    route: str
    requested_model: str
    served_provider: str
    served_model: str
    stream: bool
    status_code: int
    error_code: str
    latency_ms: int
    ttft_ms: int | None
    prompt_tokens: int
    completion_tokens: int
    cost_micro_inr: int
    cache: str
    fallback_used: bool
    session_id: str
    prompt_name: str
    prompt_version: int


class TracePage(BaseModel):
    traces: list[TraceSummary]
    # Pass as `before` for the next, older page; None on the last page.
    next_before: str | None


class SessionCall(TraceSummary):
    attempts: list[TraceAttempt]


class TraceDetail(SessionCall):
    org_id: str
    key_id: str
    strategy: str
    cached_tokens: int
    cache_write_tokens: int
    usage_estimated: bool
    saved_micro_inr: int
    pii_counts: dict[str, int]
    blocked_topic: str
    schema_result: str
    prompt_label: str


class SessionView(BaseModel):
    session_id: str
    calls: int
    cost_micro_inr: int
    tokens: int
    latency_ms: int
    first_at: datetime
    last_at: datetime
    # In time order; at most MAX_SESSION_CALLS of the `calls`.
    steps: list[SessionCall]


class ShadowSample(BaseModel):
    trace_id: str
    ts: datetime
    primary_deployment: str
    primary_output: str
    shadow_output: str
    # Empty when the candidate answered.
    shadow_error: str
    primary_latency_ms: int
    shadow_latency_ms: int
    primary_cost_micro_inr: int
    shadow_cost_micro_inr: int
    exact_match: bool
    overlap: float


class ShadowComparison(BaseModel):
    team_id: str
    team_name: str
    route: str
    candidate: str
    primary_deployments: list[str]
    pairs: int
    # Pairs the candidate answered itself; the figures below cover only these.
    answered: int
    error_rate: float
    primary_p50_latency_ms: float
    primary_p95_latency_ms: float
    shadow_p50_latency_ms: float
    shadow_p95_latency_ms: float
    # Candidate minus production: negative means the candidate is faster or cheaper.
    delta_p50_latency_ms: float
    delta_p95_latency_ms: float
    primary_cost_micro_inr: int
    shadow_cost_micro_inr: int
    delta_cost_micro_inr: int
    # Share of answered pairs with the same words in the same order.
    agreement_rate: float
    # Mean word overlap (Jaccard) of answered pairs, 0 to 1.
    mean_overlap: float
    samples: list[ShadowSample]


class ShadowReport(BaseModel):
    since: datetime
    until: datetime
    comparisons: list[ShadowComparison]


class TraceFilters(BaseModel):
    hours: int
    team_id: uuid.UUID | None = None
    route: str = ""
    status: TraceStatus | None = None
    before: str | None = None
    limit: int


class Analytics:
    def __init__(
        self,
        factory: ClickHouseFactory | None,
        sessions: async_sessionmaker[AsyncSession],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._factory = factory
        self._sessions = sessions
        self._clock = clock
        self._client: AsyncClient | None = None
        self._connecting = asyncio.Lock()

    async def dashboard(self, hours: int, team_id: uuid.UUID | None = None) -> Dashboard:
        until = self._clock()
        # Whole hours, so the first bar of the hourly chart is not a partial one.
        since = (until - timedelta(hours=hours)).replace(minute=0, second=0, microsecond=0)
        parameters = {"since_s": int(since.timestamp()), "team_id": str(team_id or "")}
        # One more row than teams: the all-teams total comes first.
        by_team = await self._rows(
            _DASHBOARD_BY_TEAM, {**parameters, "rows": MAX_DASHBOARD_TEAMS + 1}
        )
        hourly = await self._rows(_DASHBOARD_HOURLY, parameters)
        teams = [row for row in by_team if not row["is_total"]]
        names = await self._team_names(row["team_id"] for row in teams)
        total = next((row for row in by_team if row["is_total"]), None)
        return Dashboard(
            since=since,
            until=until,
            total=_figures(total) if total else _EMPTY_FIGURES,
            teams=[
                TeamFigures(
                    team_id=row["team_id"],
                    team_name=names.get(row["team_id"], ""),
                    **_figures(row).model_dump(),
                )
                for row in teams
            ],
            hourly=[
                HourFigures(hour=_from_seconds(row["hour_s"]), **_figures(row).model_dump())
                for row in hourly
            ],
        )

    async def traces(self, filters: TraceFilters) -> TracePage:
        before_ms, before_id = _parse_cursor(filters.before)
        since = self._clock() - timedelta(hours=filters.hours)
        rows = await self._rows(
            _TRACE_LIST,
            {
                "since_ms": int(since.timestamp() * 1000),
                "before_ms": before_ms,
                "before_id": before_id,
                "team_id": str(filters.team_id or ""),
                "route": filters.route,
                "status": filters.status or "",
                "limit": filters.limit,
            },
        )
        names = await self._team_names(row["team_id"] for row in rows)
        traces = [TraceSummary(**_summary(row, names)) for row in rows]
        last = rows[-1] if len(rows) == filters.limit else None
        return TracePage(
            traces=traces, next_before=f"{last['ts_ms']}_{last['trace_id']}" if last else None
        )

    async def trace(self, trace_id: str) -> TraceDetail:
        rows = await self._rows(_TRACE_DETAIL, {"trace_id": trace_id})
        if not rows:
            raise TraceNotFoundError(f"Trace '{trace_id}' does not exist.")
        row = rows[0]
        names = await self._team_names([row["team_id"]])
        return TraceDetail(**_summary(row, names), **_detail(row))

    async def session(self, session_id: str, team_id: uuid.UUID | None = None) -> SessionView:
        rows = await self._rows(
            _SESSION,
            {"session_id": session_id, "team_id": str(team_id or ""), "limit": MAX_SESSION_CALLS},
        )
        if not rows:
            raise SessionNotFoundError(f"Session '{session_id}' has no calls.")
        names = await self._team_names(row["team_id"] for row in rows)
        first = rows[0]
        return SessionView(
            session_id=session_id,
            calls=first["session_calls"],
            cost_micro_inr=first["session_cost_micro_inr"],
            tokens=first["session_tokens"],
            latency_ms=first["session_latency_ms"],
            first_at=_from_millis(first["ts_ms"]),
            last_at=_from_millis(rows[-1]["ts_ms"]),
            steps=[SessionCall(**_summary(row, names), attempts=row["attempts"]) for row in rows],
        )

    async def shadow(
        self, hours: int, team_id: uuid.UUID | None = None, route: str = ""
    ) -> ShadowReport:
        until = self._clock()
        since = until - timedelta(hours=hours)
        parameters = {
            "since_ms": int(since.timestamp() * 1000),
            "team_id": str(team_id or ""),
            "route": route,
            "samples": SHADOW_SAMPLES_PER_COMPARISON,
        }
        summaries = await self._rows(_SHADOW_SUMMARY, parameters)
        samples: dict[tuple[str, str, str], list[ShadowSample]] = {}
        for row in await self._rows(_SHADOW_SAMPLES, parameters):
            key = (row["team_id"], row["route"], row["candidate"])
            fields = {name: row[name] for name in ShadowSample.model_fields if name in row}
            samples.setdefault(key, []).append(
                ShadowSample(**fields, ts=_from_millis(row["ts_ms"]))
            )
        names = await self._team_names(row["team_id"] for row in summaries)
        return ShadowReport(
            since=since,
            until=until,
            comparisons=[
                _comparison(
                    row,
                    names.get(row["team_id"], ""),
                    samples.get((row["team_id"], row["route"], row["candidate"]), []),
                )
                for row in summaries
            ],
        )

    async def forget_teams(self, team_ids: Collection[uuid.UUID]) -> None:
        """Delete everything the trace store holds about these teams."""
        client = await self._connected()
        parameters = {"team_ids": [str(team_id) for team_id in team_ids]}
        for table in TEAM_TABLES:
            try:
                await client.command(
                    f"DELETE FROM {table} WHERE team_id IN {{team_ids:Array(String)}}",  # noqa: S608
                    parameters=parameters,
                )
            except OperationalError as exc:
                raise AnalyticsUnavailableError("The trace store cannot be reached.") from exc

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    async def _rows(self, query: str, parameters: dict[str, Any]) -> list[dict[str, Any]]:
        client = await self._connected()
        try:
            result = await client.query(query, parameters=parameters)
        except OperationalError as exc:
            logger.warning("trace_store_unreachable", error=str(exc))
            raise AnalyticsUnavailableError("The trace store cannot be reached.") from exc
        return list(result.named_results())

    async def _connected(self) -> AsyncClient:
        """The client, created on first use so the control plane starts without ClickHouse."""
        if self._factory is None:
            raise AnalyticsUnavailableError("No trace store is configured.")
        async with self._connecting:
            if self._client is None:
                try:
                    self._client = await self._factory()
                except OperationalError as exc:
                    logger.warning("trace_store_unreachable", error=str(exc))
                    raise AnalyticsUnavailableError("The trace store cannot be reached.") from exc
            return self._client

    async def _team_names(self, team_ids: Iterable[str]) -> dict[str, str]:
        """Names of the teams in a result, in one Postgres query."""
        ids = {uuid.UUID(team_id) for team_id in team_ids if _is_uuid(team_id)}
        if not ids:
            return {}
        async with self._sessions() as session:
            names = await TeamRepository(session).names(ids)
        return {str(team_id): name for team_id, name in names.items()}


_EMPTY_FIGURES_ROW: dict[str, Any] = {
    "requests": 0,
    "client_errors": 0,
    "server_errors": 0,
    "fallbacks": 0,
    "cache_hits": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "spend_micro_inr": 0,
    "saved_micro_inr": 0,
    "latency": [0.0, 0.0],
}


def _finite(value: float) -> float:
    # A quantile over no rows is NaN, which JSON cannot carry.
    return value if value == value else 0.0


def _figures(row: Mapping[str, Any]) -> Figures:
    requests = row["requests"]

    def share(count: int) -> float:
        return count / requests if requests else 0.0

    p50, p95 = row["latency"] or (0.0, 0.0)
    return Figures(
        requests=requests,
        client_errors=row["client_errors"],
        server_errors=row["server_errors"],
        error_rate=share(row["client_errors"] + row["server_errors"]),
        p50_latency_ms=_finite(p50),
        p95_latency_ms=_finite(p95),
        spend_micro_inr=row["spend_micro_inr"],
        saved_micro_inr=row["saved_micro_inr"],
        prompt_tokens=row["prompt_tokens"],
        completion_tokens=row["completion_tokens"],
        cache_hit_rate=share(row["cache_hits"]),
        fallback_rate=share(row["fallbacks"]),
    )


_EMPTY_FIGURES = _figures(_EMPTY_FIGURES_ROW)


def _summary(row: Mapping[str, Any], names: Mapping[str, str]) -> dict[str, Any]:
    fields = {name: row[name] for name in TraceSummary.model_fields if name in row}
    return {
        **fields,
        "ts": _from_millis(row["ts_ms"]),
        "team_name": names.get(row["team_id"], ""),
    }


def _detail(row: Mapping[str, Any]) -> dict[str, Any]:
    own = set(TraceDetail.model_fields) - set(TraceSummary.model_fields)
    return {name: row[name] for name in own}


def _parse_cursor(cursor: str | None) -> tuple[int, str]:
    if cursor is None:
        return _NO_CURSOR_MS, ""
    millis, separator, trace_id = cursor.partition("_")
    if not separator or not millis.isdigit() or not trace_id or len(trace_id) > 64:
        raise InvalidCursorError("`before` must be a cursor from a previous page.")
    return int(millis), trace_id


def _comparison(
    row: Mapping[str, Any], team_name: str, samples: list[ShadowSample]
) -> ShadowComparison:
    primary_p50, primary_p95 = (_finite(value) for value in row["primary_latency"])
    shadow_p50, shadow_p95 = (_finite(value) for value in row["shadow_latency"])
    pairs, answered = row["pairs"], row["answered"]
    return ShadowComparison(
        team_id=row["team_id"],
        team_name=team_name,
        route=row["route"],
        candidate=row["candidate"],
        primary_deployments=row["primary_deployments"],
        pairs=pairs,
        answered=answered,
        error_rate=(pairs - answered) / pairs if pairs else 0.0,
        primary_p50_latency_ms=primary_p50,
        primary_p95_latency_ms=primary_p95,
        shadow_p50_latency_ms=shadow_p50,
        shadow_p95_latency_ms=shadow_p95,
        delta_p50_latency_ms=shadow_p50 - primary_p50,
        delta_p95_latency_ms=shadow_p95 - primary_p95,
        primary_cost_micro_inr=row["primary_cost_micro_inr"],
        shadow_cost_micro_inr=row["shadow_cost_micro_inr"],
        delta_cost_micro_inr=row["shadow_cost_micro_inr"] - row["primary_cost_micro_inr"],
        agreement_rate=_finite(row["agreement_rate"]),
        mean_overlap=_finite(row["mean_overlap"]),
        samples=samples,
    )


def _from_millis(millis: int) -> datetime:
    return datetime.fromtimestamp(millis / 1000, UTC)


def _from_seconds(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True
