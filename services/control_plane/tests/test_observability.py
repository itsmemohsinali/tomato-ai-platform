"""Dashboard, trace list, trace detail and session views, read from ClickHouse.

Events go through the real pipeline (Redis stream -> trace worker -> ClickHouse), then the
API's numbers are checked against the same aggregates computed straight from `traces FINAL`.
"""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from clickhouse_connect.driver.asyncclient import AsyncClient
from clickhouse_connect.driver.exceptions import OperationalError
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.api_keys import ApiKeyVerifier
from tomato_common.streams import ConsumerOptions
from tomato_common.traces import (
    TRACE_FIELD,
    TRACE_STREAM,
    CacheStatus,
    TraceAttempt,
    TraceEvent,
)
from tomato_control.analytics import ClickHouseFactory
from tomato_control.main import create_app
from tomato_control.settings import ControlPlaneSettings
from tomato_workers.traces import TraceWriter

pytestmark = pytest.mark.integration

ADMIN_TOKEN = "observability-admin-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
# Whole milliseconds: ClickHouse stores `ts` as DateTime64(3).
NOW = datetime.now(UTC).replace(microsecond=0)
SERVED = TraceAttempt(
    deployment="openai/gpt-4.1-mini", provider="openai", outcome="succeeded", latency_ms=80
)
FAILED_OVER = (
    TraceAttempt(
        deployment="anthropic/claude-haiku-5-5",
        provider="anthropic",
        outcome="failed",
        error_class="retryable",
        status_code=503,
        latency_ms=5,
    ),
    SERVED,
)


def _event(team: uuid.UUID, minutes_ago: float, **fields: Any) -> TraceEvent:
    values: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "ts": NOW - timedelta(minutes=minutes_ago),
        "org_id": "org-1",
        "team_id": str(team),
        "key_id": "key-1",
        "route": "default",
        "requested_model": "auto",
        "strategy": "cheapest",
        "served_provider": "openai",
        "served_model": "gpt-4.1-mini",
        "attempts": (SERVED,),
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cost_micro_inr": 10_000,
        "latency_ms": 100,
        "status_code": 200,
    }
    return TraceEvent.model_validate(values | fields)


@pytest.fixture
def settings_with_admin(settings: ControlPlaneSettings) -> ControlPlaneSettings:
    return settings.model_copy(update={"admin_token": SecretStr(ADMIN_TOKEN)})


async def _admin_client(
    settings: ControlPlaneSettings, factory: ClickHouseFactory | None
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, clickhouse=factory)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://control") as http:
            yield http


@pytest.fixture
async def admin(
    settings_with_admin: ControlPlaneSettings,
    engine: AsyncEngine,
    redis: Redis,
    clickhouse: AsyncClient,
) -> AsyncIterator[httpx.AsyncClient]:
    async def connect() -> AsyncClient:
        return clickhouse

    async for http in _admin_client(settings_with_admin, connect):
        yield http


@pytest.fixture
def new_team(
    admin: httpx.AsyncClient, signing_keys: tuple[str, str]
) -> Callable[[], Awaitable[uuid.UUID]]:
    verifier = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane")

    async def create() -> uuid.UUID:
        key = (await admin.post("/api/eval/team", json={})).json()["api_key"]
        return uuid.UUID(verifier.verify(key).team_id)

    return create


@pytest.fixture
def store(redis: Redis, clickhouse: AsyncClient) -> Callable[..., Awaitable[None]]:
    """Sends events the way the gateway does and lets the trace worker store them."""

    async def send(*events: TraceEvent) -> None:
        for event in events:
            await redis.xadd(TRACE_STREAM, {TRACE_FIELD: event.encode()})
        writer = TraceWriter(
            redis, clickhouse, consumer="writer-1", options=ConsumerOptions(block_ms=10)
        )
        await writer.create_group()
        await writer.process_next_batch()

    return send


@pytest.fixture
async def teams(
    new_team: Callable[[], Awaitable[uuid.UUID]], store: Callable[..., Awaitable[None]]
) -> dict[str, uuid.UUID]:
    """Three teams with known traffic, plus one event outside a 24-hour window."""
    a, b, c = await new_team(), await new_team(), await new_team()
    await store(
        _event(a, 10, latency_ms=100),
        _event(a, 20, latency_ms=200, attempts=FAILED_OVER, fallback_used=True),
        _event(a, 30, latency_ms=300, cache=CacheStatus.EXACT, cost_micro_inr=0,
               saved_micro_inr=10_000),
        _event(a, 40, latency_ms=400),
        _event(a, 50, latency_ms=50, status_code=502, error_code="all_providers_failed",
               served_provider="", served_model="", cost_micro_inr=0),
        _event(b, 70, latency_ms=1_000, cost_micro_inr=100_000),
        _event(b, 75, latency_ms=1_000, cost_micro_inr=100_000),
        _event(b, 80, latency_ms=2, status_code=429, error_code="budget_exceeded",
               served_provider="", served_model="", cost_micro_inr=0),
        _event(c, 90, latency_ms=70, cost_micro_inr=5_000),
        _event(c, 95, latency_ms=12, cache=CacheStatus.SEMANTIC, cache_similarity=0.97,
               cost_micro_inr=0, saved_micro_inr=5_000),
        _event(c, 30 * 60, latency_ms=9_000, cost_micro_inr=999_000),
    )  # fmt: skip
    return {"a": a, "b": b, "c": c}


async def _raw(clickhouse: AsyncClient, since: datetime, group: str) -> list[tuple[Any, ...]]:
    """The dashboard's figures computed straight from the deduplicated raw rows."""
    result = await clickhouse.query(
        f"SELECT {group} AS key, count(), countIf(status_code >= 400 AND status_code < 500),"  # noqa: S608
        " countIf(status_code >= 500), sum(cost_micro_inr), sum(saved_micro_inr),"
        " sum(prompt_tokens), sum(completion_tokens), countIf(cache IN ('exact', 'semantic')),"
        " countIf(fallback_used), quantiles(0.5, 0.95)(latency_ms)"
        " FROM traces FINAL WHERE ts >= fromUnixTimestamp64Milli({since:Int64}, 'UTC')"
        " GROUP BY key ORDER BY key",
        parameters={"since": int(since.timestamp() * 1000)},
    )
    return result.result_rows


def _as_raw(key: Any, figures: dict[str, Any]) -> tuple[Any, ...]:
    requests = figures["requests"]
    return (
        key,
        requests,
        figures["client_errors"],
        figures["server_errors"],
        figures["spend_micro_inr"],
        figures["saved_micro_inr"],
        figures["prompt_tokens"],
        figures["completion_tokens"],
        round(figures["cache_hit_rate"] * requests),
        round(figures["fallback_rate"] * requests),
        [figures["p50_latency_ms"], figures["p95_latency_ms"]],
    )


async def test_dashboard_by_team_matches_the_raw_traces(
    admin: httpx.AsyncClient, teams: dict[str, uuid.UUID], clickhouse: AsyncClient
) -> None:
    response = await admin.get("/api/v1/dashboard?hours=24", headers=AUTH)

    assert response.status_code == 200, response.text
    body = response.json()
    since = datetime.fromisoformat(body["since"])
    raw = await _raw(clickhouse, since, "team_id")
    assert sorted(_as_raw(t["team_id"], t) for t in body["teams"]) == raw
    assert [_as_raw("", body["total"])] == await _raw(clickhouse, since, "''")
    # The same numbers by hand, so the check above cannot pass on two equal mistakes.
    team_a = next(t for t in body["teams"] if t["team_id"] == str(teams["a"]))
    assert (team_a["requests"], team_a["server_errors"], team_a["spend_micro_inr"]) == (
        5,
        1,
        30_000,
    )
    assert (team_a["error_rate"], team_a["cache_hit_rate"], team_a["fallback_rate"]) == (
        0.2,
        0.2,
        0.2,
    )
    assert team_a["team_name"].startswith("Eval team ")
    team_c = next(t for t in body["teams"] if t["team_id"] == str(teams["c"]))
    assert team_c["spend_micro_inr"] == 5_000  # the 30-hour-old event is outside the window
    assert team_c["cache_hit_rate"] == 0.5
    assert body["total"]["requests"] == 10
    assert body["teams"][0]["team_id"] == str(teams["b"])  # biggest spender first


async def test_dashboard_hourly_series_matches_the_raw_traces(
    admin: httpx.AsyncClient, teams: dict[str, uuid.UUID], clickhouse: AsyncClient
) -> None:
    body = (await admin.get("/api/v1/dashboard?hours=48", headers=AUTH)).json()

    since = datetime.fromisoformat(body["since"])
    raw = await _raw(clickhouse, since, "toUnixTimestamp(toStartOfHour(ts))")
    series = [
        _as_raw(int(datetime.fromisoformat(h["hour"]).timestamp()), h) for h in body["hourly"]
    ]
    assert series == raw
    assert body["total"]["spend_micro_inr"] == 1_234_000


async def test_dashboard_for_one_team_shows_only_that_team(
    admin: httpx.AsyncClient, teams: dict[str, uuid.UUID]
) -> None:
    body = (await admin.get(f"/api/v1/dashboard?team_id={teams['b']}", headers=AUTH)).json()

    assert [t["team_id"] for t in body["teams"]] == [str(teams["b"])]
    assert body["total"]["requests"] == 3
    assert body["total"]["client_errors"] == 1
    # Latencies 2, 1000 and 1000 ms.
    assert (body["total"]["p50_latency_ms"], body["total"]["p95_latency_ms"]) == (1000, 1000)


async def test_dashboard_without_traffic_is_all_zeros(
    admin: httpx.AsyncClient, clickhouse: AsyncClient
) -> None:
    body = (await admin.get("/api/v1/dashboard", headers=AUTH)).json()

    assert body["teams"] == []
    assert body["hourly"] == []
    assert body["total"]["requests"] == 0
    assert body["total"]["p95_latency_ms"] == 0


async def test_trace_list_is_newest_first_and_pages_without_gaps(
    admin: httpx.AsyncClient, teams: dict[str, uuid.UUID]
) -> None:
    seen: list[dict[str, Any]] = []
    for number in (1, 2, 3):
        page = (await admin.get(f"/api/v1/traces?limit=4&page={number}", headers=AUTH)).json()
        assert page["total"] == 10
        seen += page["traces"]

    assert len(seen) == 10
    assert len({t["trace_id"] for t in seen}) == 10
    times = [t["ts"] for t in seen]
    assert times == sorted(times, reverse=True)
    assert all(t["team_name"].startswith("Eval team ") for t in seen)


@pytest.mark.parametrize(
    ("query", "count"),
    [
        ("status=ok", 8),
        ("status=client_error", 1),
        ("status=server_error", 1),
        ("route=default", 10),
        ("route=other", 0),
        ("hours=48", 11),
    ],
)
async def test_trace_list_filters(
    admin: httpx.AsyncClient, teams: dict[str, uuid.UUID], query: str, count: int
) -> None:
    page = (await admin.get(f"/api/v1/traces?{query}&team_id={teams['a']}", headers=AUTH)).json()
    everyone = (await admin.get(f"/api/v1/traces?{query}", headers=AUTH)).json()

    assert len(everyone["traces"]) == everyone["total"] == count
    assert all(t["team_id"] == str(teams["a"]) for t in page["traces"])


async def test_trace_detail_has_every_attempt(
    admin: httpx.AsyncClient, teams: dict[str, uuid.UUID], store: Callable[..., Awaitable[None]]
) -> None:
    event = _event(
        teams["a"],
        1,
        attempts=FAILED_OVER,
        fallback_used=True,
        pii_counts={"phone": 2},
        prompt_name="refund-agent",
        prompt_version=3,
        prompt_label="production",
        session_id="chat-9",
        cache=CacheStatus.SEMANTIC,
        # Exact in a 32-bit float, the column's type.
        cache_similarity=0.96875,
    )
    await store(event)

    detail = (await admin.get(f"/api/v1/traces/{event.trace_id}", headers=AUTH)).json()

    assert [a["provider"] for a in detail["attempts"]] == ["anthropic", "openai"]
    assert detail["attempts"][0]["status_code"] == 503
    assert detail["pii_counts"] == {"phone": 2}
    assert (detail["prompt_name"], detail["prompt_version"], detail["prompt_label"]) == (
        "refund-agent",
        3,
        "production",
    )
    assert datetime.fromisoformat(detail["ts"]) == event.ts
    assert detail["schema_result"] == ""
    assert (detail["cache"], detail["cache_similarity"]) == ("semantic", 0.96875)


async def test_unknown_trace_is_404(admin: httpx.AsyncClient, clickhouse: AsyncClient) -> None:
    response = await admin.get(f"/api/v1/traces/{uuid.uuid4()}", headers=AUTH)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "trace_not_found"


async def test_session_view_lists_calls_in_order_with_totals(
    admin: httpx.AsyncClient, teams: dict[str, uuid.UUID], store: Callable[..., Awaitable[None]]
) -> None:
    turn = [
        _event(teams["a"], 3, session_id="chat-1", latency_ms=300, cost_micro_inr=1_000),
        _event(teams["a"], 2, session_id="chat-1", attempts=FAILED_OVER, fallback_used=True),
        _event(teams["a"], 1, session_id="chat-1", latency_ms=50, cost_micro_inr=500),
    ]
    other_team = _event(teams["b"], 2, session_id="chat-1")
    await store(turn[2], other_team, turn[0], turn[1])

    view = (await admin.get(f"/api/v1/sessions/chat-1?team_id={teams['a']}", headers=AUTH)).json()
    both = (await admin.get("/api/v1/sessions/chat-1", headers=AUTH)).json()

    assert [s["trace_id"] for s in view["steps"]] == [e.trace_id for e in turn]
    assert view["steps"][1]["fallback_used"] is True
    assert [a["outcome"] for a in view["steps"][1]["attempts"]] == ["failed", "succeeded"]
    assert (view["calls"], view["cost_micro_inr"], view["tokens"], view["latency_ms"]) == (
        3,
        11_500,
        45,
        450,
    )
    assert both["calls"] == 4


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("/api/v1/sessions/no-such-chat", 404, "session_not_found"),
        ("/api/v1/sessions/bad%20id", 422, "invalid_request"),
    ],
)
async def test_session_lookup_errors(
    admin: httpx.AsyncClient, clickhouse: AsyncClient, path: str, status: int, code: str
) -> None:
    response = await admin.get(path, headers=AUTH)

    assert response.status_code == status
    assert response.json()["error"]["code"] == code


ENDPOINTS = ("/api/v1/dashboard", "/api/v1/traces", f"/api/v1/traces/{uuid.uuid4()}",
             "/api/v1/sessions/chat-1")  # fmt: skip


async def test_without_a_trace_store_the_views_answer_503(
    settings_with_admin: ControlPlaneSettings, engine: AsyncEngine, redis: Redis
) -> None:
    async for admin in _admin_client(settings_with_admin, None):
        responses = [await admin.get(path, headers=AUTH) for path in ENDPOINTS]
        whoami = await admin.get("/api/v1/whoami", headers=AUTH)

    assert [r.status_code for r in responses] == [503] * 4
    assert {r.json()["error"]["code"] for r in responses} == {"analytics_unavailable"}
    assert whoami.status_code == 200


async def test_an_unreachable_trace_store_gives_503_then_recovers(
    settings_with_admin: ControlPlaneSettings,
    engine: AsyncEngine,
    redis: Redis,
    clickhouse: AsyncClient,
) -> None:
    attempts = 0

    async def connect() -> AsyncClient:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError("Network Error: connection refused")
        return clickhouse

    async for admin in _admin_client(settings_with_admin, connect):
        down = await admin.get("/api/v1/dashboard", headers=AUTH)
        back = await admin.get("/api/v1/dashboard", headers=AUTH)

    assert down.status_code == 503
    assert back.status_code == 200


async def test_views_need_the_admin_token(admin: httpx.AsyncClient) -> None:
    responses = [await admin.get(path) for path in ENDPOINTS]

    assert {r.status_code for r in responses} == {401}
