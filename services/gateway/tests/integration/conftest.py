import os
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import docker
import httpx
import pytest
from docker.errors import DockerException
from redis.asyncio import Redis
from testcontainers.community.redis import RedisContainer

from tomato_common.api_keys import (
    ApiKeyClaims,
    ApiKeySigner,
    generate_signing_keypair,
)
from tomato_common.money import TokenPrices
from tomato_common.projection import (
    CATALOG_KEY,
    CatalogConfig,
    DeploymentConfig,
    ProviderConfig,
    TeamConfig,
    team_config_key,
)
from tomato_gateway.main import create_app
from tomato_gateway.settings import GatewaySettings

ISSUER = "tomato-control-plane"
# Point at an already-running, disposable Redis to run the suite without Docker.
EXTERNAL_REDIS_URL = os.environ.get("TOMATO_TEST_REDIS_URL")
TEAM = TeamConfig(
    version=1,
    team_id="team-1",
    org_id="org-1",
    is_active=True,
)


def _docker_available() -> bool:
    try:
        docker.from_env().ping()
    except DockerException:
        return False
    return True


@pytest.fixture(autouse=True)
def _provider_calls_reach_respx(monkeypatch: pytest.MonkeyPatch) -> None:
    """respx only intercepts httpx's own transport; without this a test would call the internet.
    The real transport is covered by `test_provider_transport.py`."""
    monkeypatch.setattr(
        "tomato_gateway.providers.registry.AiohttpTransport", httpx.AsyncHTTPTransport
    )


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


@pytest.fixture(scope="session")
def signing_keys() -> tuple[str, str]:
    return generate_signing_keypair()


@pytest.fixture
def issue_key(signing_keys: tuple[str, str]) -> Callable[..., str]:
    signer = ApiKeySigner(signing_keys[0], key_id="k1", issuer=ISSUER)

    def issue(team_id: str = TEAM.team_id, key_id: str = "key-1") -> str:
        claims = ApiKeyClaims(key_id=key_id, org_id=TEAM.org_id, team_id=team_id)
        return signer.issue(claims, datetime.now(UTC), timedelta(days=1))

    return issue


@pytest.fixture
def catalog(make_deployment: Callable[..., DeploymentConfig]) -> CatalogConfig:
    return CatalogConfig(
        version=1,
        providers=(
            ProviderConfig(
                name="openai", adapter="openai_compatible", base_url="https://openai.test/v1"
            ),
            ProviderConfig(
                name="anthropic", adapter="anthropic", base_url="https://anthropic.test"
            ),
        ),
        deployments=(
            make_deployment(
                id="openai/gpt-4.1-mini",
                provider="openai",
                model_id="gpt-4.1-mini",
                context_window=128_000,
                prices=TokenPrices(input=1_000_000, output=1_000_000, cached_input=100_000),
            ),
            make_deployment(
                id="anthropic/claude-haiku-5-5",
                provider="anthropic",
                model_id="claude-haiku-5-5",
                prices=TokenPrices(input=5_000_000, output=5_000_000, cached_input=500_000),
            ),
        ),
    )


StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


@pytest.fixture
def start_gateway(
    redis: Redis, redis_url: str, signing_keys: tuple[str, str], catalog: CatalogConfig
) -> StartGateway:
    """Start a gateway app (a replica) with settings overrides; several may share one Redis."""

    @asynccontextmanager
    async def start(team: TeamConfig = TEAM, **overrides: Any) -> AsyncIterator[httpx.AsyncClient]:
        await redis.set(CATALOG_KEY, catalog.model_dump_json())
        await redis.set(team_config_key(team.team_id), team.model_dump_json())
        settings = GatewaySettings(
            redis_state_url=redis_url,
            jwt_issuer=ISSUER,
            jwt_public_keys={"k1": signing_keys[1]},
            provider_api_keys={"openai": "sk-openai", "anthropic": "sk-anthropic"},
            max_request_bytes=50_000,
            log_json=False,
            # The local stand-in Redis is single-threaded Python and accepts connections
            # slowly under a burst; the production timeout would make tests flaky.
            redis_timeout_s=2.0,
            **overrides,
        )
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as http:
                yield http

    return start


@pytest.fixture
async def client(start_gateway: StartGateway) -> AsyncIterator[httpx.AsyncClient]:
    async with start_gateway() as http:
        yield http
