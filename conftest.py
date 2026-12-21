import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import clickhouse_connect
import docker
import pytest
from clickhouse_connect.driver.asyncclient import AsyncClient
from docker.errors import DockerException
from testcontainers.community.clickhouse import ClickHouseContainer

SCHEMA_DIR = Path(__file__).resolve().parent / "infra" / "clickhouse"
CLICKHOUSE_IMAGE = "clickhouse/clickhouse-server:26.8"
CLICKHOUSE_TEST_DATABASE = "tomato_test"
# An already-running, disposable ClickHouse (http://user:password@host:8123) runs the suite
# without Docker.
EXTERNAL_CLICKHOUSE_URL = os.environ.get("TOMATO_TEST_CLICKHOUSE_URL")


@pytest.fixture(autouse=True)
def _default_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apps built in tests keep structlog's defaults.

    The production setup caches loggers on first use, after which `capture_logs` in any later
    test sees nothing; the test outcome would depend on test order.
    """
    monkeypatch.setattr("tomato_gateway.main.configure_logging", lambda *_, **__: None)
    monkeypatch.setattr("tomato_control.main.configure_logging", lambda *_, **__: None)


def _docker_available() -> bool:
    try:
        docker.from_env().ping()
    except DockerException:
        return False
    return True


def schema_statements() -> list[str]:
    """The statements of every schema file, in file order, as the compose stack applies them."""
    statements: list[str] = []
    for path in sorted(SCHEMA_DIR.glob("*.sql")):
        lines = path.read_text(encoding="utf-8").splitlines()
        sql = "\n".join(line for line in lines if not line.lstrip().startswith("--"))
        statements += [statement for statement in sql.split(";") if statement.strip()]
    return statements


@pytest.fixture
def schema() -> list[str]:
    return schema_statements()


@pytest.fixture(scope="session")
def clickhouse_url() -> Iterator[str]:
    if EXTERNAL_CLICKHOUSE_URL:
        yield EXTERNAL_CLICKHOUSE_URL
        return
    if not _docker_available():
        pytest.skip("Docker is not available for integration tests")
    with ClickHouseContainer(CLICKHOUSE_IMAGE, username="tomato", password="tomato") as container:
        host = container.get_container_host_ip()
        yield f"http://tomato:tomato@{host}:{container.get_exposed_port(8123)}"


@pytest.fixture
async def clickhouse(clickhouse_url: str) -> AsyncIterator[AsyncClient]:
    """A client on a fresh database holding the schema from `infra/clickhouse`."""
    admin = await clickhouse_connect.get_async_client(dsn=clickhouse_url)
    await admin.command(f"DROP DATABASE IF EXISTS {CLICKHOUSE_TEST_DATABASE} SYNC")
    await admin.command(f"CREATE DATABASE {CLICKHOUSE_TEST_DATABASE}")
    await admin.close()
    client = await clickhouse_connect.get_async_client(
        dsn=clickhouse_url, database=CLICKHOUSE_TEST_DATABASE
    )
    for statement in schema_statements():
        await client.command(statement)
    yield client
    await client.close()
