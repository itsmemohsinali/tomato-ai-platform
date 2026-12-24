import os
from collections.abc import AsyncIterator, Iterator

import docker
import pytest
from docker.errors import DockerException
from redis.asyncio import Redis
from testcontainers.community.redis import RedisContainer

# Point at an already-running, disposable Redis to run the suite without Docker. ClickHouse
# fixtures live in the root conftest.
EXTERNAL_REDIS_URL = os.environ.get("TOMATO_TEST_REDIS_URL")


def _docker_available() -> bool:
    try:
        docker.from_env().ping()
    except DockerException:
        return False
    return True


@pytest.fixture(scope="session")
def redis_url() -> Iterator[str]:
    if EXTERNAL_REDIS_URL:
        yield EXTERNAL_REDIS_URL
        return
    if not _docker_available():
        pytest.skip("Docker is not available for integration tests")
    with RedisContainer("redis:8") as container:
        host = container.get_container_host_ip()
        yield f"redis://{host}:{container.get_exposed_port(6379)}/0"


@pytest.fixture
async def redis(redis_url: str) -> AsyncIterator[Redis]:
    client = Redis.from_url(redis_url)
    await client.flushdb()
    yield client
    await client.aclose()
