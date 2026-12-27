"""Builds one adapter per configured provider and owns their long-lived HTTP clients."""

import httpx
from httpx_aiohttp import AiohttpTransport

from tomato_common.projection import ProviderConfig
from tomato_gateway.providers.anthropic import AnthropicAdapter
from tomato_gateway.providers.base import ProviderAdapter
from tomato_gateway.providers.openai_compatible import OpenAICompatibleAdapter
from tomato_gateway.settings import GatewaySettings

ADAPTER_TYPES: dict[str, type[ProviderAdapter]] = {
    "openai_compatible": OpenAICompatibleAdapter,
    "anthropic": AnthropicAdapter,
}


class ProviderRegistry:
    def __init__(self, settings: GatewaySettings) -> None:
        self._settings = settings
        self._adapters: dict[ProviderConfig, ProviderAdapter] = {}
        self._clients: list[httpx.AsyncClient] = []

    def has_credentials(self, provider_name: str) -> bool:
        return provider_name in self._settings.provider_api_keys

    def adapter_for(self, provider: ProviderConfig) -> ProviderAdapter:
        """Return the adapter for this exact provider config, creating it on first use."""
        if adapter := self._adapters.get(provider):
            return adapter
        api_key = self._settings.provider_api_keys[provider.name].get_secret_value()
        client = httpx.AsyncClient(
            # httpx's own connection pool checks every open connection on every call, which took
            # a third of the gateway's CPU at 50 streams; this one takes a free connection.
            transport=AiohttpTransport(
                limits=httpx.Limits(max_connections=self._settings.provider_max_connections)
            ),
            # Reads default to the stream idle limit; each call passes its own read timeout.
            # The connect limit includes the wait for a free connection.
            timeout=httpx.Timeout(
                self._settings.stream_idle_timeout_s,
                connect=self._settings.provider_connect_timeout_s,
            ),
        )
        self._clients.append(client)
        adapter = ADAPTER_TYPES[provider.adapter](provider, api_key, client)
        self._adapters[provider] = adapter
        return adapter

    async def aclose(self) -> None:
        for client in self._clients:
            await client.aclose()
