import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.api_keys import ApiKeyClaims, ApiKeyVerifier
from tomato_common.projection import BudgetPolicy, CatalogConfig, TeamConfig, team_config_key
from tomato_control.api import ControlPlane
from tomato_control.main import build_control_plane
from tomato_control.services import ApiKeyNotFoundError, NewTeam, TeamNotFoundError
from tomato_control.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration


@pytest.fixture
async def control_plane(
    settings: ControlPlaneSettings,
    engine: AsyncEngine,
    redis: Redis,
    seed_catalog: Callable[[], Awaitable[CatalogConfig]],
) -> AsyncIterator[ControlPlane]:
    await seed_catalog()
    plane = build_control_plane(settings)
    yield plane
    await plane.redis.aclose()
    await plane.engine.dispose()


@pytest.fixture
def create_team(
    control_plane: ControlPlane, signing_keys: tuple[str, str]
) -> Callable[..., Awaitable[ApiKeyClaims]]:
    verifier = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane")

    async def create(slug: str = "support", **limits: Any) -> ApiKeyClaims:
        api_key = (
            await control_plane.teams.create_team_with_key(
                "test", NewTeam(name=slug.title(), slug=slug, key_name="default", **limits)
            )
        ).api_key
        return verifier.verify(api_key)

    return create


async def _projected(redis: Redis, team_id: str) -> TeamConfig:
    return TeamConfig.model_validate_json(await redis.get(team_config_key(team_id)))


async def test_hook_limits_are_projected_with_the_new_team(
    redis: Redis, create_team: Callable[..., Awaitable[ApiKeyClaims]]
) -> None:
    claims = await create_team(rpm_limit=2, budget_micro_inr=1_500_000)

    config = await _projected(redis, claims.team_id)

    assert config.key_rpm == {claims.key_id: 2}
    assert config.budget == BudgetPolicy(limit_micro_inr=1_500_000)


async def test_team_without_limits_projects_no_rpm_and_no_budget(
    redis: Redis, create_team: Callable[..., Awaitable[ApiKeyClaims]]
) -> None:
    claims = await create_team()

    config = await _projected(redis, claims.team_id)

    assert config.key_rpm == {}
    assert config.budget is None


async def test_set_budget_is_projected_with_a_newer_version(
    control_plane: ControlPlane,
    redis: Redis,
    create_team: Callable[..., Awaitable[ApiKeyClaims]],
) -> None:
    claims = await create_team(budget_micro_inr=1_000_000)
    before = await _projected(redis, claims.team_id)
    policy = BudgetPolicy(limit_micro_inr=5_000_000, limit_tokens=100_000, strict=True)

    await control_plane.teams.set_budget("test", uuid.UUID(claims.team_id), policy)

    after = await _projected(redis, claims.team_id)
    assert after.budget == policy
    assert after.version > before.version


async def test_clear_budget_removes_the_limit(
    control_plane: ControlPlane,
    redis: Redis,
    create_team: Callable[..., Awaitable[ApiKeyClaims]],
) -> None:
    claims = await create_team(budget_micro_inr=1_000_000)

    await control_plane.teams.clear_budget("test", uuid.UUID(claims.team_id))

    assert (await _projected(redis, claims.team_id)).budget is None


async def test_budget_of_an_unknown_team_is_rejected(control_plane: ControlPlane) -> None:
    with pytest.raises(TeamNotFoundError):
        await control_plane.teams.set_budget("test", uuid.uuid4(), BudgetPolicy(limit_tokens=1))


async def test_set_key_rpm_changes_and_removes_the_projected_limit(
    control_plane: ControlPlane,
    redis: Redis,
    create_team: Callable[..., Awaitable[ApiKeyClaims]],
) -> None:
    claims = await create_team(rpm_limit=2)
    key_id = uuid.UUID(claims.key_id)

    await control_plane.teams.set_key_rpm("test", key_id, 60)
    assert (await _projected(redis, claims.team_id)).key_rpm == {claims.key_id: 60}

    await control_plane.teams.set_key_rpm("test", key_id, None)
    assert (await _projected(redis, claims.team_id)).key_rpm == {}


async def test_rpm_of_an_unknown_key_is_rejected(control_plane: ControlPlane) -> None:
    with pytest.raises(ApiKeyNotFoundError):
        await control_plane.teams.set_key_rpm("test", uuid.uuid4(), 10)


async def test_revoked_keys_do_not_project_a_rate_limit(
    control_plane: ControlPlane,
    engine: AsyncEngine,
    redis: Redis,
    create_team: Callable[..., Awaitable[ApiKeyClaims]],
) -> None:
    claims = await create_team(rpm_limit=2)
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE api_keys SET revoked_at = now()"))

    await control_plane.teams.publish_all()

    assert (await _projected(redis, claims.team_id)).key_rpm == {}


async def test_publish_all_runs_the_same_number_of_queries_for_any_number_of_teams(
    control_plane: ControlPlane, create_team: Callable[..., Awaitable[ApiKeyClaims]]
) -> None:
    statements: list[str] = []

    def count(*args: Any) -> None:
        statements.append(args[2])

    event.listen(control_plane.engine.sync_engine, "before_cursor_execute", count)
    await create_team("one", rpm_limit=1, budget_micro_inr=1)
    statements.clear()
    await control_plane.teams.publish_all()
    with_one_team = len(statements)

    for slug in ("two", "three", "four"):
        await create_team(slug, rpm_limit=1, budget_micro_inr=1)
    statements.clear()
    await control_plane.teams.publish_all()

    assert len(statements) == with_one_team


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO budgets (team_id, period, strict) VALUES (:team, 'monthly', false)",
        "INSERT INTO budgets (team_id, period, limit_micro_inr, strict) "
        "VALUES (:team, 'monthly', -1, false)",
        "UPDATE api_keys SET rpm_limit = 0",
        "UPDATE route_policies SET max_output_tokens = 0",
    ],
)
async def test_database_rejects_invalid_limits(
    engine: AsyncEngine,
    create_team: Callable[..., Awaitable[ApiKeyClaims]],
    statement: str,
) -> None:
    claims = await create_team()

    with pytest.raises(IntegrityError):
        async with engine.begin() as connection:
            await connection.execute(text(statement), {"team": claims.team_id})
