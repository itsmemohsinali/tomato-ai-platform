import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import docker
import httpx
import pytest
from alembic import command
from alembic.config import Config
from docker.errors import DockerException
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from tomato_common.api_keys import generate_signing_keypair
from tomato_common.projection import CatalogConfig
from tomato_control.main import build_control_plane, create_app
from tomato_control.services import CatalogSeed
from tomato_control.settings import ControlPlaneSettings

SERVICE_DIR = Path(__file__).resolve().parents[1]
SEED_CATALOG = SERVICE_DIR.parents[1] / "infra" / "seed" / "catalog.json"
ALL_TABLES = (
    "eval_results, eval_variants, eval_runs, dataset_items, datasets, "
    "audit_log, prompt_labels, prompt_versions, prompts, fx_rates, deployments, providers, "
    "blocked_topics, budgets, route_policies, api_keys, teams, organizations"
)
# Point both at already-running, disposable stores to run the suite without Docker.
EXTERNAL_DATABASE_URL = os.environ.get("TOMATO_TEST_DATABASE_URL")
EXTERNAL_REDIS_URL = os.environ.get("TOMATO_TEST_REDIS_URL")


def _docker_available() -> bool:
    try:
        docker.from_env().ping()
    except DockerException:
        return False
    return True


def _migrate(database_url: str) -> None:
    alembic_config = Config(str(SERVICE_DIR / "alembic.ini"))
    alembic_config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(alembic_config, "head")


@pytest.fixture(scope="session")
def containers() -> Iterator[tuple[str, str]]:
    if EXTERNAL_DATABASE_URL and EXTERNAL_REDIS_URL:
        _migrate(EXTERNAL_DATABASE_URL)
        yield EXTERNAL_DATABASE_URL, EXTERNAL_REDIS_URL
        return
    if not _docker_available():
        pytest.skip("Docker is not available for integration tests")
    with (
        PostgresContainer("postgres:17", driver="asyncpg") as postgres,
        RedisContainer("redis:8") as redis,
    ):
        database_url = postgres.get_connection_url()
        _migrate(database_url)
        host = redis.get_container_host_ip()
        yield database_url, f"redis://{host}:{redis.get_exposed_port(6379)}/0"


@pytest.fixture(scope="session")
def signing_keys() -> tuple[str, str]:
    return generate_signing_keypair()


@pytest.fixture
async def engine(containers: tuple[str, str]) -> AsyncIterator[AsyncEngine]:
    database_engine = create_async_engine(containers[0])
    async with database_engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {ALL_TABLES} CASCADE"))
    yield database_engine
    await database_engine.dispose()


@pytest.fixture
async def redis(containers: tuple[str, str]) -> AsyncIterator[Redis]:
    client = Redis.from_url(containers[1])
    await client.flushdb()
    yield client
    await client.aclose()


@pytest.fixture
def settings(containers: tuple[str, str], signing_keys: tuple[str, str]) -> ControlPlaneSettings:
    return ControlPlaneSettings(
        database_url=containers[0],
        redis_state_url=containers[1],
        jwt_signing_key_id="k1",
        jwt_private_key=signing_keys[0],
        test_hooks_enabled=True,
        log_json=False,
    )


@pytest.fixture
async def client(
    settings: ControlPlaneSettings, engine: AsyncEngine, redis: Redis
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://control") as http:
            yield http


@pytest.fixture
def seed_catalog(
    settings: ControlPlaneSettings, engine: AsyncEngine
) -> Callable[[], Awaitable[CatalogConfig]]:
    async def seed() -> CatalogConfig:
        control_plane = build_control_plane(settings)
        try:
            seed = CatalogSeed.model_validate_json(SEED_CATALOG.read_bytes())
            return await control_plane.catalog.import_seed(seed)
        finally:
            await control_plane.redis.aclose()
            await control_plane.engine.dispose()

    return seed
