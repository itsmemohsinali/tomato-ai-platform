"""Shadow event contract between the gateway (writer) and the shadow worker (reader).

The gateway samples successful answers of a route that has a shadow candidate and appends one
event per sample to a capped Redis stream, after the user's answer is sent. The worker replays
the request on the candidate through the gateway and stores the comparison in ClickHouse.
"""

from datetime import datetime
from typing import Any, Self

import orjson
from pydantic import BaseModel, ConfigDict, Field

SHADOW_STREAM = "stream:shadow"
SHADOW_DLQ_STREAM = "stream:shadow:dlq"
SHADOW_FIELD = "event"
# Marks the worker's own replay, so a shadow call is never shadowed again.
SHADOW_HEADER = "X-Tomato-Shadow"
# An event above this size is not sampled: large conversations would crowd the stream.
MAX_SHADOW_EVENT_BYTES = 64 * 1024


class ShadowEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    trace_id: str
    ts: datetime
    org_id: str
    team_id: str
    route: str
    candidate: str
    # The request as the provider saw it: prompt rendered, personal data already redacted.
    request: dict[str, Any]
    primary_deployment: str
    primary_output: str
    primary_latency_ms: int = Field(ge=0)
    primary_cost_micro_inr: int = Field(ge=0)
    primary_prompt_tokens: int = Field(default=0, ge=0)
    primary_completion_tokens: int = Field(default=0, ge=0)

    def encode(self) -> bytes:
        return orjson.dumps(self.model_dump(mode="json"))

    @classmethod
    def decode(cls, data: bytes | str) -> Self:
        return cls.model_validate_json(data)
