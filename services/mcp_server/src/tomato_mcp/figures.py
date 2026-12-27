"""Figures from the trace store. Totals come from the per-minute rollup the dashboard uses;
single requests come from `traces FINAL`, which hides redelivered duplicates."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any, Literal

import structlog
from clickhouse_connect.driver.asyncclient import AsyncClient
from clickhouse_connect.driver.exceptions import ClickHouseError

from tomato_mcp.periods import IST, Period

logger = structlog.get_logger(__name__)

ClickHouseFactory = Callable[[], Awaitable[AsyncClient]]
ProblemKind = Literal["failed", "slowest"]

# `readonly = 2`: reads only, and a query cannot lift that. Two threads leave the CPU to the
# services that answer customers.
_SETTINGS = {"readonly": 2, "max_execution_time": 10, "max_threads": 2}

_TOTALS = """
    sum(requests) AS requests, sum(client_errors) AS client_errors,
    sum(server_errors) AS server_errors, sum(exact_hits + semantic_hits) AS cache_hits,
    sum(prompt_tokens) AS prompt_tokens, sum(completion_tokens) AS completion_tokens,
    sum(cost_micro_inr) AS spend_micro_inr, sum(saved_micro_inr) AS saved_micro_inr,
    quantilesMerge(0.5, 0.95)(latency_ms) AS latency"""

# The queries are joined from these constant fragments only; every value a caller gives is bound
# as a typed parameter ({name:Type}), never formatted into the text.
_WINDOW = """
    minute >= toDateTime({since_s:UInt32}, 'UTC') AND minute < toDateTime({until_s:UInt32}, 'UTC')
    AND ({team_id:String} = '' OR team_id = {team_id:String})"""

_BY_TEAM = f"""
SELECT team_id, {_TOTALS}
FROM traces_minute
WHERE {_WINDOW}
GROUP BY team_id
ORDER BY spend_micro_inr DESC, team_id
LIMIT {{top:UInt32}}"""  # noqa: S608

_BY_DAY = f"""
SELECT toString(toDate(minute, 'Asia/Kolkata')) AS day, {_TOTALS}
FROM traces_minute
WHERE {_WINDOW}
GROUP BY day
ORDER BY day"""  # noqa: S608

_TOTAL = f"SELECT {_TOTALS} FROM traces_minute WHERE {_WINDOW}"  # noqa: S608

_LAST_MINUTE = """
SELECT count() AS row_count, toUnixTimestamp(max(minute)) AS last_s
FROM traces_minute
WHERE {team_id:String} = '' OR team_id = {team_id:String}"""

_PROBLEMS = """
SELECT trace_id, toUnixTimestamp64Milli(ts) AS ts_ms, team_id, route, served_provider,
    served_model, status_code, error_code, latency_ms, cost_micro_inr, fallback_used
FROM traces FINAL
WHERE ts >= toDateTime({since_s:UInt32}, 'UTC') AND ts < toDateTime({until_s:UInt32}, 'UTC')
    AND ({team_id:String} = '' OR team_id = {team_id:String})
    AND ({kind:String} = 'slowest' OR status_code >= 400)
ORDER BY if({kind:String} = 'slowest', latency_ms, 0) DESC, ts DESC, trace_id
LIMIT {limit:UInt32}"""


class FiguresUnavailableError(Exception):
    """The trace store cannot be reached, or the query took too long."""


class Figures:
    def __init__(self, factory: ClickHouseFactory, max_parallel_queries: int) -> None:
        self._factory = factory
        self._client: AsyncClient | None = None
        self._connecting = asyncio.Lock()
        self._slots = asyncio.Semaphore(max_parallel_queries)

    async def by_team(self, period: Period, top: int) -> list[dict[str, Any]]:
        return await self._rows(_BY_TEAM, {**_window(period, ""), "top": top})

    async def by_day(self, period: Period, team_id: str = "") -> list[dict[str, Any]]:
        return await self._rows(_BY_DAY, _window(period, team_id))

    async def total(self, period: Period, team_id: str = "") -> dict[str, Any]:
        return (await self._rows(_TOTAL, _window(period, team_id)))[0]

    async def problems(
        self, period: Period, team_id: str, kind: ProblemKind, limit: int
    ) -> list[dict[str, Any]]:
        parameters = {**_window(period, team_id), "kind": kind, "limit": limit}
        return await self._rows(_PROBLEMS, parameters)

    async def last_day(self, team_id: str = "") -> date | None:
        """The latest Indian day with any request."""
        row = (await self._rows(_LAST_MINUTE, {"team_id": team_id}))[0]
        if not row["row_count"]:
            return None
        return datetime.fromtimestamp(row["last_s"], UTC).astimezone(IST).date()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    async def _rows(self, query: str, parameters: dict[str, Any]) -> list[dict[str, Any]]:
        async with self._slots:
            try:
                client = await self._connected()
                result = await client.query(query, parameters=parameters, settings=_SETTINGS)
            except ClickHouseError as exc:
                logger.warning("trace_store_failed", error=str(exc))
                raise FiguresUnavailableError("The trace store did not answer.") from exc
        return list(result.named_results())

    async def _connected(self) -> AsyncClient:
        """The client, created on first use so the service starts without ClickHouse."""
        async with self._connecting:
            if self._client is None:
                self._client = await self._factory()
            return self._client


def _window(period: Period, team_id: str) -> dict[str, Any]:
    return {
        "since_s": int(period.starts_at.timestamp()),
        "until_s": int(period.ends_at.timestamp()),
        "team_id": team_id,
    }
