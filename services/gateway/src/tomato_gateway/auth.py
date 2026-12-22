from dataclasses import dataclass

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato_common.api_keys import ApiKeyClaims, ApiKeyVerificationError, ApiKeyVerifier
from tomato_common.projection import TeamConfig, revoked_api_key_key
from tomato_gateway.config_store import ConfigStore
from tomato_gateway.errors import ApiKeyRevokedError, InvalidApiKeyError

BEARER_PREFIX = "bearer "

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Caller:
    claims: ApiKeyClaims
    team: TeamConfig


class Authenticator:
    """Stateless JWT check and the team's config from memory.

    Revocation needs Redis. Chat completions check it inside their admission script (no
    extra round trip); other endpoints call `ensure_not_revoked`.
    """

    def __init__(self, verifier: ApiKeyVerifier, redis: Redis, config_store: ConfigStore) -> None:
        self._verifier = verifier
        self._redis = redis
        self._config_store = config_store

    async def authenticate(self, authorization: str | None) -> Caller:
        if not authorization or not authorization.lower().startswith(BEARER_PREFIX):
            raise InvalidApiKeyError("Missing API key. Send 'Authorization: Bearer <key>'.")
        api_key = authorization[len(BEARER_PREFIX) :].strip()
        try:
            claims = self._verifier.verify(api_key)
        except ApiKeyVerificationError as exc:
            raise InvalidApiKeyError(str(exc)) from exc

        team = await self._config_store.get_team(claims.team_id)
        if team is None or not team.is_active:
            raise InvalidApiKeyError("The team for this API key is not active.")
        return Caller(claims=claims, team=team)

    async def ensure_not_revoked(self, claims: ApiKeyClaims) -> None:
        # Fails open: the signature is already verified, and a short redis-state outage must
        # not take down every team (01_ARCHITECTURE.md, failure modes). Each skip is logged.
        try:
            is_revoked = await self._redis.exists(
                revoked_api_key_key(claims.team_id, claims.key_id)
            )
        except RedisError as exc:
            logger.warning("revocation_check_skipped", team_id=claims.team_id, error=str(exc))
            return
        if is_revoked:
            raise ApiKeyRevokedError("This API key has been revoked.")
