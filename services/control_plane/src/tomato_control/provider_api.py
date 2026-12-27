"""Provider endpoints of the admin API: what is configured, and whether it answers."""

from decimal import Decimal
from typing import Literal

import httpx
from fastapi import APIRouter
from pydantic import BaseModel

from tomato_common.providers import ProviderCheck
from tomato_control.api import ControlPlaneDep
from tomato_control.providers import ProviderOverview

ProviderStatus = Literal["ready", "no_key", "paused", "failing", "disabled", "unknown"]


class ModelView(BaseModel):
    id: str
    model: str
    tier: str
    is_enabled: bool
    price_input_usd_per_mtok: Decimal
    price_output_usd_per_mtok: Decimal


class ProviderView(BaseModel):
    name: str
    # Host only: where calls go, which also tells a mock from the real provider.
    host: str
    status: ProviderStatus
    # None when the gateway, which holds the keys, did not answer.
    has_key: bool | None
    models: list[ModelView]


class ProviderList(BaseModel):
    providers: list[ProviderView]


def provider_status(overview: ProviderOverview) -> ProviderStatus:
    state = overview.state
    if not overview.provider.is_enabled:
        return "disabled"
    if state is None:
        return "unknown"
    if not state.has_key:
        return "no_key"
    if state.breaker != "closed":
        return "failing"
    return "paused" if state.is_cooling_down else "ready"


def _view(overview: ProviderOverview) -> ProviderView:
    return ProviderView(
        name=overview.provider.name,
        host=httpx.URL(overview.provider.base_url).host,
        status=provider_status(overview),
        has_key=overview.state.has_key if overview.state else None,
        models=[
            ModelView(
                id=deployment.id,
                model=deployment.model_id,
                tier=deployment.tier,
                is_enabled=deployment.is_enabled,
                price_input_usd_per_mtok=deployment.price_input_usd_per_mtok,
                price_output_usd_per_mtok=deployment.price_output_usd_per_mtok,
            )
            for deployment in overview.deployments
        ],
    )


def add_provider_routes(router: APIRouter) -> None:
    @router.get("/providers")
    async def list_providers(control_plane: ControlPlaneDep) -> ProviderList:
        return ProviderList(
            providers=[_view(overview) for overview in await control_plane.providers.overview()]
        )

    @router.post("/providers/{name}/check")
    async def check_provider(name: str, control_plane: ControlPlaneDep) -> ProviderCheck:
        return await control_plane.providers.check(name)
