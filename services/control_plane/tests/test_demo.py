"""Demo seed and test-team cleanup, through the real trace pipeline."""

import random
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from clickhouse_connect.driver.asyncclient import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.projection import team_config_key
from tomato_common.streams import ConsumerOptions
from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, TraceEvent
from tomato_control.analytics import AnalyticsUnavailableError
from tomato_control.api import ControlPlane
from tomato_control.cli import _delete_test_teams
from tomato_control.demo import DemoSeed, seed_demo
from tomato_control.main import build_control_plane
from tomato_control.services import TEST_HOOK_ACTOR, NewTeam
from tomato_control.settings import ControlPlaneSettings
from tomato_workers.traces import TraceWriter

pytestmark = pytest.mark.integration

SEED_FILE = Path(__file__).resolve().parents[3] / "infra" / "seed" / "demo" / "teams.json"
SEED = DemoSeed.model_validate_json(SEED_FILE.read_bytes())
NOW = datetime(2026, 12, 27, 9, 30, tzinfo=UTC)


@pytest.fixture
async def plane(
    settings: ControlPlaneSettings,
    engine: AsyncEngine,
    redis: Redis,
    clickhouse: AsyncClient,
    seed_catalog: Callable[[], Awaitable[Any]],
) -> AsyncIterator[ControlPlane]:
    async def connect() -> AsyncClient:
        return clickhouse

    await seed_catalog()
    control_plane = build_control_plane(settings, connect)
    yield control_plane
    await control_plane.redis.aclose()
    await control_plane.engine.dispose()


async def _seed(plane: ControlPlane, seed: DemoSeed = SEED) -> Any:
    return await seed_demo(plane, "cli", seed, SEED_FILE.parent, NOW, random.Random(7))


async def _events(redis: Redis) -> list[TraceEvent]:
    return [
        TraceEvent.decode(fields[TRACE_FIELD.encode()])
        for _, fields in await redis.xrange(TRACE_STREAM)
    ]


async def _hook_team(plane: ControlPlane, name: str) -> Any:
    return await plane.teams.create_team_with_key(
        TEST_HOOK_ACTOR, NewTeam(name=name, slug=name.lower(), key_name="eval")
    )


async def test_demo_seed_creates_every_team_once(plane: ControlPlane, redis: Redis) -> None:
    first = await _seed(plane)
    again = await _seed(plane)

    names = [team.name for team in await plane.teams.names(100)]
    assert sorted(names) == sorted(team.name for team in SEED.teams)
    assert (first.created, first.skipped) == (len(SEED.teams), 0)
    assert (again.created, again.skipped, again.events) == (0, len(SEED.teams), 0)
    assert await redis.xlen(TRACE_STREAM) == first.events


async def test_demo_traffic_is_plausible_and_never_in_the_future(
    plane: ControlPlane, redis: Redis
) -> None:
    await _seed(plane, DemoSeed(teams=SEED.teams[:2]))
    events = await _events(redis)

    assert max(event.ts for event in events) <= NOW
    assert min(event.ts for event in events) < NOW - timedelta(days=28)
    served = [event for event in events if event.served_model]
    assert all(event.cost_micro_inr > 0 and event.attempts for event in served)
    failed = [event for event in events if event.status_code >= 400]
    assert 0 < len(failed) < len(events) * 0.05
    assert all(event.cost_micro_inr == 0 for event in failed)


async def test_deleting_test_teams_removes_only_them_and_their_traces(
    plane: ControlPlane, redis: Redis, clickhouse: AsyncClient, engine: AsyncEngine
) -> None:
    await _seed(plane, DemoSeed(teams=SEED.teams[1:2]))
    [kept] = await plane.teams.names(10)
    hooked = await _hook_team(plane, "Eval-1")
    # A real team with a similar name must survive: only the audit log decides.
    lookalike = await plane.teams.create_team_with_key(
        "admin", NewTeam(name="Eval Research", slug="eval-research", key_name="default")
    )
    event = (await _events(redis))[0]
    for team_id in (hooked.team_id, kept.id):
        copy = event.model_copy(update={"team_id": str(team_id), "trace_id": f"t-{team_id}"})
        await redis.xadd(TRACE_STREAM, {TRACE_FIELD: copy.encode()})
    writer = TraceWriter(
        redis,
        clickhouse,
        consumer="writer-1",
        options=ConsumerOptions(block_ms=10, batch_size=5_000),
    )
    await writer.create_group()
    while await writer.process_next_batch():
        pass

    message = await _delete_test_teams(plane)

    assert message.startswith("Deleted 1 test teams")
    assert {team.id for team in await plane.teams.names(10)} == {kept.id, lookalike.team_id}
    assert await redis.get(team_config_key(str(hooked.team_id))) is None
    for table in ("traces", "traces_minute"):
        rows = await clickhouse.query(f"SELECT DISTINCT team_id FROM {table}")  # noqa: S608
        assert rows.result_rows == [(str(kept.id),)]
    async with engine.connect() as connection:
        actions = await connection.execute(
            text("SELECT action FROM audit_log WHERE target_id = :id ORDER BY id"),
            {"id": str(hooked.team_id)},
        )
        assert [action for (action,) in actions] == ["team.create", "team.delete"]


async def test_a_team_with_eval_runs_can_be_deleted(plane: ControlPlane) -> None:
    await _seed(plane, DemoSeed(teams=[team for team in SEED.teams if team.eval]))
    [team] = await plane.teams.names(10)
    assert await plane.evals.list_runs(team.id, 5)

    assert await plane.teams.delete_teams("cli", [team.id]) == 1
    assert await plane.teams.names(10) == []


async def test_nothing_is_deleted_while_the_trace_store_is_unreachable(
    settings: ControlPlaneSettings, engine: AsyncEngine, redis: Redis
) -> None:
    plane = build_control_plane(settings)
    await _hook_team(plane, "Eval-1")

    with pytest.raises(AnalyticsUnavailableError):
        await _delete_test_teams(plane)

    assert len(await plane.teams.names(10)) == 1
    await plane.redis.aclose()
    await plane.engine.dispose()
