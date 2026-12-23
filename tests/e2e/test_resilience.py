"""M2 "done when" checks against the running stack (compose + test overlay, two gateways).

Run:  TOMATO_E2E_BASE_URL=http://localhost TOMATO_E2E_MOCK_URL=http://localhost:8100 \
      uv run pytest tests/e2e
"""

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

BASE_URL = os.environ.get("TOMATO_E2E_BASE_URL")
MOCK_URL = os.environ.get("TOMATO_E2E_MOCK_URL")
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "Where is order 4521?"}]}
# These checks count provider calls; a cached answer would skip the provider.
NO_CACHE = {"X-Tomato-Cache-Control": "no-cache"}
# Matches TOMATO_BREAKER__COOLDOWN_MS in the test overlay, plus headroom.
BREAKER_COOLDOWN_S = 2.5

pytestmark = pytest.mark.skipif(
    not (BASE_URL and MOCK_URL), reason="set TOMATO_E2E_BASE_URL and TOMATO_E2E_MOCK_URL"
)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=str(BASE_URL), timeout=30) as client:
        yield client


@pytest.fixture
async def mock() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=str(MOCK_URL), timeout=10) as client:
        await client.delete("/_program")
        yield client
        await client.delete("/_program")


@pytest.fixture
async def headers(http: httpx.AsyncClient) -> dict[str, str]:
    response = await http.post("/api/eval/team", json={})
    return {"Authorization": f"Bearer {response.json()['api_key']}"}


async def _providers(http: httpx.AsyncClient) -> list[str]:
    providers: list[str] = (await http.get("/api/eval/providers")).json()["providers"]
    return providers


async def _chat(http: httpx.AsyncClient, headers: dict[str, str], **extra: Any) -> httpx.Response:
    chaos = extra.pop("chaos", None)
    request_headers = {**headers, **NO_CACHE, **({"X-Tomato-Chaos": chaos} if chaos else {})}
    return await http.post("/v1/chat/completions", json={**CHAT, **extra}, headers=request_headers)


@pytest.mark.parametrize("stream", [False, True], ids=["non-stream", "stream"])
async def test_chaos_on_each_provider_still_returns_200(
    http: httpx.AsyncClient, mock: httpx.AsyncClient, headers: dict[str, str], stream: bool
) -> None:
    for provider in await _providers(http):
        response = await _chat(http, headers, stream=stream, chaos=f"fail-provider={provider}")

        assert response.status_code == 200, provider
        assert response.headers["x-tomato-provider"] != provider


async def test_chaos_on_every_provider_returns_503(
    http: httpx.AsyncClient, mock: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    providers = ",".join(await _providers(http))

    response = await _chat(http, headers, chaos=f"fail-provider={providers}")

    assert response.status_code == 503


async def test_breaker_trips_across_replicas_and_half_open_probes_recover_it(
    http: httpx.AsyncClient, mock: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    cheapest = (await _chat(http, headers)).headers["x-tomato-provider"]
    await mock.post("/_program", json={"provider": cheapest, "mode": "status", "value": 503})

    # Caddy spreads these over both gateway replicas; all must be served by a fallback.
    for _ in range(4):
        response = await _chat(http, headers)
        assert response.status_code == 200
        assert response.headers["x-tomato-provider"] != cheapest
    calls_when_open = (await mock.get("/_calls")).json()[cheapest]
    for _ in range(6):
        assert (await _chat(http, headers)).status_code == 200
    assert (await mock.get("/_calls")).json()[cheapest] == calls_when_open

    await mock.delete("/_program")
    await asyncio.sleep(BREAKER_COOLDOWN_S)
    served_by = [(await _chat(http, headers)).headers["x-tomato-provider"] for _ in range(6)]
    assert served_by[-1] == cheapest
