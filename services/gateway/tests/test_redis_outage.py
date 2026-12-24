"""redis-state outage behaviour: known teams keep working, everything else gets a clean 503."""

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from tomato_common.api_keys import (
    ApiKeyClaims,
    ApiKeySigner,
    ApiKeyVerifier,
    generate_signing_keypair,
)
from tomato_common.projection import TeamConfig
from tomato_gateway.auth import Authenticator
from tomato_gateway.config_store import ConfigStore
from tomato_gateway.errors import register_error_handlers

ISSUER = "tomato-control-plane"
TEAM = TeamConfig(
    version=1,
    team_id="team-1",
    org_id="org-1",
    is_active=True,
)


class DownRedis:
    async def exists(self, *_: Any) -> int:
        raise RedisConnectionError("connection refused")


class CachedTeams:
    def __init__(self, team: TeamConfig | None) -> None:
        self._team = team

    async def get_team(self, _: str) -> TeamConfig | None:
        if self._team is None:
            raise RedisConnectionError("connection refused")
        return self._team


def _authenticator(team: TeamConfig | None) -> tuple[Authenticator, str]:
    private_key, public_key = generate_signing_keypair()
    key = ApiKeySigner(private_key, "k1", ISSUER).issue(
        ApiKeyClaims(key_id="key-1", org_id="org-1", team_id="team-1"),
        issued_at=datetime.now(UTC),
        lifetime=timedelta(days=1),
    )
    authenticator = Authenticator(
        ApiKeyVerifier({"k1": public_key}, ISSUER),
        cast(Redis, DownRedis()),
        cast(ConfigStore, CachedTeams(team)),
    )
    return authenticator, key


async def test_known_team_is_served_when_revocation_check_cannot_reach_redis() -> None:
    authenticator, key = _authenticator(TEAM)

    caller = await authenticator.authenticate(f"Bearer {key}")

    assert caller.team == TEAM


async def test_signature_is_still_enforced_during_redis_outage() -> None:
    authenticator, key = _authenticator(TEAM)

    with pytest.raises(Exception, match="API key"):
        await authenticator.authenticate(f"Bearer {key[:-4]}AAAA")


async def test_redis_failure_becomes_503_with_retry_after() -> None:
    authenticator, key = _authenticator(None)
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/probe")
    async def probe() -> None:
        await authenticator.authenticate(f"Bearer {key}")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/probe")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"
    assert response.json()["error"]["code"] == "state_store_unavailable"
