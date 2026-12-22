"""In-process view of the config the control plane projects into Redis.

Reads are served from memory. Updates arrive pushed over Redis pub/sub carrying the full new
config, so there is no invalidate-then-reread race; a missed message only matters while the
subscription is down, and the cache is cleared on every reconnect.
"""

import asyncio
from collections import OrderedDict

import structlog
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato_common.projection import (
    CATALOG_KEY,
    CONFIG_CHANNEL,
    CatalogConfig,
    CatalogUpdate,
    ConfigUpdate,
    TeamConfig,
    team_config_key,
)

logger = structlog.get_logger(__name__)

RESUBSCRIBE_DELAY_S = 1.0


class ConfigStore:
    def __init__(self, redis: Redis, subscriber: Redis, max_cached_teams: int) -> None:
        self._redis = redis
        self._subscriber = subscriber
        self._max_cached_teams = max_cached_teams
        self._teams: OrderedDict[str, TeamConfig] = OrderedDict()
        self._catalog: CatalogConfig | None = None

    @property
    def catalog(self) -> CatalogConfig | None:
        return self._catalog

    async def load_catalog(self) -> None:
        raw = await self._redis.get(CATALOG_KEY)
        if raw is None:
            logger.warning("catalog_missing", key=CATALOG_KEY)
            return
        self._apply_catalog(CatalogConfig.model_validate_json(raw))

    async def get_team(self, team_id: str) -> TeamConfig | None:
        if team := self._teams.get(team_id):
            self._teams.move_to_end(team_id)
            return team
        raw = await self._redis.get(team_config_key(team_id))
        if raw is None:
            return None
        team = TeamConfig.model_validate_json(raw)
        self._remember_team(team)
        return team

    async def listen_for_updates(self) -> None:
        """Apply pushed config updates until cancelled; resubscribes after Redis failures."""
        while True:
            try:
                async with self._subscriber.pubsub() as pubsub:
                    await pubsub.subscribe(CONFIG_CHANNEL)
                    self._teams.clear()
                    await self.load_catalog()
                    async for message in pubsub.listen():
                        if message["type"] == "message":
                            self._apply_message(message["data"])
            except RedisError as exc:
                logger.warning("config_subscription_lost", error=str(exc))
                await asyncio.sleep(RESUBSCRIBE_DELAY_S)

    def _apply_message(self, data: bytes | str) -> None:
        try:
            update = ConfigUpdate.model_validate_json(data).update
        except ValidationError:
            logger.exception("config_update_invalid")
            return
        if isinstance(update, CatalogUpdate):
            self._apply_catalog(update.config)
        else:
            self._apply_team(update.config)

    def _apply_catalog(self, catalog: CatalogConfig) -> None:
        if self._catalog is None or catalog.version >= self._catalog.version:
            self._catalog = catalog

    def _apply_team(self, team: TeamConfig) -> None:
        # Only refresh teams already cached; others load lazily on first request.
        cached = self._teams.get(team.team_id)
        if cached is not None and team.version >= cached.version:
            self._teams[team.team_id] = team

    def _remember_team(self, team: TeamConfig) -> None:
        self._teams[team.team_id] = team
        if len(self._teams) > self._max_cached_teams:
            self._teams.popitem(last=False)
