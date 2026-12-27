"""Provider status contract between the gateway (which holds the keys) and the control plane."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ProviderState(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    has_key: bool
    breaker: Literal["closed", "open", "half_open"]
    # The provider answered 429 and is skipped until its Retry-After has passed.
    is_cooling_down: bool


class ProviderStates(BaseModel):
    model_config = ConfigDict(frozen=True)

    providers: list[ProviderState]


class ProviderCheck(BaseModel):
    model_config = ConfigDict(frozen=True)

    is_live: bool
    detail: str
