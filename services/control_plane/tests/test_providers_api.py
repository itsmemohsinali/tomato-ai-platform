from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_control.main import create_app
from tomato_control.settings import ControlPlaneSettings

pytestmark = pytest.mark.integration

ADMIN_TOKEN = "p" * 40
AUTH = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
GATEWAY = "http://gateway.test"


@pytest.fixture
async def admin(
    settings: ControlPlaneSettings,
    engine: AsyncEngine,
    redis: Redis,
    seed_catalog: Callable[[], Awaitable[Any]],
) -> AsyncIterator[httpx.AsyncClient]:
    await seed_catalog()
    app = create_app(
        settings.model_copy(update={"admin_token": SecretStr(ADMIN_TOKEN), "gateway_url": GATEWAY})
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://control") as http:
            yield http


def _state(name: str, **fields: Any) -> dict[str, Any]:
    return {
        "name": name,
        "has_key": True,
        "breaker": "closed",
        "is_cooling_down": False,
        **fields,
    }


async def _statuses(admin: httpx.AsyncClient) -> dict[str, tuple[str, bool | None]]:
    response = await admin.get("/api/v1/providers", headers=AUTH)
    assert response.status_code == 200, response.text
    return {p["name"]: (p["status"], p["has_key"]) for p in response.json()["providers"]}


@respx.mock(assert_all_mocked=False)
async def test_providers_show_what_the_gateway_reports(
    admin: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(f"{GATEWAY}/internal/providers").respond(
        json={
            "providers": [
                _state("openai"),
                _state("anthropic", breaker="open"),
                _state("gemini", has_key=False),
            ]
        }
    )

    assert await _statuses(admin) == {
        "openai": ("ready", True),
        "anthropic": ("failing", True),
        "gemini": ("no_key", False),
    }


@respx.mock(assert_all_mocked=False)
async def test_providers_stay_listed_as_unknown_when_the_gateway_is_down(
    admin: httpx.AsyncClient, engine: AsyncEngine, respx_mock: respx.MockRouter
) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE providers SET is_enabled = false WHERE name = 'gemini'")
        )
    respx_mock.get(f"{GATEWAY}/internal/providers").mock(side_effect=httpx.ConnectError("down"))

    assert await _statuses(admin) == {
        "openai": ("unknown", None),
        "anthropic": ("unknown", None),
        "gemini": ("disabled", None),
    }


@respx.mock(assert_all_mocked=False)
async def test_check_passes_on_the_gateways_answer(
    admin: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    answer = {"is_live": False, "detail": "The provider refused the API key (HTTP 401)."}
    route = respx_mock.post(f"{GATEWAY}/internal/providers/openai/check").respond(json=answer)

    checked = await admin.post("/api/v1/providers/openai/check", headers=AUTH)
    unknown = await admin.post("/api/v1/providers/nobody/check", headers=AUTH)
    route.mock(side_effect=httpx.ConnectError("down"))
    down = await admin.post("/api/v1/providers/openai/check", headers=AUTH)

    assert checked.json() == answer
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "provider_not_found")
    assert (down.status_code, down.json()["error"]["code"]) == (503, "gateway_unavailable")


async def test_provider_endpoints_need_the_admin_token(admin: httpx.AsyncClient) -> None:
    assert (await admin.get("/api/v1/providers")).status_code == 401
    assert (await admin.post("/api/v1/providers/openai/check")).status_code == 401
