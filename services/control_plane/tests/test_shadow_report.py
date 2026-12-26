"""The shadow traffic report, read from ClickHouse; every expected number is worked out by
hand from the rows inserted here."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from clickhouse_connect.driver.asyncclient import AsyncClient
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_control.main import create_app
from tomato_control.settings import ControlPlaneSettings
from tomato_workers.shadow import SHADOW_COLUMNS, SHADOW_TABLE

pytestmark = pytest.mark.integration

ADMIN_TOKEN = "shadow-report-admin-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
NOW = datetime.now(UTC).replace(microsecond=0)
TEAM_A, TEAM_B = str(uuid.uuid4()), str(uuid.uuid4())
CANDIDATE = "anthropic/claude-haiku-5-5"


def _row(message_id: str, minutes_ago: float, **fields: Any) -> list[Any]:
    values: dict[str, Any] = {
        "message_id": message_id,
        "trace_id": f"trace-{message_id}",
        "ts": NOW - timedelta(minutes=minutes_ago),
        "org_id": "org-1",
        "team_id": TEAM_A,
        "route": "default",
        "candidate": CANDIDATE,
        "primary_deployment": "openai/gpt-4.1-mini",
        "primary_output": f"primary {message_id}",
        "primary_latency_ms": 100,
        "primary_cost_micro_inr": 10,
        "primary_completion_tokens": 5,
        "shadow_trace_id": f"shadow-{message_id}",
        "shadow_status": 200,
        "shadow_error": "",
        "shadow_output": f"shadow {message_id}",
        "shadow_latency_ms": 50,
        "shadow_cost_micro_inr": 4,
        "shadow_completion_tokens": 5,
        "exact_match": False,
        "overlap": 0.0,
    }
    values.update(fields)
    return [values[column] for column in SHADOW_COLUMNS]


ROWS = [
    _row("1-0", 50, exact_match=True, overlap=1.0),
    _row(
        "2-0",
        40,
        primary_latency_ms=200,
        shadow_latency_ms=150,
        primary_cost_micro_inr=20,
        shadow_cost_micro_inr=8,
        overlap=0.5,
    ),
    _row(
        "3-0",
        30,
        primary_latency_ms=300,
        shadow_latency_ms=250,
        primary_cost_micro_inr=30,
        shadow_cost_micro_inr=12,
        overlap=0.25,
    ),
    _row(
        "4-0",
        20,
        primary_latency_ms=400,
        shadow_latency_ms=900,
        primary_cost_micro_inr=40,
        shadow_cost_micro_inr=16,
        exact_match=True,
        overlap=1.0,
    ),
    # The candidate timed out: counted as a pair and an error, left out of every comparison.
    _row(
        "5-0",
        10,
        primary_latency_ms=5_000,
        primary_cost_micro_inr=1_000,
        shadow_status=0,
        shadow_error="timeout",
        shadow_output="",
        shadow_latency_ms=120_000,
        shadow_cost_micro_inr=0,
    ),
    # Older than the 24-hour window.
    _row("6-0", 30 * 60, primary_latency_ms=9_999),
    _row(
        "7-0",
        5,
        team_id=TEAM_B,
        route="chat",
        candidate="openai/gpt-4.1-mini",
        primary_deployment=CANDIDATE,
    ),
]


@pytest.fixture
async def admin(
    settings: ControlPlaneSettings, engine: AsyncEngine, redis: Redis, clickhouse: AsyncClient
) -> AsyncIterator[httpx.AsyncClient]:
    async def connect() -> AsyncClient:
        return clickhouse

    settings = settings.model_copy(update={"admin_token": SecretStr(ADMIN_TOKEN)})
    app = create_app(settings, clickhouse=connect)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://control") as http:
            yield http


async def _report(admin: httpx.AsyncClient, **params: str) -> list[dict[str, Any]]:
    response = await admin.get("/api/v1/shadow", params=params, headers=AUTH)
    assert response.status_code == 200, response.text
    comparisons: list[dict[str, Any]] = response.json()["comparisons"]
    return comparisons


async def test_report_compares_each_candidate_on_the_pairs_it_answered(
    admin: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    await clickhouse.insert(SHADOW_TABLE, ROWS, column_names=SHADOW_COLUMNS)
    # A redelivered message stored twice still counts once.
    await clickhouse.insert(SHADOW_TABLE, ROWS[1:2], column_names=SHADOW_COLUMNS)

    comparisons = await _report(admin, team_id=TEAM_A)

    [report] = comparisons
    assert (report["team_id"], report["route"], report["candidate"]) == (
        TEAM_A,
        "default",
        CANDIDATE,
    )
    assert report["primary_deployments"] == ["openai/gpt-4.1-mini"]
    assert (report["pairs"], report["answered"], report["error_rate"]) == (5, 4, 0.2)
    # Linear interpolation over the 4 answered pairs: p50 sits half-way between the 2nd and
    # 3rd values, p95 at 85% of the way from the 3rd to the 4th.
    assert report["primary_p50_latency_ms"] == pytest.approx(250)
    assert report["shadow_p50_latency_ms"] == pytest.approx(200)
    assert report["delta_p50_latency_ms"] == pytest.approx(-50)
    assert report["primary_p95_latency_ms"] == pytest.approx(385)
    assert report["shadow_p95_latency_ms"] == pytest.approx(802.5)
    assert report["delta_p95_latency_ms"] == pytest.approx(417.5)
    assert (report["primary_cost_micro_inr"], report["shadow_cost_micro_inr"]) == (100, 40)
    assert report["delta_cost_micro_inr"] == -60
    assert report["agreement_rate"] == pytest.approx(0.5)
    assert report["mean_overlap"] == pytest.approx((1 + 0.5 + 0.25 + 1) / 4)
    samples = report["samples"]
    assert [sample["trace_id"] for sample in samples] == [
        "trace-5-0",
        "trace-4-0",
        "trace-3-0",
        "trace-2-0",
        "trace-1-0",
    ]
    assert samples[0]["shadow_error"] == "timeout"
    assert (samples[1]["primary_output"], samples[1]["shadow_output"]) == (
        "primary 4-0",
        "shadow 4-0",
    )


async def test_report_filters_by_team_and_route_and_window(
    admin: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    await clickhouse.insert(SHADOW_TABLE, ROWS, column_names=SHADOW_COLUMNS)

    everything = await _report(admin)
    assert [(c["team_id"], c["route"]) for c in everything] == sorted(
        [(TEAM_A, "default"), (TEAM_B, "chat")]
    )
    assert [c["route"] for c in await _report(admin, route="chat")] == ["chat"]
    # The 30-hour-old row joins only in a window that reaches it.
    [wide] = await _report(admin, team_id=TEAM_A, hours="48")
    assert wide["pairs"] == 6
    assert await _report(admin, team_id=str(uuid.uuid4())) == []


async def test_a_candidate_that_never_answered_reports_zeros_not_errors(
    admin: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    await clickhouse.insert(SHADOW_TABLE, [ROWS[4]], column_names=SHADOW_COLUMNS)

    [report] = await _report(admin)

    assert (report["pairs"], report["answered"], report["error_rate"]) == (1, 0, 1.0)
    assert report["shadow_p50_latency_ms"] == 0.0
    assert (report["agreement_rate"], report["mean_overlap"]) == (0.0, 0.0)


async def test_report_needs_the_admin_token_and_valid_parameters(
    admin: httpx.AsyncClient,
) -> None:
    assert (await admin.get("/api/v1/shadow")).status_code == 401
    too_wide = await admin.get("/api/v1/shadow", params={"hours": "10000"}, headers=AUTH)
    assert too_wide.status_code == 422
