"""Closes the books on one request, exactly once, however the request ends."""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import structlog

from tomato_common.pii import PiiType
from tomato_common.projection import DeploymentConfig, RoutePolicy
from tomato_common.shadow import ShadowEvent
from tomato_common.traces import CacheStatus, SchemaResult, TraceAttempt, TraceEvent
from tomato_gateway.accounting import UsageMeter, combine_metered
from tomato_gateway.attempts import AttemptRecord
from tomato_gateway.auth import Caller
from tomato_gateway.background import BackgroundTasks
from tomato_gateway.cache import CacheHit, ResponseCache
from tomato_gateway.cache_rules import AnswerRecorder, CacheKeys
from tomato_gateway.limits import Admission, LimitsClient
from tomato_gateway.prompts import PromptUse
from tomato_gateway.schemas import ChatCompletionRequest
from tomato_gateway.shadowing import ShadowEmitter
from tomato_gateway.tracing import TraceEmitter

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _CacheWrite:
    cache: ResponseCache
    keys: CacheKeys
    ttl_s: int
    recorder: AnswerRecorder


@dataclass(frozen=True, slots=True)
class _ShadowCopy:
    candidate: str
    request: ChatCompletionRequest
    recorder: AnswerRecorder


class RequestLedger:
    """Created as soon as the caller is known, and filled in as the request progresses.

    `close` runs once: it frees the budget reservation and charges what was used (only for an
    admitted request), keeps a good answer in the response cache, emits the request's trace
    event (for every request, refused ones included) and, for a sampled request that was
    answered in full, its shadow copy. Closing twice is harmless, so every exit path may call
    it.
    """

    def __init__(
        self,
        *,
        limits: LimitsClient,
        traces: TraceEmitter,
        shadows: ShadowEmitter,
        background: BackgroundTasks,
        caller: Caller,
        route: str,
        trace_id: str,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.trace_id = trace_id
        self._limits = limits
        self._traces = traces
        self._shadows = shadows
        self._background = background
        self._caller = caller
        self._route = route
        self._clock = clock
        self._started_at = datetime.now(UTC)
        self._started = clock()
        self._request: ChatCompletionRequest | None = None
        self._strategy = ""
        self._admission: Admission | None = None
        self._attempts: Sequence[AttemptRecord] = ()
        self._served: DeploymentConfig | None = None
        self._meters: list[UsageMeter] = []
        self._ttft_ms: int | None = None
        self._interruption = ""
        self._cache_status = CacheStatus.MISS
        self._saved_micro_inr = 0
        self._cache_similarity: float | None = None
        self._cache_write: _CacheWrite | None = None
        self._shadow: _ShadowCopy | None = None
        self._pii_counts: dict[str, int] = {}
        self._blocked_topic = ""
        self._schema_result: SchemaResult | None = None
        self._prompt: PromptUse | None = None
        self._session_id = ""
        self._is_closed = False

    def describe(self, request: ChatCompletionRequest, policy: RoutePolicy) -> None:
        self._request = request
        self._strategy = policy.strategy

    def admitted(self, admission: Admission) -> None:
        self._admission = admission

    def attempts_from(self, attempts: Sequence[AttemptRecord]) -> None:
        """The runner's live list; read at close, so attempts made later still appear."""
        self._attempts = attempts

    def meter(self, deployment: DeploymentConfig, request: ChatCompletionRequest) -> UsageMeter:
        """A meter for one provider call; every call made for the request is charged."""
        self._served = deployment
        meter = UsageMeter(deployment, request)
        self._meters.append(meter)
        return meter

    def first_byte(self) -> None:
        self._ttft_ms = self._elapsed_ms()

    def interrupted(self, error_code: str) -> None:
        """The stream had already started (status 200) when it failed."""
        self._interruption = error_code

    @property
    def cache_status(self) -> CacheStatus:
        return self._cache_status

    def cache_bypassed(self) -> None:
        self._cache_status = CacheStatus.BYPASS

    def served_from_cache(self, hit: CacheHit) -> None:
        self._cache_status = hit.status
        self._cache_similarity = hit.similarity
        self._saved_micro_inr = hit.answer.cost_micro_inr

    def pii_redacted(self, counts: Mapping[PiiType, int]) -> None:
        self._pii_counts = {str(pii_type): count for pii_type, count in counts.items()}

    def prompt_used(self, prompt: PromptUse) -> None:
        self._prompt = prompt

    def session(self, session_id: str) -> None:
        self._session_id = session_id

    def topic_blocked(self, topic: str) -> None:
        self._blocked_topic = topic

    @property
    def schema_result(self) -> SchemaResult | None:
        return self._schema_result

    def schema_checked(self, result: SchemaResult) -> None:
        self._schema_result = result

    def keep_answer(
        self, cache: ResponseCache, keys: CacheKeys, ttl_s: int, max_chars: int
    ) -> AnswerRecorder:
        """Record the answer as it is served; at close it is cached if it turned out good."""
        recorder = AnswerRecorder(max_chars)
        self._cache_write = _CacheWrite(cache, keys, ttl_s, recorder)
        return recorder

    def shadow_to(
        self, candidate: str, request: ChatCompletionRequest, max_chars: int
    ) -> AnswerRecorder:
        """Copy this request to `candidate` once it is answered; the answer is recorded too,
        sharing the cache's recorder when there is one."""
        recorder = (
            self._cache_write.recorder if self._cache_write is not None else None
        ) or AnswerRecorder(max_chars)
        self._shadow = _ShadowCopy(candidate, request, recorder)
        return recorder

    def close(self, status_code: int = 200, error_code: str = "") -> None:
        if self._is_closed:
            return
        self._is_closed = True
        metered = combine_metered([meter.result() for meter in self._meters])
        if self._admission is not None:
            # Settlement never delays the response; the reservation expires if it fails.
            self._background.spawn(self._limits.settle(self._admission, metered), "settle_budget")
        usage = metered.usage if metered else None
        served = self._served
        if (
            self._cache_write is not None
            and metered is not None
            and served is not None
            and status_code == 200
            and not self._interruption
            and (answer := self._cache_write.recorder.answer(served, metered)) is not None
        ):
            self._cache_write.cache.store(self._cache_write.keys, answer, self._cache_write.ttl_s)
        event = TraceEvent(
            trace_id=self.trace_id,
            ts=self._started_at,
            org_id=self._caller.claims.org_id,
            team_id=self._caller.team.team_id,
            key_id=self._caller.claims.key_id,
            route=self._route,
            requested_model=self._request.model if self._request else "",
            stream=bool(self._request and self._request.stream),
            strategy=self._strategy,
            served_provider=served.provider if served else "",
            served_model=served.model_id if served else "",
            attempts=tuple(_trace_attempt(record) for record in self._attempts),
            fallback_used=served is not None
            and any(record.deployment != served.id for record in self._attempts),
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            cached_tokens=usage.cached_tokens if usage else 0,
            cache_write_tokens=usage.cache_write_tokens if usage else 0,
            cost_micro_inr=metered.cost_micro_inr if metered else 0,
            usage_estimated=bool(metered and metered.is_estimated),
            latency_ms=self._elapsed_ms(),
            ttft_ms=self._ttft_ms,
            status_code=status_code,
            error_code=error_code or self._interruption,
            cache=self._cache_status,
            saved_micro_inr=self._saved_micro_inr,
            cache_similarity=self._cache_similarity,
            pii_counts=self._pii_counts,
            blocked_topic=self._blocked_topic,
            schema_result=self._schema_result,
            prompt_name=self._prompt.name if self._prompt else "",
            prompt_version=self._prompt.version if self._prompt else 0,
            prompt_label=self._prompt.label if self._prompt else "",
            session_id=self._session_id,
        )
        logger.info(
            "request_finished",
            **event.model_dump(mode="json", exclude={"trace_id", "ts", "team_id", "route"}),
        )
        self._traces.emit(event)
        if (
            self._shadow is not None
            and metered is not None
            and served is not None
            and status_code == 200
            and not self._interruption
            and (answer := self._shadow.recorder.answer(served, metered)) is not None
        ):
            self._shadows.emit(
                ShadowEvent(
                    trace_id=self.trace_id,
                    ts=self._started_at,
                    org_id=event.org_id,
                    team_id=event.team_id,
                    route=self._route,
                    candidate=self._shadow.candidate,
                    request=self._shadow.request.model_dump(
                        mode="json",
                        exclude_none=True,
                        exclude={"model", "stream", "stream_options"},
                    ),
                    primary_deployment=served.id,
                    primary_output=answer.content,
                    primary_latency_ms=event.latency_ms,
                    primary_cost_micro_inr=event.cost_micro_inr,
                    primary_prompt_tokens=event.prompt_tokens,
                    primary_completion_tokens=event.completion_tokens,
                )
            )

    def _elapsed_ms(self) -> int:
        return max(0, round((self._clock() - self._started) * 1000))


def _trace_attempt(record: AttemptRecord) -> TraceAttempt:
    return TraceAttempt(
        deployment=record.deployment,
        provider=record.provider,
        outcome=record.outcome,
        error_class=record.error_class,
        status_code=record.status_code,
        latency_ms=record.latency_ms,
    )
