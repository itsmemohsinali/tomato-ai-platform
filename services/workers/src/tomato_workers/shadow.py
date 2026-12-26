"""Replays sampled requests on their shadow candidate through the gateway and stores the
comparison in ClickHouse.

The replay goes through the gateway as the internal `platform-shadow` team, so it is traced,
guarded and billed like any call, to the platform team rather than the product team. It is
marked with `X-Tomato-Shadow` (so it is never shadowed again) and skips the response cache (a
cached answer would hide the candidate's real latency and cost).
"""

import asyncio
import random
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
import orjson
import structlog
from clickhouse_connect.driver.asyncclient import AsyncClient
from clickhouse_connect.driver.exceptions import OperationalError
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato_common.pii import redact_text
from tomato_common.projection import CATALOG_KEY, CatalogConfig, DeploymentConfig
from tomato_common.shadow import (
    SHADOW_DLQ_STREAM,
    SHADOW_FIELD,
    SHADOW_HEADER,
    SHADOW_STREAM,
    ShadowEvent,
)
from tomato_common.streams import (
    ConsumerOptions,
    StoreUnavailableError,
    StreamConsumer,
    StreamMessage,
)

logger = structlog.get_logger(__name__)

SHADOW_GROUP = "shadow-replayers"
SHADOW_TABLE = "shadow_results"
# Enough to read a sample pair; the full answers are in neither the trace nor here.
MAX_STORED_OUTPUT_CHARS = 4_000
TIMEOUT_ERROR = "timeout"
OTHER_MODEL_ERROR = "served_by_other_model"
SHADOW_COLUMNS = (
    "message_id",
    "trace_id",
    "ts",
    "org_id",
    "team_id",
    "route",
    "candidate",
    "primary_deployment",
    "primary_output",
    "primary_latency_ms",
    "primary_cost_micro_inr",
    "primary_completion_tokens",
    "shadow_trace_id",
    "shadow_status",
    "shadow_error",
    "shadow_output",
    "shadow_latency_ms",
    "shadow_cost_micro_inr",
    "shadow_completion_tokens",
    "exact_match",
    "overlap",
)
_EVENT_FIELD = SHADOW_FIELD.encode()
_WORD = re.compile(r"\w+")


@dataclass(frozen=True, slots=True)
class Agreement:
    exact_match: bool
    overlap: float


def agreement(primary: str, shadow: str) -> Agreement:
    """How alike two answers are: the same words in order (case and punctuation ignored), and
    the Jaccard overlap of their distinct words.

    A cheap, model-free signal. Two answers that say the same thing in other words score low;
    embedding similarity and an LLM judge need the embedding server and a real model.
    """
    primary_words = _WORD.findall(primary.casefold())
    shadow_words = _WORD.findall(shadow.casefold())
    union = set(primary_words) | set(shadow_words)
    overlap = len(set(primary_words) & set(shadow_words)) / len(union) if union else 1.0
    return Agreement(primary_words == shadow_words, overlap)


@dataclass(frozen=True, slots=True)
class _Replay:
    status: int
    error: str = ""
    output: str = ""
    latency_ms: int = 0
    cost_micro_inr: int = 0
    completion_tokens: int = 0
    trace_id: str = ""


class ShadowReplayer(StreamConsumer):
    def __init__(
        self,
        redis: Redis,
        clickhouse: AsyncClient,
        gateway: httpx.AsyncClient,
        *,
        api_key: str,
        concurrency: int,
        consumer: str,
        options: ConsumerOptions,
        rng: random.Random | None = None,
    ) -> None:
        super().__init__(
            redis,
            stream=SHADOW_STREAM,
            group=SHADOW_GROUP,
            consumer=consumer,
            dead_letter_stream=SHADOW_DLQ_STREAM,
            options=options,
            rng=rng,
        )
        self._clickhouse = clickhouse
        self._gateway = gateway
        self._api_key = api_key
        self._slots = asyncio.Semaphore(concurrency)

    async def handle_batch(self, messages: Sequence[StreamMessage]) -> Mapping[str, str]:
        events: list[tuple[str, ShadowEvent]] = []
        rejected: dict[str, str] = {}
        for message in messages:
            try:
                events.append((message.id, ShadowEvent.decode(message.fields[_EVENT_FIELD])))
            except (KeyError, ValidationError) as exc:
                # The reason names the error type only: the payload is not ours to copy into logs.
                rejected[message.id] = f"undecodable shadow event ({type(exc).__name__})"
        if events:
            deployments = await self._deployments()
            replays = await asyncio.gather(
                *(self._replay(event, deployments.get(event.candidate)) for _, event in events)
            )
            rows = [
                _row(message_id, event, replay)
                for (message_id, event), replay in zip(events, replays, strict=True)
            ]
            await self._insert(rows)
        return rejected

    async def _deployments(self) -> dict[str, DeploymentConfig]:
        """The deployments and prices the gateway bills with, read once per batch."""
        try:
            raw = await self._redis.get(CATALOG_KEY)
        except RedisError as exc:
            raise StoreUnavailableError(str(exc)) from exc
        if raw is None:
            raise StoreUnavailableError("the catalog is not published yet")
        catalog = CatalogConfig.model_validate_json(raw)
        return {deployment.id: deployment for deployment in catalog.deployments}

    async def _replay(self, event: ShadowEvent, candidate: DeploymentConfig | None) -> _Replay:
        body = {**event.request, "model": event.candidate, "stream": False}
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            SHADOW_HEADER: "1",
            "X-Tomato-Cache-Control": "no-cache",
        }
        async with self._slots:
            started = time.monotonic()
            try:
                response = await self._gateway.post(
                    "/v1/chat/completions", content=orjson.dumps(body), headers=headers
                )
            except httpx.TimeoutException:
                return _Replay(0, TIMEOUT_ERROR, latency_ms=_elapsed_ms(started))
            except httpx.TransportError as exc:
                # The gateway is down: the batch waits and is retried, not stored as failures.
                raise StoreUnavailableError(f"gateway unreachable: {exc!r}") from exc
            latency_ms = _elapsed_ms(started)
        return _from_response(response, latency_ms, candidate)

    async def _insert(self, rows: list[list[Any]]) -> None:
        try:
            await self._clickhouse.insert(SHADOW_TABLE, rows, column_names=SHADOW_COLUMNS)
        except OperationalError as exc:
            raise StoreUnavailableError(str(exc)) from exc
        logger.info("shadow_results_inserted", rows=len(rows))


def _from_response(
    response: httpx.Response, latency_ms: int, candidate: DeploymentConfig | None
) -> _Replay:
    trace_id = response.headers.get("X-Tomato-Trace-Id", "")
    payload = _json(response)
    if response.status_code != 200:
        code = str((payload.get("error") or {}).get("code") or "error")
        return _Replay(response.status_code, code, latency_ms=latency_ms, trace_id=trace_id)
    usage = payload.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    choices = payload.get("choices") or [{}]
    output = str(((choices[0] or {}).get("message") or {}).get("content") or "")
    served = (response.headers.get("X-Tomato-Provider"), response.headers.get("X-Tomato-Model"))
    is_candidate = candidate is not None and served == (candidate.provider, candidate.model_id)
    return _Replay(
        200,
        # Comparing the candidate is the point: an answer from a fallback model must not count.
        "" if is_candidate else OTHER_MODEL_ERROR,
        output=output,
        latency_ms=latency_ms,
        cost_micro_inr=(
            candidate.prices.cost_micro_inr(prompt_tokens, completion_tokens, cached)
            if candidate is not None
            else 0
        ),
        completion_tokens=completion_tokens,
        trace_id=trace_id,
    )


def _row(message_id: str, event: ShadowEvent, replay: _Replay) -> list[Any]:
    answered = not replay.error
    alike = agreement(event.primary_output, replay.output) if answered else Agreement(False, 0.0)
    return [
        message_id,
        event.trace_id,
        event.ts,
        event.org_id,
        event.team_id,
        event.route,
        event.candidate,
        event.primary_deployment,
        _stored_text(event.primary_output),
        event.primary_latency_ms,
        event.primary_cost_micro_inr,
        event.primary_completion_tokens,
        replay.trace_id,
        replay.status,
        replay.error,
        _stored_text(replay.output),
        replay.latency_ms,
        replay.cost_micro_inr,
        replay.completion_tokens,
        alike.exact_match,
        alike.overlap,
    ]


def _stored_text(text: str) -> str:
    """The request was redacted before any model saw it, but an answer may still hold personal
    data (a model can make some up), so answers are redacted again before they are stored."""
    return redact_text(text)[:MAX_STORED_OUTPUT_CHARS]


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = orjson.loads(response.content)
    except orjson.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}
