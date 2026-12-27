"""The MCP server as an AI app sees it: a real MCP client, a real ClickHouse, and a control
plane stand-in that answers with the control plane's own response models."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import httpx
import httpx2
import pytest
import structlog
from clickhouse_connect.driver.asyncclient import AsyncClient
from clickhouse_connect.driver.exceptions import OperationalError
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr, ValidationError

from tomato_common.projection import BudgetPolicy
from tomato_common.traces import TraceAttempt, TraceEvent
from tomato_control.analytics import Analytics, TraceDetail
from tomato_control.provider_api import ModelView, ProviderList, ProviderView
from tomato_control.team_api import TeamName, TeamNames, TeamView
from tomato_mcp import figures as figures_module
from tomato_mcp import platform_api
from tomato_mcp import tools as tools_module
from tomato_mcp.figures import Figures, FiguresUnavailableError
from tomato_mcp.main import create_app
from tomato_mcp.periods import IST, Period
from tomato_mcp.settings import McpSettings
from tomato_workers.traces import TRACE_COLUMNS, TRACES_TABLE, _row

MCP_TOKEN = "mcp-token-0123456789-0123456789-abcdef"
ADMIN_TOKEN = "admin-token-0123456789-0123456789-abcd"
HOST = "tomato.example"
SUPPORT, SEARCH, SEARCH_ADS = (uuid.UUID(int=number) for number in (1, 2, 3))
TODAY = datetime.now(UTC).astimezone(IST).date()
YESTERDAY = TODAY - timedelta(days=1)
RUPEE = 1_000_000

TOOLS = {
    "spend_by_team",
    "spend_by_day",
    "team_report",
    "problem_requests",
    "request_details",
    "provider_health",
    "list_teams",
}


def _at(days_ago: int, hour: int = 12, minute: int = 0) -> datetime:
    """An Indian wall-clock time, some days ago."""
    moment = datetime.combine(TODAY - timedelta(days=days_ago), time(hour, minute), IST)
    return moment.astimezone(UTC)


def _event(team: uuid.UUID, ts: datetime, **fields: Any) -> TraceEvent:
    values: dict[str, Any] = {
        "trace_id": str(uuid.uuid4()),
        "ts": ts,
        "org_id": "org-1",
        "team_id": str(team),
        "key_id": "key-1",
        "route": "default",
        "requested_model": "auto",
        "strategy": "cheapest",
        "served_provider": "openai",
        "served_model": "gpt-4.1-mini",
        "attempts": (),
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cost_micro_inr": RUPEE,
        "latency_ms": 100,
        "status_code": 200,
    }
    return TraceEvent.model_validate(values | fields)


class ControlPlane:
    """Answers like the control plane and keeps every request it received."""

    def __init__(self) -> None:
        self.names = {SUPPORT: "Support", SEARCH: "Search", SEARCH_ADS: "Search Ads"}
        self.budget: BudgetPolicy | None = BudgetPolicy(limit_micro_inr=200 * RUPEE)
        self.traces: dict[str, TraceDetail] = {}
        self.requests: list[httpx.Request] = []
        self.is_down = False

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.is_down:
            return httpx.Response(503)
        if request.headers["authorization"] != f"Bearer {ADMIN_TOKEN}":
            return httpx.Response(401)
        kind, _, item = request.url.path.removeprefix("/api/v1/").partition("/")
        match kind:
            case "team-names":
                search = request.url.params["q"].casefold()
                body: Any = TeamNames(
                    teams=[
                        TeamName(id=team_id, name=name)
                        for team_id, name in sorted(self.names.items(), key=lambda team: team[1])
                        if search in name.casefold()
                    ]
                )
            case "teams" if (team_id := uuid.UUID(item)) in self.names:
                body = TeamView(
                    id=team_id,
                    name=self.names[team_id],
                    slug="team",
                    is_active=True,
                    created_at=_at(30),
                    budget=self.budget,
                    blocked_topics=[],
                    routes={},
                    keys=[],
                )
            case "traces" if item in self.traces:
                body = self.traces[item]
            case "providers":
                body = ProviderList(
                    providers=[
                        ProviderView(
                            name="openai",
                            host="api.openai.com",
                            status="ready",
                            has_key=True,
                            models=[_model("gpt-4.1-mini", True), _model("gpt-4.1", False)],
                        )
                    ]
                )
            case _:
                return httpx.Response(404)
        return httpx.Response(200, content=body.model_dump_json())


def _model(name: str, is_enabled: bool) -> ModelView:
    return ModelView(
        id=f"openai/{name}",
        model=name,
        tier="small",
        is_enabled=is_enabled,
        price_input_usd_per_mtok=Decimal(1),
        price_output_usd_per_mtok=Decimal(1),
    )


@pytest.fixture
def control_plane() -> ControlPlane:
    return ControlPlane()


@pytest.fixture
def settings() -> McpSettings:
    return McpSettings(
        mcp_token=SecretStr(MCP_TOKEN),
        mcp_public_host=HOST,
        clickhouse_url=SecretStr("http://unused"),
        control_plane_url="http://control-plane:8000",
        admin_token=SecretStr(ADMIN_TOKEN),
    )


@asynccontextmanager
async def _http(
    settings: McpSettings,
    control_plane: ControlPlane,
    clickhouse: AsyncClient | None,
    token: str | None = MCP_TOKEN,
) -> AsyncIterator[httpx2.AsyncClient]:
    async def connect() -> AsyncClient:
        if clickhouse is None:
            raise OperationalError("connection refused to http://tomato:secret-password@db")
        return clickhouse

    app = create_app(settings, connect, httpx.MockTransport(control_plane.answer))
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=f"https://{HOST}", headers=headers
        ) as http,
    ):
        yield http


@asynccontextmanager
async def _client(
    settings: McpSettings, control_plane: ControlPlane, clickhouse: AsyncClient | None
) -> AsyncIterator[Client]:
    async with (
        _http(settings, control_plane, clickhouse) as http,
        Client(streamable_http_client(f"https://{HOST}/mcp", http_client=http)) as client,
    ):
        yield client


async def _ask(client: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def _refusal(client: Client, tool: str, **arguments: Any) -> str:
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    return str(getattr(result.content[0], "text", ""))


async def _store(clickhouse: AsyncClient, *events: TraceEvent) -> None:
    await clickhouse.insert(
        TRACES_TABLE, [_row(event) for event in events], column_names=TRACE_COLUMNS
    )


# --- Access ---------------------------------------------------------------------------------


@pytest.mark.parametrize("token", [None, "", "wrong", ADMIN_TOKEN, MCP_TOKEN + "x"])
async def test_a_request_without_the_right_token_gets_401_and_reaches_nothing(
    settings: McpSettings, control_plane: ControlPlane, token: str | None
) -> None:
    async with _http(settings, control_plane, None, token) as http:
        response = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert control_plane.requests == []


async def test_another_host_name_is_refused(
    settings: McpSettings, control_plane: ControlPlane
) -> None:
    async with _http(settings, control_plane, None) as http:
        response = await http.post(
            "/mcp",
            headers={"Host": "attacker.example", "Accept": "application/json"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )

    assert response.status_code == 421


async def test_the_health_check_needs_no_token(
    settings: McpSettings, control_plane: ControlPlane
) -> None:
    async with _http(settings, control_plane, None, token=None) as http:
        assert (await http.get("/healthz")).json() == {"status": "ok"}


@pytest.mark.parametrize("token", ["", "x" * 31])
def test_the_service_does_not_start_with_a_short_token(token: str) -> None:
    with pytest.raises(ValidationError, match="mcp_token"):
        McpSettings(
            mcp_token=SecretStr(token),
            clickhouse_url=SecretStr("http://unused"),
            control_plane_url="http://control-plane:8000",
            admin_token=SecretStr(ADMIN_TOKEN),
        )


async def test_every_tool_is_listed_and_marked_read_only(
    settings: McpSettings, control_plane: ControlPlane
) -> None:
    async with _client(settings, control_plane, None) as client:
        tools = (await client.list_tools()).tools

    assert {tool.name for tool in tools} == TOOLS
    assert all(tool.annotations and tool.annotations.read_only_hint for tool in tools)
    assert all(tool.description for tool in tools)


# --- Figures --------------------------------------------------------------------------------


@pytest.mark.integration
async def test_which_team_spent_the_most_yesterday(
    settings: McpSettings, control_plane: ControlPlane, clickhouse: AsyncClient
) -> None:
    await _store(
        clickhouse,
        _event(SUPPORT, _at(1, 0, 0), cost_micro_inr=70 * RUPEE),
        _event(SUPPORT, _at(1, 23, 59), cost_micro_inr=50 * RUPEE + 1),
        _event(SEARCH, _at(1), cost_micro_inr=80 * RUPEE, status_code=502),
        # The minute before and the minute after yesterday in India.
        _event(SEARCH, _at(2, 23, 59), cost_micro_inr=500 * RUPEE),
        _event(SEARCH, _at(0, 0, 0), cost_micro_inr=500 * RUPEE),
    )

    async with _client(settings, control_plane, clickhouse) as client:
        answer = await _ask(client, "spend_by_team")
        biggest = await _ask(client, "spend_by_team", top=1)

    assert answer["first_day"] == answer["last_day"] == str(YESTERDAY)
    assert answer["note"] == ""
    assert [team["team"] for team in answer["teams"]] == ["Support", "Search"]
    assert Decimal(answer["teams"][0]["spend_inr"]) == Decimal("120.000001")
    assert answer["teams"][1]["failed_percent"] == 100
    assert Decimal(answer["all_teams"]["spend_inr"]) == Decimal("200.000001")
    assert answer["all_teams"]["requests"] == 3
    # The total covers every team, however few are listed.
    assert len(biggest["teams"]) == 1
    assert biggest["all_teams"] == answer["all_teams"]


@pytest.mark.integration
async def test_the_figures_equal_the_dashboards(clickhouse: AsyncClient) -> None:
    now = datetime.now(UTC)
    await _store(
        clickhouse,
        *(
            _event(team, now, cost_micro_inr=cost, latency_ms=latency, status_code=status)
            for team, cost, latency, status in [
                (SUPPORT, 1_234_567, 80, 200),
                (SUPPORT, 7, 900, 429),
                (SEARCH, 99, 300, 503),
            ]
        ),
    )

    async def connect() -> AsyncClient:
        return clickhouse

    class NoNames(Analytics):
        async def _team_names(self, team_ids: Any) -> dict[str, str]:
            return {}

    dashboard = await NoNames(connect, None).dashboard(hours=1)  # type: ignore[arg-type]
    figures = Figures(connect, 4)
    today = now.astimezone(IST).date()
    total = await figures.total(Period(today, today))
    teams = await figures.by_team(Period(today, today), 20)

    assert [(team["team_id"], team["spend_micro_inr"]) for team in teams] == [
        (team.team_id, team.spend_micro_inr) for team in dashboard.teams
    ]
    for row, shown in [(total, dashboard.total), *zip(teams, dashboard.teams, strict=True)]:
        for field in ("requests", "client_errors", "server_errors", "saved_micro_inr"):
            assert row[field] == getattr(shown, field)
        assert list(row["latency"]) == [shown.p50_latency_ms, shown.p95_latency_ms]


@pytest.mark.integration
async def test_an_empty_period_says_so_and_names_the_last_day_with_requests(
    settings: McpSettings, control_plane: ControlPlane, clickhouse: AsyncClient
) -> None:
    async with _client(settings, control_plane, clickhouse) as client:
        never = await _ask(client, "spend_by_team")
        await _store(clickhouse, _event(SUPPORT, _at(4, 0, 10)), _event(SEARCH, _at(1)))
        answer = await _ask(client, "team_report", team="Support", period="yesterday")
        problems = await _ask(client, "problem_requests", team="Support", period="yesterday")

    assert never["note"] == "There are no requests at all yet."
    assert never["teams"] == []
    expected = (
        f"There are no requests on {YESTERDAY}. "
        f"The last day with requests is {TODAY - timedelta(days=4)}."
    )
    assert answer["note"] == problems["note"] == expected
    assert answer["usage"]["requests"] == answer["usage"]["p95_latency_ms"] == 0


@pytest.mark.integration
async def test_spend_by_day_uses_indian_days_and_one_team(
    settings: McpSettings, control_plane: ControlPlane, clickhouse: AsyncClient
) -> None:
    await _store(
        clickhouse,
        _event(SUPPORT, _at(3, 23, 59)),
        _event(SUPPORT, _at(2, 0, 0)),
        _event(SUPPORT, _at(2, 5, 29)),
        _event(SEARCH, _at(2)),
    )

    async with _client(settings, control_plane, clickhouse) as client:
        everyone = await _ask(client, "spend_by_day")
        one_team = await _ask(client, "spend_by_day", team=str(SUPPORT))

    days = [str(TODAY - timedelta(days=3)), str(TODAY - timedelta(days=2))]
    assert [(day["day"], day["requests"]) for day in everyone["days"]] == [
        (days[0], 1),
        (days[1], 3),
    ]
    assert everyone["team"] == "all teams"
    assert [day["requests"] for day in one_team["days"]] == [1, 2]
    assert one_team["team"] == "Support"


@pytest.mark.integration
async def test_team_report_shows_the_share_of_this_months_budget(
    settings: McpSettings, control_plane: ControlPlane, clickhouse: AsyncClient
) -> None:
    now = datetime.now(UTC)
    await _store(clickhouse, _event(SUPPORT, now, cost_micro_inr=50 * RUPEE, cache="exact"))

    async with _client(settings, control_plane, clickhouse) as client:
        # The budget counts this month even when the question is about another period.
        report = await _ask(
            client, "team_report", team="support", start="2026-01-01", end="2026-01-02"
        )
        month = await _ask(client, "team_report", team="Support")
        control_plane.budget = BudgetPolicy(limit_micro_inr=20 * RUPEE)
        overspent = await _ask(client, "team_report", team="Support")
        control_plane.budget = BudgetPolicy(limit_tokens=1000)
        tokens_only = await _ask(client, "team_report", team="Support")
        control_plane.budget = None
        unlimited = await _ask(client, "team_report", team="Support")

    assert report["usage"]["requests"] == 0
    budget = report["budget_this_month"]
    assert budget["used_percent"] == 25
    assert (Decimal(budget["limit_inr"]), Decimal(budget["remaining_inr"])) == (200, 150)
    assert month["usage"]["cache_hit_percent"] == 100
    assert month["usage"]["typical_latency_ms"] == 100
    assert overspent["budget_this_month"]["used_percent"] == 250
    assert Decimal(overspent["budget_this_month"]["remaining_inr"]) == 0
    assert tokens_only["budget_this_month"]["used_percent"] is None
    assert tokens_only["budget_this_month"]["used_tokens"] == 15
    assert unlimited["budget_this_month"] is None


@pytest.mark.integration
async def test_problem_requests_lists_the_newest_failures_or_the_slowest(
    settings: McpSettings, control_plane: ControlPlane, clickhouse: AsyncClient
) -> None:
    old = _event(SUPPORT, _at(1, 9), status_code=429, error_code="budget_exceeded", latency_ms=3)
    new = _event(SEARCH, _at(1, 10), status_code=502, latency_ms=700)
    slow = _event(uuid.UUID(int=9), _at(1, 8), latency_ms=9000)
    # The same event twice, as after a redelivery.
    await _store(clickhouse, old, new, slow)
    await _store(clickhouse, new)

    async with _client(settings, control_plane, clickhouse) as client:
        failed = await _ask(client, "problem_requests", period="yesterday")
        slowest = await _ask(
            client, "problem_requests", period="yesterday", kind="slowest", limit=2
        )
        none = await _ask(
            client,
            "problem_requests",
            start=str(TODAY - timedelta(days=1)),
            end=str(YESTERDAY),
            team=str(SUPPORT),
            kind="failed",
            limit=1,
        )
        await _store(clickhouse, _event(SUPPORT, _at(3)))
        fine = await _ask(
            client,
            "problem_requests",
            start=str(TODAY - timedelta(days=3)),
            end=str(TODAY - timedelta(days=3)),
        )

    assert [row["trace_id"] for row in failed["requests"]] == [new.trace_id, old.trace_id]
    assert failed["requests"][1]["error_code"] == "budget_exceeded"
    assert failed["requests"][0]["at"].endswith("+05:30")
    assert [row["trace_id"] for row in slowest["requests"]] == [slow.trace_id, new.trace_id]
    assert slowest["requests"][0]["team"] == "(deleted team)"
    assert [row["trace_id"] for row in none["requests"]] == [old.trace_id]
    assert fine["note"] == "No request failed."


@pytest.mark.integration
async def test_a_query_that_writes_is_refused(clickhouse: AsyncClient) -> None:
    async def connect() -> AsyncClient:
        return clickhouse

    await _store(clickhouse, _event(SUPPORT, _at(1)))
    figures = Figures(connect, 4)

    with pytest.raises(FiguresUnavailableError) as refused:
        await figures._rows("ALTER TABLE traces DELETE WHERE 1", {})

    assert "readonly" in str(refused.value.__cause__).lower()
    assert await figures.last_day() == YESTERDAY


# --- Names, requests and providers ----------------------------------------------------------


@pytest.mark.integration
async def test_a_team_is_found_by_exact_name_single_match_or_id(
    settings: McpSettings, control_plane: ControlPlane, clickhouse: AsyncClient
) -> None:
    async with _client(settings, control_plane, clickhouse) as client:
        for asked, found in [
            ("search", "Search"),
            ("ads", "Search Ads"),
            (str(SUPPORT), "Support"),
        ]:
            assert (await _ask(client, "team_report", team=asked))["team"] == found


async def test_an_unclear_team_gets_a_message_with_the_close_matches(
    settings: McpSettings, control_plane: ControlPlane
) -> None:
    async with _client(settings, control_plane, None) as client:
        several = await _refusal(client, "team_report", team="sea")
        nobody = await _refusal(client, "spend_by_day", team="Legal")
        no_name = await _refusal(client, "team_report", team=" ")
        no_id = await _refusal(client, "team_report", team=str(uuid.UUID(int=77)))

    assert f"Search ({SEARCH}), Search Ads ({SEARCH_ADS})" in several
    assert "There is no team called 'Legal'." in nobody
    assert "There is no team called ''." in no_name
    assert "There is no team with the id" in no_id


async def test_request_details_shows_each_attempt(
    settings: McpSettings, control_plane: ControlPlane
) -> None:
    trace_id = str(uuid.uuid4())
    event = _event(
        SUPPORT,
        _at(1),
        trace_id=trace_id,
        fallback_used=True,
        pii_counts={"phone": 2},
        attempts=(
            TraceAttempt(
                deployment="anthropic/claude-haiku-5-5",
                provider="anthropic",
                outcome="failed",
                error_class="retryable",
                status_code=503,
                latency_ms=5,
            ),
            TraceAttempt(
                deployment="openai/gpt-4.1-mini",
                provider="openai",
                outcome="succeeded",
                latency_ms=80,
            ),
        ),
    )
    control_plane.traces[trace_id] = TraceDetail.model_validate(
        {**event.model_dump(), "schema_result": "", "team_name": "Support"}
    )

    async with _client(settings, control_plane, None) as client:
        details = await _ask(client, "request_details", trace_id=trace_id)
        unknown = await _refusal(client, "request_details", trace_id=str(uuid.uuid4()))

    assert [(attempt["provider"], attempt["outcome"]) for attempt in details["attempts"]] == [
        ("anthropic", "failed"),
        ("openai", "succeeded"),
    ]
    assert details["team"] == "Support"
    assert details["used_fallback"] is True
    assert Decimal(details["cost_inr"]) == 1
    assert details["personal_data_hidden"] == {"phone": 2}
    assert "There is no request with the trace id" in unknown


async def test_provider_health_and_team_search(
    settings: McpSettings, control_plane: ControlPlane
) -> None:
    async with _client(settings, control_plane, None) as client:
        providers = await _ask(client, "provider_health")
        teams = await _ask(client, "list_teams", search="search")

    # Only models that are switched on.
    assert providers["providers"] == [
        {"name": "openai", "status": "ready", "models": ["openai/gpt-4.1-mini"]}
    ]
    assert [team["name"] for team in teams["teams"]] == ["Search", "Search Ads"]


# --- Failures and secrets -------------------------------------------------------------------


async def test_a_store_that_is_down_is_named_without_its_address(
    settings: McpSettings, control_plane: ControlPlane
) -> None:
    async with _client(settings, control_plane, None) as client:
        no_figures = await _refusal(client, "spend_by_team")
        control_plane.is_down = True
        no_names = await _refusal(client, "list_teams")

    assert "The trace store did not answer." in no_figures
    assert "secret-password" not in no_figures
    assert "The control plane did not answer." in no_names


async def test_bad_dates_and_limits_are_refused(
    settings: McpSettings, control_plane: ControlPlane
) -> None:
    async with _client(settings, control_plane, None) as client:
        backwards = await _refusal(client, "spend_by_team", start="2026-03-05", end="2026-03-01")
        await _refusal(client, "spend_by_team", top=21)
        await _refusal(client, "problem_requests", limit=21)
        await _refusal(client, "spend_by_team", period="last_year")

    assert "The start date is after the end date." in backwards


@pytest.mark.integration
async def test_every_tool_only_reads_and_no_secret_leaves_the_service(
    settings: McpSettings,
    control_plane: ControlPlane,
    clickhouse: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event = _event(SUPPORT, _at(0, 0, 0))
    await _store(clickhouse, event)
    control_plane.traces[event.trace_id] = TraceDetail.model_validate(
        {**event.model_dump(), "schema_result": "", "team_name": "Support"}
    )
    arguments = {
        "team_report": {"team": "Support"},
        "request_details": {"trace_id": event.trace_id},
    }
    logs: list[Any] = []

    def keep(_logger: Any, _method: str, entry: Any) -> Any:
        logs.append(dict(entry))
        raise structlog.DropEvent

    async with _client(settings, control_plane, clickhouse) as client:
        for module in (figures_module, platform_api, tools_module):
            monkeypatch.setattr(module, "logger", structlog.wrap_logger(None, processors=[keep]))
        answers = [await _ask(client, tool, **arguments.get(tool, {})) for tool in TOOLS]
        await _refusal(client, "team_report", team="Private Name")

    assert control_plane.requests
    assert {request.method for request in control_plane.requests} == {"GET"}
    said = f"{answers}{logs}"
    assert MCP_TOKEN not in said
    assert ADMIN_TOKEN not in said
    # One line per call, without what was asked.
    calls = [entry for entry in logs if entry["event"] == "tool_called"]
    assert {entry["tool"] for entry in calls} == TOOLS
    assert "Private Name" not in str(logs)
