"""Observability endpoints of the admin API: the dashboard, traces, session views and the
shadow traffic report."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Path, Query

from tomato_common.traces import SESSION_ID_PATTERN
from tomato_control.analytics import (
    Dashboard,
    SessionView,
    ShadowReport,
    TraceDetail,
    TraceFilters,
    TracePage,
    TraceStatus,
)
from tomato_control.api import ControlPlaneDep

# The rollup and the trace table keep 400 days; dashboard and list windows stop at 30.
MAX_WINDOW_HOURS = 720
MAX_TRACES_PAGE = 200


def add_observability_routes(router: APIRouter) -> None:
    @router.get("/dashboard")
    async def dashboard(
        control_plane: ControlPlaneDep,
        hours: Annotated[int, Query(ge=1, le=MAX_WINDOW_HOURS)] = 24,
        team_id: uuid.UUID | None = None,
    ) -> Dashboard:
        """Latency, errors, spend, tokens, cache and fallback figures, by team and by hour."""
        return await control_plane.analytics.dashboard(hours, team_id)

    @router.get("/traces")
    async def traces(
        control_plane: ControlPlaneDep,
        hours: Annotated[int, Query(ge=1, le=MAX_WINDOW_HOURS)] = 24,
        team_id: uuid.UUID | None = None,
        route: Annotated[str, Query(max_length=64)] = "",
        status: TraceStatus | None = None,
        before: Annotated[str | None, Query(max_length=100)] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_TRACES_PAGE)] = 50,
    ) -> TracePage:
        """Newest first; `before` is the previous page's `next_before`."""
        filters = TraceFilters(
            hours=hours, team_id=team_id, route=route, status=status, before=before, limit=limit
        )
        return await control_plane.analytics.traces(filters)

    @router.get("/traces/{trace_id}")
    async def trace(
        control_plane: ControlPlaneDep,
        trace_id: Annotated[str, Path(min_length=1, max_length=64)],
    ) -> TraceDetail:
        return await control_plane.analytics.trace(trace_id)

    @router.get("/sessions/{session_id}")
    async def session(
        control_plane: ControlPlaneDep,
        session_id: Annotated[str, Path(pattern=f"^{SESSION_ID_PATTERN}$")],
        team_id: uuid.UUID | None = None,
    ) -> SessionView:
        """Every call of one conversation or eval run, in time order, with its totals."""
        return await control_plane.analytics.session(session_id, team_id)

    @router.get("/shadow")
    async def shadow(
        control_plane: ControlPlaneDep,
        # Shadow results are kept 30 days.
        hours: Annotated[int, Query(ge=1, le=MAX_WINDOW_HOURS)] = 24,
        team_id: uuid.UUID | None = None,
        route: Annotated[str, Query(max_length=64)] = "",
    ) -> ShadowReport:
        """Each shadow candidate against production per route: latency, cost, agreement,
        error rate and the latest sample pairs."""
        return await control_plane.analytics.shadow(hours, team_id, route)
