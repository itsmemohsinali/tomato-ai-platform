import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import docker
import pytest
from alembic import command
from alembic.config import Config
from docker.errors import DockerException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from testcontainers.community.postgres import PostgresContainer

from tomato_refund_agent.models import AgentSession
from tomato_refund_agent.seed import seed
from tomato_refund_agent.tools import OrderTools

APP_DIR = Path(__file__).resolve().parents[1]
ALL_TABLES = "agent_messages, escalations, agent_sessions, refunds, order_items, orders, customers"
# Point at an already-running, disposable database to run the suite without Docker.
EXTERNAL_DATABASE_URL = os.environ.get("TOMATO_TEST_ORDERS_DATABASE_URL")
# Every test sees the seed as of this moment, so the 48-hour cases never drift.
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def _docker_available() -> bool:
    try:
        docker.from_env().ping()
    except DockerException:
        return False
    return True


def _migrate(database_url: str) -> None:
    alembic_config = Config(str(APP_DIR / "alembic.ini"))
    alembic_config.set_main_option("script_location", str(APP_DIR / "migrations"))
    alembic_config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(alembic_config, "head")


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    if EXTERNAL_DATABASE_URL:
        _migrate(EXTERNAL_DATABASE_URL)
        yield EXTERNAL_DATABASE_URL
        return
    if not _docker_available():
        pytest.skip("Docker is not available for integration tests")
    with PostgresContainer("postgres:17", driver="asyncpg") as postgres:
        url = postgres.get_connection_url()
        _migrate(url)
        yield url


@pytest.fixture
async def sessions(database_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(database_url, pool_size=10)
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {ALL_TABLES} CASCADE"))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    await seed(factory, now=NOW)
    yield factory
    await engine.dispose()


@pytest.fixture
def clock() -> Callable[[], datetime]:
    return lambda: NOW


@pytest.fixture
def tools_for(
    sessions: async_sessionmaker[AsyncSession], clock: Callable[[], datetime]
) -> Callable[[str], Awaitable[OrderTools]]:
    async def make(customer_id: str) -> OrderTools:
        session_id = uuid.uuid4()
        async with sessions() as session, session.begin():
            session.add(AgentSession(id=session_id, customer_id=customer_id))
        return OrderTools(sessions, customer_id=customer_id, session_id=session_id, clock=clock)

    return make
