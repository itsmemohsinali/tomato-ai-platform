"""Operator commands: `tomato-control <command>`."""

import argparse
import asyncio
import contextlib
import random
import signal
import sys
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import structlog
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from tomato_common.api_keys import (
    ApiKeySigner,
    generate_signing_keypair,
)
from tomato_common.logging import configure_logging
from tomato_common.money import inr_to_micro_inr
from tomato_common.projection import BudgetPolicy, RoutePolicy
from tomato_control.analytics import AnalyticsUnavailableError
from tomato_control.api import ControlPlane
from tomato_control.db import create_engine
from tomato_control.demo import DemoSeed, seed_demo
from tomato_control.eval_worker import EvalWorker, EvalWorkerSettings
from tomato_control.main import build_control_plane
from tomato_control.services import (
    CatalogSeed,
    InvalidRouteError,
    InvalidTopicsError,
    NewTeam,
    TeamExistsError,
    slug_of,
)
from tomato_control.settings import ControlPlaneSettings

type Command = Callable[[ControlPlane], Awaitable[str]]

# Audit actor of changes made from the command line.
CLI_ACTOR = "cli"

logger = structlog.get_logger(__name__)


async def _run(command: Command) -> None:
    control_plane = build_control_plane(ControlPlaneSettings())
    try:
        sys.stdout.write(await command(control_plane) + "\n")
    finally:
        await control_plane.providers.close()
        await control_plane.analytics.close()
        await control_plane.redis.aclose()
        await control_plane.engine.dispose()


def _seed_catalog(seed: CatalogSeed) -> Command:
    async def command(control_plane: ControlPlane) -> str:
        config = await control_plane.catalog.import_seed(seed)
        return f"Catalog published: {len(config.deployments)} deployments."

    return command


async def _project_all(control_plane: ControlPlane) -> str:
    """Re-publish every team and the catalog to Redis, e.g. after Redis data loss."""
    await control_plane.catalog.publish()
    team_count = await control_plane.teams.publish_all()
    return f"Published catalog and {team_count} teams."


def _set_route(team_id: uuid.UUID, name: str, policy: RoutePolicy) -> Command:
    async def command(control_plane: ControlPlane) -> str:
        await control_plane.teams.set_route(CLI_ACTOR, team_id, name, policy)
        return f"Route '{name}' saved and published."

    return command


def _delete_route(team_id: uuid.UUID, name: str) -> Command:
    async def command(control_plane: ControlPlane) -> str:
        await control_plane.teams.delete_route(CLI_ACTOR, team_id, name)
        return f"Route '{name}' deleted and published."

    return command


def _set_budget(team_id: uuid.UUID, policy: BudgetPolicy) -> Command:
    async def command(control_plane: ControlPlane) -> str:
        await control_plane.teams.set_budget(CLI_ACTOR, team_id, policy)
        return "Budget saved and published."

    return command


def _clear_budget(team_id: uuid.UUID) -> Command:
    async def command(control_plane: ControlPlane) -> str:
        await control_plane.teams.clear_budget(CLI_ACTOR, team_id)
        return "Budget removed and published."

    return command


def _set_key_rpm(key_id: uuid.UUID, rpm_limit: int | None) -> Command:
    async def command(control_plane: ControlPlane) -> str:
        await control_plane.teams.set_key_rpm(CLI_ACTOR, key_id, rpm_limit)
        limit = f"{rpm_limit} requests/min" if rpm_limit else "no limit"
        return f"API key limit set to {limit} and published."

    return command


def _set_blocked_topics(team_id: uuid.UUID, topics: list[str]) -> Command:
    async def command(control_plane: ControlPlane) -> str:
        await control_plane.teams.set_blocked_topics(CLI_ACTOR, team_id, topics)
        if not topics:
            return "Blocked topics cleared and published."
        return f"{len(topics)} blocked topics saved and published."

    return command


def _create_team(name: str, rpm: int | None, budget_inr: Decimal | None) -> Command:
    async def command(control_plane: ControlPlane) -> str:
        issued = await control_plane.teams.create_team_with_key(
            CLI_ACTOR,
            NewTeam(
                name=name,
                slug=slug_of(name),
                key_name="default",
                rpm_limit=rpm,
                budget_micro_inr=inr_to_micro_inr(budget_inr) if budget_inr is not None else None,
            ),
        )
        # The key is shown once and never stored: whoever runs this must keep it.
        return f"team_id={issued.team_id}\nkey_id={issued.key_id}\napi_key={issued.api_key}"

    return command


async def _delete_test_teams(control_plane: ControlPlane) -> str:
    """Traces go first: if the trace store is down nothing is deleted, and a rerun finds all."""
    team_ids = await control_plane.teams.test_team_ids()
    if team_ids:
        await control_plane.analytics.forget_teams(team_ids)
    count = await control_plane.teams.delete_teams(CLI_ACTOR, team_ids)
    return f"Deleted {count} test teams with their keys and traces."


def _seed_demo(file: Path) -> Command:
    seed = DemoSeed.model_validate_json(file.read_bytes())

    async def command(control_plane: ControlPlane) -> str:
        result = await seed_demo(
            control_plane,
            CLI_ACTOR,
            seed,
            file.parent,
            datetime.now(UTC),
            random.Random(),  # noqa: S311 - invented numbers, not security
        )
        return (
            f"Created {result.created} demo teams ({result.skipped} already there) "
            f"with {result.events} sample requests."
        )

    return command


async def _run_eval_worker() -> None:
    settings = EvalWorkerSettings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    engine = create_engine(settings.database_url)
    redis = Redis.from_url(
        settings.redis_state_url,
        # Reads block for up to `block_ms` by design; the timeout covers that plus a margin.
        socket_timeout=settings.eval_stream.block_ms / 1000 + settings.redis_timeout_s,
        socket_connect_timeout=settings.redis_timeout_s,
    )
    gateway = httpx.AsyncClient(
        base_url=settings.eval_gateway_url,
        timeout=settings.eval_call_timeout_s,
        limits=httpx.Limits(max_connections=settings.eval_concurrency),
        headers={"Content-Type": "application/json"},
    )
    worker = EvalWorker(
        redis,
        async_sessionmaker(engine, expire_on_commit=False),
        gateway,
        signer=ApiKeySigner(
            settings.jwt_private_key.get_secret_value(),
            key_id=settings.jwt_signing_key_id,
            issuer=settings.jwt_issuer,
        ),
        key_lifetime=timedelta(seconds=settings.eval_key_lifetime_s),
        consumer=settings.consumer_name,
        options=settings.eval_stream,
        concurrency=settings.eval_concurrency,
    )
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        # Windows event loops have no signal handlers; Ctrl+C still stops the process there.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal_number, worker.stop)
    logger.info("eval_worker_started", consumer=settings.consumer_name)
    try:
        await worker.run()
    finally:
        await gateway.aclose()
        await redis.aclose()
        await engine.dispose()


def _generate_signing_key() -> None:
    private_key, public_key = generate_signing_keypair()
    sys.stdout.write(
        f"TOMATO_JWT_PRIVATE_KEY={private_key}\n"
        f'TOMATO_JWT_PUBLIC_KEYS={{"<key-id>": "{public_key}"}}\n'
    )


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive whole number")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tomato-control")
    commands = parser.add_subparsers(dest="command", required=True)
    seed_parser = commands.add_parser("seed-catalog", help="Import providers, models and prices")
    seed_parser.add_argument("file", type=Path)
    commands.add_parser("project-all", help="Re-publish all config to Redis")
    create_team_parser = commands.add_parser("create-team", help="Create a team and its API key")
    create_team_parser.add_argument("--name", required=True)
    create_team_parser.add_argument("--rpm", type=_positive_int, help="Requests/min of the key")
    create_team_parser.add_argument("--budget-inr", type=Decimal, help="Monthly rupee budget")
    demo_parser = commands.add_parser("seed-demo", help="Create sample teams with sample traffic")
    demo_parser.add_argument("file", type=Path)
    commands.add_parser("delete-test-teams", help="Delete the teams the graders' hook created")
    commands.add_parser("generate-signing-key", help="Print a new Ed25519 key pair")
    commands.add_parser("eval-worker", help="Answer eval jobs through the gateway")

    set_route_parser = commands.add_parser("set-route", help="Create or replace a team route")
    set_route_parser.add_argument("team_id", type=uuid.UUID)
    set_route_parser.add_argument("name")
    set_route_parser.add_argument(
        "--policy",
        default="{}",
        help='RoutePolicy JSON, e.g. \'{"strategy": "fastest", "max_attempts": 3}\'',
    )
    delete_route_parser = commands.add_parser("delete-route", help="Delete a team route")
    delete_route_parser.add_argument("team_id", type=uuid.UUID)
    delete_route_parser.add_argument("name")

    set_budget_parser = commands.add_parser("set-budget", help="Set a team's monthly budget")
    set_budget_parser.add_argument("team_id", type=uuid.UUID)
    set_budget_parser.add_argument("--inr", type=Decimal, help="Rupee limit, e.g. 500 or 12.50")
    set_budget_parser.add_argument("--tokens", type=int, help="Token limit")
    set_budget_parser.add_argument(
        "--strict", action="store_true", help="Refuse requests whose full estimate does not fit"
    )
    clear_budget_parser = commands.add_parser("clear-budget", help="Remove a team's budget")
    clear_budget_parser.add_argument("team_id", type=uuid.UUID)

    key_rpm_parser = commands.add_parser("set-key-rpm", help="Set an API key's requests/min")
    key_rpm_parser.add_argument("key_id", type=uuid.UUID)
    limit = key_rpm_parser.add_mutually_exclusive_group(required=True)
    limit.add_argument("--rpm", type=_positive_int)
    limit.add_argument("--none", action="store_true", help="Remove the limit")

    topics_parser = commands.add_parser(
        "set-blocked-topics", help="Replace a team's blocked topics (none given clears them)"
    )
    topics_parser.add_argument("team_id", type=uuid.UUID)
    topics_parser.add_argument(
        "--topic", dest="topics", action="append", default=[], help="Repeat for each topic"
    )
    return parser


def _command(args: argparse.Namespace) -> Command:
    match args.command:
        case "seed-catalog":
            return _seed_catalog(CatalogSeed.model_validate_json(args.file.read_bytes()))
        case "project-all":
            return _project_all
        case "create-team":
            return _create_team(args.name, args.rpm, args.budget_inr)
        case "seed-demo":
            return _seed_demo(args.file)
        case "delete-test-teams":
            return _delete_test_teams
        case "set-route":
            return _set_route(args.team_id, args.name, RoutePolicy.model_validate_json(args.policy))
        case "delete-route":
            return _delete_route(args.team_id, args.name)
        case "set-budget":
            policy = BudgetPolicy(
                limit_micro_inr=inr_to_micro_inr(args.inr) if args.inr is not None else None,
                limit_tokens=args.tokens,
                strict=args.strict,
            )
            return _set_budget(args.team_id, policy)
        case "clear-budget":
            return _clear_budget(args.team_id)
        case "set-blocked-topics":
            return _set_blocked_topics(args.team_id, args.topics)
        case _:
            return _set_key_rpm(args.key_id, None if args.none else args.rpm)


def main() -> None:
    parser = _parser()
    args = parser.parse_args()
    configure_logging("INFO", json_output=False)
    if args.command == "generate-signing-key":
        _generate_signing_key()
        return
    if args.command == "eval-worker":
        asyncio.run(_run_eval_worker())
        return
    try:
        asyncio.run(_run(_command(args)))
    except (
        ValidationError,
        InvalidRouteError,
        InvalidTopicsError,
        TeamExistsError,
        LookupError,
        AnalyticsUnavailableError,
    ) as exc:
        parser.exit(2, f"error: {exc}\n")
