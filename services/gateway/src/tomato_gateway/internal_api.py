"""Provider status for the control plane.

Caddy routes only `/v1/*` here, so `/internal/*` is reachable from the private network alone.
It never returns a provider key, only whether one is set.
"""

from fastapi import APIRouter, HTTPException

from tomato_common.providers import ProviderCheck, ProviderState, ProviderStates
from tomato_gateway.api import GatewayDep
from tomato_gateway.providers.base import ErrorClass, ProviderError

internal_router = APIRouter(prefix="/internal")


@internal_router.get("/providers")
async def provider_states(gateway: GatewayDep) -> ProviderStates:
    names = [provider.name for provider in gateway.require_catalog().providers]
    health = await gateway.breaker.read_health(names, [])
    return ProviderStates(
        providers=[
            ProviderState(
                name=name,
                has_key=gateway.providers.has_credentials(name),
                breaker=health.of(name).state.value,
                is_cooling_down=health.of(name).is_cooling_down,
            )
            for name in names
        ]
    )


@internal_router.post("/providers/{name}/check")
async def check_provider(name: str, gateway: GatewayDep) -> ProviderCheck:
    """One free call to the provider with the configured key."""
    provider = next((p for p in gateway.require_catalog().providers if p.name == name), None)
    if provider is None:
        raise HTTPException(status_code=404, detail="Unknown provider.")
    if not gateway.providers.has_credentials(name):
        return ProviderCheck(is_live=False, detail="No API key is set.")
    try:
        await gateway.providers.adapter_for(provider).check(
            gateway.settings.provider_check_timeout_s
        )
    except ProviderError as exc:
        return ProviderCheck(is_live=False, detail=_reason(exc))
    return ProviderCheck(is_live=True, detail="The provider answered and accepted the key.")


def _reason(error: ProviderError) -> str:
    # The provider's own message is left out: it can quote part of the key.
    if error.timed_out:
        return "The provider did not answer in time."
    if error.status_code is None:
        return "The provider could not be reached."
    if error.error_class is ErrorClass.FATAL_PROVIDER:
        return f"The provider refused the API key (HTTP {error.status_code})."
    return f"The provider answered with HTTP {error.status_code}."
