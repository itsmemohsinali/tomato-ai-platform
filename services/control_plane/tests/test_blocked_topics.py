import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.api_keys import ApiKeyVerifier
from tomato_common.projection import (
    BudgetPolicy,
    CatalogConfig,
    RoutePolicy,
    TeamConfig,
    team_config_key,
)
from tomato_control.api import ControlPlane
from tomato_control.main import build_control_plane
from tomato_control.services import (
    MAX_BLOCKED_TOPICS,
    MAX_TOPIC_CHARS,
    InvalidTopicsError,
    NewTeam,
    TeamNotFoundError,
)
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
async def team(
    control_plane: ControlPlane, signing_keys: tuple[str, str]
) -> tuple[uuid.UUID, uuid.UUID]:
    """A team created with two blocked topics; returns (team id, key id)."""
    api_key = (
        await control_plane.teams.create_team_with_key(
            "test",
            NewTeam(
                name="Support",
                slug="support",
                key_name="default",
                blocked_topics=["Politics", " cricket ", "POLITICS"],
            ),
        )
    ).api_key
    claims = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane").verify(api_key)
    return uuid.UUID(claims.team_id), uuid.UUID(claims.key_id)


async def _projected(redis: Redis, team_id: uuid.UUID) -> TeamConfig:
    return TeamConfig.model_validate_json(await redis.get(team_config_key(str(team_id))))


async def test_new_team_projects_its_normalised_blocked_topics(
    redis: Redis, team: tuple[uuid.UUID, uuid.UUID]
) -> None:
    assert (await _projected(redis, team[0])).blocked_topics == ("cricket", "Politics")


async def test_other_config_changes_keep_the_blocked_topics(
    control_plane: ControlPlane, redis: Redis, team: tuple[uuid.UUID, uuid.UUID]
) -> None:
    team_id, key_id = team

    await control_plane.teams.set_route("test", team_id, "chat", RoutePolicy())
    await control_plane.teams.set_budget("test", team_id, BudgetPolicy(limit_micro_inr=1_000_000))
    await control_plane.teams.set_key_rpm("test", key_id, 5)

    assert (await _projected(redis, team_id)).blocked_topics == ("cricket", "Politics")


async def test_project_all_republishes_the_blocked_topics(
    control_plane: ControlPlane, redis: Redis, team: tuple[uuid.UUID, uuid.UUID]
) -> None:
    await redis.flushdb()

    await control_plane.teams.publish_all()

    assert (await _projected(redis, team[0])).blocked_topics == ("cricket", "Politics")


async def test_set_blocked_topics_replaces_then_clears_the_list(
    control_plane: ControlPlane, redis: Redis, team: tuple[uuid.UUID, uuid.UUID]
) -> None:
    team_id = team[0]
    before = await _projected(redis, team_id)

    await control_plane.teams.set_blocked_topics("test", team_id, ["Crypto trading", " gambling "])
    replaced = await _projected(redis, team_id)
    await control_plane.teams.set_blocked_topics("test", team_id, [])
    cleared = await _projected(redis, team_id)

    assert replaced.blocked_topics == ("Crypto trading", "gambling")
    assert cleared.blocked_topics == ()
    assert before.version < replaced.version < cleared.version


async def test_blocked_topics_of_an_unknown_team_are_rejected(
    control_plane: ControlPlane,
) -> None:
    with pytest.raises(TeamNotFoundError):
        await control_plane.teams.set_blocked_topics("test", uuid.uuid4(), ["politics"])


@pytest.mark.parametrize(
    "topics",
    [
        [f"topic {number}" for number in range(MAX_BLOCKED_TOPICS + 1)],
        ["x" * (MAX_TOPIC_CHARS + 1)],
    ],
    ids=["too_many", "too_long"],
)
async def test_blocked_topics_beyond_the_limits_are_rejected(
    control_plane: ControlPlane, team: tuple[uuid.UUID, uuid.UUID], topics: list[str]
) -> None:
    with pytest.raises(InvalidTopicsError):
        await control_plane.teams.set_blocked_topics("test", team[0], topics)
