from collections.abc import Awaitable, Callable

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.api_keys import ApiKeyVerifier
from tomato_common.projection import (
    CATALOG_KEY,
    DEFAULT_ROUTE,
    CatalogConfig,
    RoutePolicy,
    TeamConfig,
    team_config_key,
)
from tomato_control.main import create_app
from tomato_control.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

SeedCatalog = Callable[[], Awaitable[CatalogConfig]]


async def test_eval_team_returns_a_verifiable_key_and_projects_the_team(
    client: httpx.AsyncClient, redis: Redis, signing_keys: tuple[str, str]
) -> None:
    response = await client.post("/api/eval/team", json={})

    assert response.status_code == 201
    assert set(response.json()) == {"api_key"}
    claims = ApiKeyVerifier({"k1": signing_keys[1]}, "tomato-control-plane").verify(
        response.json()["api_key"]
    )
    projected = TeamConfig.model_validate_json(await redis.get(team_config_key(claims.team_id)))
    assert projected.is_active
    assert projected.routes == {DEFAULT_ROUTE: RoutePolicy()}


async def test_eval_team_accepts_an_empty_body(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/eval/team")

    assert response.status_code == 201


async def test_eval_team_stores_limits_and_normalised_topics(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    response = await client.post(
        "/api/eval/team",
        json={
            "rpm": 2,
            "budget_inr": "1.5",
            "blocked_topics": [" Politics ", "politics", "Cricket"],
        },
    )

    assert response.status_code == 201
    async with engine.connect() as connection:
        rpm = await connection.scalar(text("SELECT rpm_limit FROM api_keys"))
        budget = await connection.scalar(text("SELECT limit_micro_inr FROM budgets"))
        topics = (await connection.scalars(text("SELECT topic FROM blocked_topics"))).all()
        last4 = await connection.scalar(text("SELECT last4 FROM api_keys"))
    assert rpm == 2
    assert budget == 1_500_000
    assert sorted(topics) == ["Cricket", "Politics"]
    assert response.json()["api_key"].endswith(last4)


@pytest.mark.parametrize(
    "body",
    [{"rpm": 0}, {"budget_inr": "-1"}, {"blocked_topics": ["   "]}, {"blocked_topics": "politics"}],
)
async def test_invalid_eval_team_requests_are_rejected(
    client: httpx.AsyncClient, body: dict[str, object]
) -> None:
    response = await client.post("/api/eval/team", json=body)

    assert response.status_code == 422


async def test_providers_lists_routable_provider_names(
    client: httpx.AsyncClient, seed_catalog: SeedCatalog, engine: AsyncEngine
) -> None:
    await seed_catalog()
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE deployments SET is_enabled = false WHERE provider_name = 'gemini'")
        )

    response = await client.get("/api/eval/providers")

    assert response.json() == {"providers": ["anthropic", "openai"]}


async def test_seeded_catalog_is_projected_with_micro_inr_prices(
    seed_catalog: SeedCatalog, redis: Redis
) -> None:
    await seed_catalog()

    catalog = CatalogConfig.model_validate_json(await redis.get(CATALOG_KEY))

    mini = next(d for d in catalog.deployments if d.id == "openai/gpt-4.1-mini")
    assert mini.prices.input == 35_200_000
    assert mini.prices.output == 140_800_000
    assert {p.name for p in catalog.providers} == {"openai", "anthropic", "gemini"}


async def test_reimporting_the_seed_is_idempotent(
    seed_catalog: SeedCatalog, engine: AsyncEngine
) -> None:
    await seed_catalog()
    await seed_catalog()

    async with engine.connect() as connection:
        deployment_count = await connection.scalar(text("SELECT count(*) FROM deployments"))
    assert deployment_count == 8


async def test_test_hooks_do_not_exist_when_disabled(
    settings: ControlPlaneSettings, engine: AsyncEngine, redis: Redis
) -> None:
    app = create_app(settings.model_copy(update={"test_hooks_enabled": False}))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://control") as http:
            response = await http.post("/api/eval/team", json={})

    assert response.status_code == 404


async def test_responses_carry_security_headers(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/healthz")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


async def test_readiness_checks_database_and_redis(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/readyz")

    assert response.status_code == 200
