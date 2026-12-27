"""Trace event contract between the gateway (writer) and the trace worker (reader).

One event per request, written to a Redis stream and stored in ClickHouse. Fields that later
phases add (cache, guardrails, prompt version, A/B variant) arrive with defaults, so events
written by an older gateway stay readable.
"""

from datetime import datetime
from enum import StrEnum
from typing import Self

import orjson
from pydantic import BaseModel, ConfigDict, Field

TRACE_STREAM = "stream:traces"
TRACE_DLQ_STREAM = "stream:traces:dlq"
# The stream entry holds the whole event as JSON under this one field.
TRACE_FIELD = "event"
# Allowed `X-Tomato-Session-Id` values: the gateway checks them, the trace views look them up.
SESSION_ID_PATTERN = r"[A-Za-z0-9_-]{1,64}"


class CacheStatus(StrEnum):
    """How the response cache took part in a request."""

    # Looked up and not found, or the cache is not configured.
    MISS = "miss"
    # The same question word for word.
    EXACT = "exact"
    # A question with the same meaning in other words.
    SEMANTIC = "semantic"
    # Not allowed to use the cache: tools, high temperature, no-cache header, route disabled.
    BYPASS = "bypass"


class SchemaResult(StrEnum):
    """How a JSON answer fared against the requested format."""

    VALID = "valid"
    # Invalid at first, then fixed by the one corrective call.
    REPAIRED = "repaired"
    FAILED = "failed"


class TraceAttempt(BaseModel):
    """One deployment the gateway tried, or skipped, while serving the request."""

    model_config = ConfigDict(frozen=True)

    deployment: str
    provider: str
    outcome: str
    error_class: str | None = None
    status_code: int | None = None
    latency_ms: int | None = None


class TraceEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    trace_id: str
    ts: datetime
    org_id: str
    team_id: str
    key_id: str
    route: str
    requested_model: str = ""
    stream: bool = False
    strategy: str = ""
    served_provider: str = ""
    served_model: str = ""
    attempts: tuple[TraceAttempt, ...] = ()
    fallback_used: bool = False
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    cache_write_tokens: int = Field(default=0, ge=0)
    cost_micro_inr: int = Field(default=0, ge=0)
    usage_estimated: bool = False
    latency_ms: int = Field(ge=0)
    ttft_ms: int | None = Field(default=None, ge=0)
    status_code: int
    error_code: str = ""
    cache: CacheStatus = CacheStatus.MISS
    # Cost of the cached answer when it was made; a hit itself costs nothing.
    saved_micro_inr: int = Field(default=0, ge=0)
    # How alike this question and the cached one were; None unless `cache` is `semantic`.
    cache_similarity: float | None = Field(default=None, ge=0, le=1)
    # Personal data values redacted from the request, by type; the values are never stored.
    pii_counts: dict[str, int] = Field(default_factory=dict)
    blocked_topic: str = ""
    # None when the request asked for no JSON output.
    schema_result: SchemaResult | None = None
    # The registry prompt the request used, if any; version 0 means none.
    prompt_name: str = ""
    prompt_version: int = Field(default=0, ge=0)
    prompt_label: str = ""
    # The caller's conversation id (`X-Tomato-Session-Id`), grouping the calls of one session.
    session_id: str = ""

    def encode(self) -> bytes:
        return orjson.dumps(self.model_dump(mode="json"))

    @classmethod
    def decode(cls, data: bytes | str) -> Self:
        return cls.model_validate_json(data)
