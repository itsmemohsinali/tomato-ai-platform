"""The AI providers screen: the catalog from Postgres joined with what the gateway reports."""

from collections import defaultdict
from dataclasses import dataclass

import httpx
import structlog
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.providers import ProviderCheck, ProviderState, ProviderStates
from tomato_control.models import Deployment, Provider
from tomato_control.repositories import CatalogRepository

logger = structlog.get_logger(__name__)


class ProviderNotFoundError(LookupError):
    pass


class GatewayUnavailableError(Exception):
    """No gateway is configured, or it did not answer."""


@dataclass(frozen=True, slots=True)
class ProviderOverview:
    provider: Provider
    deployments: list[Deployment]
    # None when the gateway did not answer or does not serve this provider.
    state: ProviderState | None


class ProviderService:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], gateway: httpx.AsyncClient | None
    ) -> None:
        self._sessions = sessions
        self._gateway = gateway

    async def overview(self) -> list[ProviderOverview]:
        """Every provider, disabled ones included; without a gateway the states are unknown."""
        async with self._sessions() as session:
            catalog = CatalogRepository(session)
            providers = await catalog.all_providers()
            deployments = await catalog.all_deployments()
        models: dict[str, list[Deployment]] = defaultdict(list)
        for deployment in deployments:
            models[deployment.provider_name].append(deployment)
        states = await self._states()
        return [ProviderOverview(p, models[p.name], states.get(p.name)) for p in providers]

    async def check(self, name: str) -> ProviderCheck:
        async with self._sessions() as session:
            if name not in {p.name for p in await CatalogRepository(session).all_providers()}:
                raise ProviderNotFoundError(f"Provider '{name}' does not exist.")
        response = await self._call("POST", f"/internal/providers/{name}/check")
        return ProviderCheck.model_validate_json(response.content)

    async def close(self) -> None:
        if self._gateway is not None:
            await self._gateway.aclose()

    async def _states(self) -> dict[str, ProviderState]:
        try:
            response = await self._call("GET", "/internal/providers")
            states = ProviderStates.model_validate_json(response.content)
        except (GatewayUnavailableError, ValidationError) as exc:
            logger.warning("provider_states_unavailable", error=str(exc))
            return {}
        return {state.name: state for state in states.providers}

    async def _call(self, method: str, path: str) -> httpx.Response:
        if self._gateway is None:
            raise GatewayUnavailableError("No gateway is configured.")
        try:
            response = await self._gateway.request(method, path)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise GatewayUnavailableError("The gateway did not answer.") from exc
        return response
