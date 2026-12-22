from collections.abc import Callable
from typing import Any

import pytest

from tomato_common.money import TokenPrices
from tomato_common.projection import DeploymentConfig, ProviderConfig
from tomato_gateway.schemas import ChatCompletionRequest


@pytest.fixture
def make_deployment() -> Callable[..., DeploymentConfig]:
    def factory(**overrides: Any) -> DeploymentConfig:
        values: dict[str, Any] = {
            "id": "anthropic/claude-haiku-5-5",
            "provider": "anthropic",
            "model_id": "claude-haiku-5-5",
            "tier": "small",
            "context_window": 1_000_000,
            "max_output_tokens": 4_096,
            "supports_tools": True,
            "supports_vision": True,
            "supports_forced_tool_choice": True,
            "prices": TokenPrices(input=8_800_000, output=44_000_000, cached_input=880_000),
            "quality_score": 0.7,
        }
        values.update(overrides)
        return DeploymentConfig.model_validate(values)

    return factory


@pytest.fixture
def make_request() -> Callable[..., ChatCompletionRequest]:
    def factory(**fields: Any) -> ChatCompletionRequest:
        payload: dict[str, Any] = {
            "model": "auto",
            "messages": [{"role": "user", "content": "Where is my order?"}],
        }
        payload.update(fields)
        return ChatCompletionRequest.model_validate(payload)

    return factory


@pytest.fixture
def anthropic_provider() -> ProviderConfig:
    return ProviderConfig(name="anthropic", adapter="anthropic", base_url="https://anthropic.test")


@pytest.fixture
def openai_provider() -> ProviderConfig:
    return ProviderConfig(
        name="openai", adapter="openai_compatible", base_url="https://openai.test/v1"
    )
