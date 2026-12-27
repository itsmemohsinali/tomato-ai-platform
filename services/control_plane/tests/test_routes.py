import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.api_keys import ApiKeyVerifier
from tomato_common.projection import (
    DEFAULT_ROUTE,
    CachePolicy,
    CatalogConfig,
    GuardrailPolicy,
    PiiMode,
    RoutePolicy,
    RoutingStrategy,
    TeamConfig,
    team_config_key,
)
from tomato_control.api import ControlPlane
from tomato_control.main import build_control_plane
from tomato_control.repositories import route_columns
from tomato_control.services import (
    InvalidRouteError,
    NewTeam,
    RouteNotFoundError,
    TeamNotFoundError,
)
from tomato_control.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

FASTEST = RoutePolicy(
    strategy=RoutingStrategy.FASTEST,
    candidates=("openai/gpt-4.1-mini", "anthropic/claude-haiku-5-5"),
    max_attempts=3,
)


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
async def team_id(control_plane: ControlPlane, signing_keys: tuple[str, str]) -> uuid.UUID:
    api_key = (
        await control_plane.teams.create_team_with_key(
            "test", NewTeam(name="Support", slug="support", key_name="default")
        )
    ).api_key
    claims = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane").verify(api_key)
    return uuid.UUID(claims.team_id)


async def _projected(redis: Redis, team_id: uuid.UUID) -> TeamConfig:
    return TeamConfig.model_validate_json(await redis.get(team_config_key(str(team_id))))


async def test_new_team_gets_a_default_route_with_default_policy(
    redis: Redis, team_id: uuid.UUID
) -> None:
    assert (await _projected(redis, team_id)).routes == {DEFAULT_ROUTE: RoutePolicy()}


async def test_set_route_is_projected_with_a_newer_version(
    control_plane: ControlPlane, redis: Redis, team_id: uuid.UUID
) -> None:
    before = await _projected(redis, team_id)

    await control_plane.teams.set_route("test", team_id, "refund-agent", FASTEST)

    after = await _projected(redis, team_id)
    assert after.routes == {DEFAULT_ROUTE: RoutePolicy(), "refund-agent": FASTEST}
    assert after.version > before.version


async def test_set_route_replaces_an_existing_route(
    control_plane: ControlPlane, redis: Redis, team_id: uuid.UUID
) -> None:
    best = RoutePolicy(strategy=RoutingStrategy.BEST_QUALITY)

    await control_plane.teams.set_route("test", team_id, DEFAULT_ROUTE, FASTEST)
    await control_plane.teams.set_route("test", team_id, DEFAULT_ROUTE, best)

    assert (await _projected(redis, team_id)).routes == {DEFAULT_ROUTE: best}


async def test_set_route_rejects_unknown_deployments(
    control_plane: ControlPlane, team_id: uuid.UUID
) -> None:
    with pytest.raises(InvalidRouteError, match="openai/nope"):
        await control_plane.teams.set_route(
            "test", team_id, "chat", RoutePolicy(candidates=("openai/nope",))
        )


@pytest.mark.parametrize("name", ["", "Chat", "-chat", "chat room", "x" * 65])
async def test_set_route_rejects_bad_names(
    control_plane: ControlPlane, team_id: uuid.UUID, name: str
) -> None:
    with pytest.raises(InvalidRouteError):
        await control_plane.teams.set_route("test", team_id, name, RoutePolicy())


async def test_set_route_for_unknown_team_fails(control_plane: ControlPlane) -> None:
    with pytest.raises(TeamNotFoundError):
        await control_plane.teams.set_route("test", uuid.uuid4(), "chat", RoutePolicy())


async def test_deleted_route_disappears_from_the_projection(
    control_plane: ControlPlane, redis: Redis, team_id: uuid.UUID
) -> None:
    await control_plane.teams.set_route("test", team_id, "chat", FASTEST)

    await control_plane.teams.delete_route("test", team_id, "chat")

    assert set((await _projected(redis, team_id)).routes) == {DEFAULT_ROUTE}


async def test_default_route_cannot_be_deleted(
    control_plane: ControlPlane, team_id: uuid.UUID
) -> None:
    with pytest.raises(InvalidRouteError):
        await control_plane.teams.delete_route("test", team_id, DEFAULT_ROUTE)


async def test_deleting_a_missing_route_fails(
    control_plane: ControlPlane, team_id: uuid.UUID
) -> None:
    with pytest.raises(RouteNotFoundError):
        await control_plane.teams.delete_route("test", team_id, "missing")


async def test_project_all_republishes_every_route(
    control_plane: ControlPlane, redis: Redis, team_id: uuid.UUID
) -> None:
    await control_plane.teams.set_route("test", team_id, "chat", FASTEST)
    await redis.flushdb()

    assert await control_plane.teams.publish_all() == 1

    assert (await _projected(redis, team_id)).routes["chat"] == FASTEST


async def _insert_route(engine: AsyncEngine, team_id: uuid.UUID, **overrides: object) -> None:
    values = {"team_id": team_id, "name": "raw", **route_columns(RoutePolicy()), **overrides}
    columns = ", ".join(values)
    placeholders = ", ".join(f":{name}" for name in values)
    async with engine.begin() as connection:
        await connection.execute(
            text(f"INSERT INTO route_policies ({columns}) VALUES ({placeholders})"),  # noqa: S608 - fixed column names
            values,
        )


async def test_database_rejects_timeouts_longer_than_the_deadline(
    engine: AsyncEngine, team_id: uuid.UUID
) -> None:
    with pytest.raises(IntegrityError, match="timeouts_fit_deadline"):
        await _insert_route(engine, team_id, ttft_timeout_ms=200_000)


@pytest.mark.parametrize("ttl_s", [59, 604_801])
async def test_database_rejects_a_cache_ttl_outside_one_minute_to_one_week(
    engine: AsyncEngine, team_id: uuid.UUID, ttl_s: int
) -> None:
    with pytest.raises(IntegrityError, match="cache_ttl_range"):
        await _insert_route(engine, team_id, cache_ttl_s=ttl_s)


@pytest.mark.parametrize("threshold", [0.79, 1.01])
async def test_database_rejects_a_cache_threshold_out_of_range(
    engine: AsyncEngine, team_id: uuid.UUID, threshold: float
) -> None:
    with pytest.raises(IntegrityError, match="cache_threshold_range"):
        await _insert_route(engine, team_id, cache_threshold=threshold)


async def test_route_cache_settings_are_stored_and_projected(
    control_plane: ControlPlane, redis: Redis, team_id: uuid.UUID
) -> None:
    before = await _projected(redis, team_id)
    creative = RoutePolicy(
        cache=CachePolicy(
            enabled=False,
            ttl_s=600,
            allow_high_temperature=True,
            semantic=False,
            threshold=0.97,
        )
    )

    await control_plane.teams.set_route("test", team_id, "creative", creative)

    after = await _projected(redis, team_id)
    assert after.routes["creative"].cache == creative.cache
    assert after.version > before.version


async def test_database_rejects_an_unknown_pii_mode(
    engine: AsyncEngine, team_id: uuid.UUID
) -> None:
    with pytest.raises(IntegrityError, match="pii_mode"):
        await _insert_route(engine, team_id, pii_mode="mask")


async def test_route_guardrail_settings_are_stored_and_projected(
    control_plane: ControlPlane, redis: Redis, team_id: uuid.UUID
) -> None:
    strict = RoutePolicy(guardrails=GuardrailPolicy(pii_mode=PiiMode.BLOCK, schema_repair=False))

    await control_plane.teams.set_route("test", team_id, "strict", strict)

    projected = await _projected(redis, team_id)
    assert projected.routes["strict"].guardrails == strict.guardrails
    assert projected.routes[DEFAULT_ROUTE].guardrails == GuardrailPolicy()
