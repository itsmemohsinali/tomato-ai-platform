import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.api_keys import ApiKeyVerifier
from tomato_common.projection import (
    TeamConfig,
    revoked_api_key_key,
    team_config_key,
)
from tomato_control.main import build_control_plane, create_app
from tomato_control.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

ADMIN_TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
YEAR_S = 365 * 24 * 3600


@pytest.fixture
async def admin(
    settings: ControlPlaneSettings,
    engine: AsyncEngine,
    redis: Redis,
    seed_catalog: Callable[[], Awaitable[Any]],
) -> AsyncIterator[httpx.AsyncClient]:
    await seed_catalog()
    app = create_app(settings.model_copy(update={"admin_token": SecretStr(ADMIN_TOKEN)}))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://control") as http:
            yield http


async def _create(admin: httpx.AsyncClient, name: str = "Support", **extra: Any) -> dict[str, Any]:
    response = await admin.post("/api/v1/teams", json={"name": name, **extra}, headers=AUTH)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def _projected(redis: Redis, team_id: str) -> TeamConfig:
    raw = await redis.get(team_config_key(team_id))
    assert raw is not None
    return TeamConfig.model_validate_json(raw)


async def _audit_actions(engine: AsyncEngine) -> list[tuple[str, str]]:
    async with engine.connect() as connection:
        rows = await connection.execute(text("SELECT actor, action FROM audit_log ORDER BY id"))
        return [(actor, action) for actor, action in rows]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/teams"),
        ("POST", "/api/v1/teams"),
        ("GET", f"/api/v1/teams/{uuid.uuid4()}"),
        ("PUT", f"/api/v1/teams/{uuid.uuid4()}/budget"),
        ("PUT", f"/api/v1/teams/{uuid.uuid4()}/routes/chat"),
        ("POST", f"/api/v1/teams/{uuid.uuid4()}/keys"),
        ("POST", f"/api/v1/keys/{uuid.uuid4()}/revoke"),
        ("GET", "/api/v1/deployments"),
    ],
)
@pytest.mark.parametrize("token", [None, "wrong" * 8])
async def test_every_team_endpoint_needs_the_admin_token(
    admin: httpx.AsyncClient, method: str, path: str, token: str | None
) -> None:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = await admin.request(method, path, json={}, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_admin_token"


async def test_created_team_gets_a_working_key_shown_once_and_is_projected(
    admin: httpx.AsyncClient, redis: Redis, signing_keys: tuple[str, str]
) -> None:
    created = await _create(
        admin, "Food Delivery", rpm_limit=30, budget_inr="250.5", blocked_topics=["Politics"]
    )

    claims = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane").verify(
        created["api_key"]
    )
    assert (claims.team_id, claims.key_id) == (created["team_id"], created["key_id"])
    team = created["team"]
    assert (team["name"], team["slug"]) == ("Food Delivery", "food-delivery")
    assert team["budget"]["limit_micro_inr"] == 250_500_000
    assert team["blocked_topics"] == ["Politics"]
    assert list(team["routes"]) == ["default"]
    [key] = team["keys"]
    assert key["last4"] == created["api_key"][-4:]
    assert "api_key" not in key
    config = await _projected(redis, created["team_id"])
    assert config.key_rpm == {created["key_id"]: 30}

    listed = (await admin.get("/api/v1/teams", headers=AUTH)).json()["teams"]
    assert [entry["id"] for entry in listed] == [created["team_id"]]
    assert "api_key" not in str(listed)


async def test_a_second_team_with_the_same_short_name_is_refused(
    admin: httpx.AsyncClient,
) -> None:
    await _create(admin, "Support")
    response = await admin.post("/api/v1/teams", json={"name": "support!"}, headers=AUTH)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "team_exists"
    assert len((await admin.get("/api/v1/teams", headers=AUTH)).json()["teams"]) == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": ""},
        {"name": "x" * 201},
        {"name": "A", "rpm_limit": 0},
        {"name": "A", "budget_inr": -1},
    ],
)
async def test_invalid_team_requests_get_422(
    admin: httpx.AsyncClient, body: dict[str, Any]
) -> None:
    response = await admin.post("/api/v1/teams", json=body, headers=AUTH)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


async def test_team_list_carries_each_teams_keys_newest_first(
    admin: httpx.AsyncClient,
) -> None:
    for index in range(3):
        created = await _create(admin, f"Team {index}")
        await admin.post(
            f"/api/v1/teams/{created['team_id']}/keys", json={"name": "second"}, headers=AUTH
        )
    listed = (await admin.get("/api/v1/teams", headers=AUTH)).json()["teams"]
    assert sorted(team["name"] for team in listed) == ["Team 0", "Team 1", "Team 2"]
    assert all([key["name"] for key in team["keys"]] == ["second", "default"] for team in listed)


async def test_budget_set_and_clear_are_applied_and_audited(
    admin: httpx.AsyncClient, redis: Redis, engine: AsyncEngine
) -> None:
    team_id = (await _create(admin))["team_id"]

    response = await admin.put(
        f"/api/v1/teams/{team_id}/budget",
        json={"limit_micro_inr": 5_000_000, "strict": True},
        headers=AUTH,
    )
    assert response.status_code == 200
    assert response.json()["budget"] == {
        "limit_micro_inr": 5_000_000,
        "limit_tokens": None,
        "strict": True,
    }
    config = await _projected(redis, team_id)
    assert config.budget is not None and config.budget.strict

    cleared = await admin.delete(f"/api/v1/teams/{team_id}/budget", headers=AUTH)
    assert cleared.status_code == 204
    assert (await _projected(redis, team_id)).budget is None
    assert await _audit_actions(engine) == [
        ("admin", "team.create"),
        ("admin", "budget.set"),
        ("admin", "budget.clear"),
    ]


async def test_a_budget_without_any_limit_is_refused(admin: httpx.AsyncClient) -> None:
    team_id = (await _create(admin))["team_id"]
    response = await admin.put(
        f"/api/v1/teams/{team_id}/budget", json={"strict": True}, headers=AUTH
    )
    assert response.status_code == 422


async def test_topics_and_key_limit_changes_reach_the_gateway_config(
    admin: httpx.AsyncClient, redis: Redis, engine: AsyncEngine
) -> None:
    created = await _create(admin)
    team_id, key_id = created["team_id"], created["key_id"]

    topics = await admin.put(
        f"/api/v1/teams/{team_id}/blocked-topics",
        json={"topics": ["crypto", " Gambling ", "CRYPTO"]},
        headers=AUTH,
    )
    assert topics.json()["blocked_topics"] == ["crypto", "Gambling"]
    rpm = await admin.put(f"/api/v1/keys/{key_id}/rpm", json={"rpm_limit": 12}, headers=AUTH)
    assert rpm.status_code == 204

    config = await _projected(redis, team_id)
    assert config.blocked_topics == ("crypto", "Gambling")
    assert config.key_rpm == {key_id: 12}
    removed = await admin.put(f"/api/v1/keys/{key_id}/rpm", json={"rpm_limit": None}, headers=AUTH)
    assert removed.status_code == 204
    assert (await _projected(redis, team_id)).key_rpm == {}
    actions = [action for _, action in await _audit_actions(engine)]
    assert actions == ["team.create", "topics.set", "key.rpm.set", "key.rpm.set"]


async def test_route_set_validates_on_the_server_and_delete_removes_it(
    admin: httpx.AsyncClient, redis: Redis, engine: AsyncEngine
) -> None:
    team_id = (await _create(admin))["team_id"]
    policy = {"strategy": "fastest", "candidates": ["openai/gpt-4.1-mini"], "max_attempts": 2}

    saved = await admin.put(f"/api/v1/teams/{team_id}/routes/chat", json=policy, headers=AUTH)
    assert saved.status_code == 200
    assert saved.json()["routes"]["chat"]["strategy"] == "fastest"
    assert (await _projected(redis, team_id)).routes["chat"].max_attempts == 2

    unknown = await admin.put(
        f"/api/v1/teams/{team_id}/routes/chat",
        json={"candidates": ["nobody/nothing"]},
        headers=AUTH,
    )
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (422, "invalid_route")
    bad_name = await admin.put(f"/api/v1/teams/{team_id}/routes/Bad Name", json={}, headers=AUTH)
    assert bad_name.json()["error"]["code"] == "invalid_route"
    too_slow = await admin.put(
        f"/api/v1/teams/{team_id}/routes/chat",
        json={"ttft_timeout_ms": 500_000},
        headers=AUTH,
    )
    assert (too_slow.status_code, too_slow.json()["error"]["code"]) == (422, "invalid_request")

    deleted = await admin.delete(f"/api/v1/teams/{team_id}/routes/chat", headers=AUTH)
    assert deleted.status_code == 204
    assert "chat" not in (await _projected(redis, team_id)).routes
    default = await admin.delete(f"/api/v1/teams/{team_id}/routes/default", headers=AUTH)
    assert default.json()["error"]["code"] == "invalid_route"
    missing = await admin.delete(f"/api/v1/teams/{team_id}/routes/chat", headers=AUTH)
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "route_not_found")
    actions = [action for _, action in await _audit_actions(engine)]
    assert actions == ["team.create", "route.set", "route.delete"]


async def test_route_shadow_candidate_is_stored_projected_audited_and_cleared(
    admin: httpx.AsyncClient, redis: Redis, engine: AsyncEngine
) -> None:
    team_id = (await _create(admin))["team_id"]
    shadow = {"deployment": "anthropic/claude-haiku-5-5", "sample_rate": 0.25}
    policy = {"candidates": ["openai/gpt-4.1-mini"], "shadow": shadow}

    saved = await admin.put(f"/api/v1/teams/{team_id}/routes/chat", json=policy, headers=AUTH)
    assert saved.status_code == 200, saved.text
    assert saved.json()["routes"]["chat"]["shadow"] == shadow
    projected = (await _projected(redis, team_id)).routes["chat"].shadow
    assert projected is not None
    assert (projected.deployment, projected.sample_rate) == ("anthropic/claude-haiku-5-5", 0.25)
    async with engine.connect() as connection:
        details = await connection.scalar(
            text("SELECT details FROM audit_log WHERE action = 'route.set'")
        )
    assert details["shadow"] == shadow

    cleared = await admin.put(
        f"/api/v1/teams/{team_id}/routes/chat",
        json={"candidates": ["openai/gpt-4.1-mini"]},
        headers=AUTH,
    )
    assert cleared.json()["routes"]["chat"]["shadow"] is None
    assert (await _projected(redis, team_id)).routes["chat"].shadow is None


@pytest.mark.parametrize(
    ("shadow", "code"),
    [
        ({"deployment": "nobody/nothing", "sample_rate": 0.5}, "invalid_route"),
        ({"deployment": "anthropic/claude-haiku-5-5", "sample_rate": 1.5}, "invalid_request"),
        ({"deployment": "anthropic/claude-haiku-5-5", "sample_rate": -0.1}, "invalid_request"),
        ({"deployment": "anthropic/claude-haiku-5-5"}, "invalid_request"),
    ],
    ids=["unknown-deployment", "rate-above-1", "rate-below-0", "rate-missing"],
)
async def test_invalid_shadow_settings_are_refused_and_change_nothing(
    admin: httpx.AsyncClient, redis: Redis, shadow: dict[str, Any], code: str
) -> None:
    team_id = (await _create(admin))["team_id"]
    response = await admin.put(
        f"/api/v1/teams/{team_id}/routes/chat", json={"shadow": shadow}, headers=AUTH
    )
    assert (response.status_code, response.json()["error"]["code"]) == (422, code)
    assert "chat" not in (await _projected(redis, team_id)).routes


async def test_database_refuses_a_shadow_candidate_without_a_rate(
    admin: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    team_id = (await _create(admin))["team_id"]
    async with engine.begin() as connection:
        with pytest.raises(IntegrityError):
            await connection.execute(
                text(
                    "UPDATE route_policies SET shadow_deployment = 'openai/gpt-4.1-mini' "
                    "WHERE team_id = :team_id"
                ),
                {"team_id": team_id},
            )


async def test_new_key_works_and_revoke_marks_it_for_the_gateway(
    admin: httpx.AsyncClient, redis: Redis, engine: AsyncEngine, signing_keys: tuple[str, str]
) -> None:
    created = await _create(admin, rpm_limit=10)
    team_id = created["team_id"]

    issued = await admin.post(
        f"/api/v1/teams/{team_id}/keys", json={"name": "rotation", "rpm_limit": 5}, headers=AUTH
    )
    assert issued.status_code == 201
    new_key = issued.json()
    claims = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane").verify(
        new_key["api_key"]
    )
    assert claims.key_id == new_key["key_id"]
    assert (await _projected(redis, team_id)).key_rpm == {
        created["key_id"]: 10,
        new_key["key_id"]: 5,
    }

    revoked = await admin.post(f"/api/v1/keys/{created['key_id']}/revoke", headers=AUTH)
    assert revoked.status_code == 200
    first_revocation = revoked.json()["revoked_at"]
    assert first_revocation is not None
    # The gateway refuses a key while this marker exists (gateway tests: 401 api_key_revoked).
    marker = revoked_api_key_key(team_id, created["key_id"])
    assert await redis.exists(marker)
    assert YEAR_S - 120 < await redis.ttl(marker) <= YEAR_S
    assert (await _projected(redis, team_id)).key_rpm == {new_key["key_id"]: 5}

    again = await admin.post(f"/api/v1/keys/{created['key_id']}/revoke", headers=AUTH)
    assert again.json()["revoked_at"] == first_revocation
    actions = [action for _, action in await _audit_actions(engine)]
    assert actions == ["team.create", "key.create", "key.revoke", "key.revoke"]


async def test_project_all_restores_revocations_after_redis_data_loss(
    admin: httpx.AsyncClient, redis: Redis, settings: ControlPlaneSettings
) -> None:
    created = await _create(admin)
    await admin.post(f"/api/v1/keys/{created['key_id']}/revoke", headers=AUTH)
    await redis.flushdb()

    control_plane = build_control_plane(settings)
    try:
        await control_plane.teams.publish_all()
    finally:
        await control_plane.redis.aclose()
        await control_plane.engine.dispose()
    assert await redis.exists(revoked_api_key_key(created["team_id"], created["key_id"]))


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/v1/teams/{team}", None),
        ("PUT", "/api/v1/teams/{team}/budget", {"limit_tokens": 1}),
        ("DELETE", "/api/v1/teams/{team}/budget", None),
        ("PUT", "/api/v1/teams/{team}/blocked-topics", {"topics": []}),
        ("PUT", "/api/v1/teams/{team}/routes/chat", {}),
        ("POST", "/api/v1/teams/{team}/keys", {"name": "x"}),
    ],
)
async def test_unknown_team_gets_404(
    admin: httpx.AsyncClient, method: str, path: str, body: dict[str, Any] | None
) -> None:
    response = await admin.request(method, path.format(team=uuid.uuid4()), json=body, headers=AUTH)
    assert (response.status_code, response.json()["error"]["code"]) == (404, "team_not_found")


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/v1/keys/{key}/revoke", None),
        ("PUT", "/api/v1/keys/{key}/rpm", {"rpm_limit": 3}),
    ],
)
async def test_unknown_key_gets_404(
    admin: httpx.AsyncClient, method: str, path: str, body: dict[str, Any] | None
) -> None:
    response = await admin.request(method, path.format(key=uuid.uuid4()), json=body, headers=AUTH)
    assert (response.status_code, response.json()["error"]["code"]) == (404, "api_key_not_found")


async def test_failed_change_leaves_no_audit_row(
    admin: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    team_id = (await _create(admin))["team_id"]
    await admin.put(
        f"/api/v1/teams/{team_id}/routes/chat", json={"candidates": ["nobody/x"]}, headers=AUTH
    )
    assert [action for _, action in await _audit_actions(engine)] == ["team.create"]


async def test_deployments_list_the_route_candidates(admin: httpx.AsyncClient) -> None:
    response = await admin.get("/api/v1/deployments", headers=AUTH)
    ids = [deployment["id"] for deployment in response.json()["deployments"]]
    assert "openai/gpt-4.1-mini" in ids
    assert ids == sorted(ids)


async def _pages(admin: httpx.AsyncClient, limit: int, **params: str) -> list[list[str]]:
    """Team names page by page, following `next_after` to the end."""
    pages: list[list[str]] = []
    after: str | None = None
    while True:
        query = {"limit": limit, **params, **({"after": after} if after else {})}
        body = (await admin.get("/api/v1/teams", params=query, headers=AUTH)).json()
        pages.append([team["name"] for team in body["teams"]])
        after = body["next_after"]
        if after is None:
            return pages


async def test_team_pages_cover_every_team_once_in_name_order(admin: httpx.AsyncClient) -> None:
    for name in ("Payments", "R&D", "Customer Support", "Offshore", "Delivery"):
        await _create(admin, name)

    assert await _pages(admin, 2) == [
        ["Customer Support", "Delivery"],
        ["Offshore", "Payments"],
        ["R&D"],
    ]


async def test_team_search_ignores_case_and_treats_wildcards_as_text(
    admin: httpx.AsyncClient,
) -> None:
    for name in ("Customer Support", "Offshore Support", "Payments", "100% Fresh"):
        await _create(admin, name)

    assert await _pages(admin, 1, q="support") == [["Customer Support"], ["Offshore Support"], []]
    assert await _pages(admin, 10, q="%") == [["100% Fresh"]]
    names = await admin.get("/api/v1/team-names", params={"q": "PAY"}, headers=AUTH)
    assert [set(team) for team in names.json()["teams"]] == [{"id", "name"}]


async def test_team_page_limits_and_cursor_are_checked(admin: httpx.AsyncClient) -> None:
    for query in ("limit=0", "limit=101", "after=nope"):
        assert (await admin.get(f"/api/v1/teams?{query}", headers=AUTH)).status_code == 422
    gone = await admin.get(f"/api/v1/teams?after={uuid.uuid4()}", headers=AUTH)
    assert (gone.status_code, gone.json()["error"]["code"]) == (404, "team_not_found")


async def test_team_page_runs_a_fixed_number_of_queries(
    admin: httpx.AsyncClient, settings: ControlPlaneSettings
) -> None:
    control_plane = build_control_plane(settings)
    statements: list[str] = []
    event.listen(
        control_plane.engine.sync_engine,
        "before_cursor_execute",
        lambda _c, _cur, statement, *_: statements.append(statement),
    )
    counts = []
    for total in (1, 8):
        for index in range(total):
            await _create(admin, f"Team {total}-{index}")
        statements.clear()
        await control_plane.teams.page(50)
        counts.append(len(statements))
    await control_plane.redis.aclose()
    await control_plane.engine.dispose()
    assert counts[0] == counts[1]
