"""Tries candidate deployments in order until one answers.

Retries, backoff, cross-provider fallback, timeouts, the chaos hook and breaker bookkeeping all
live here, written once for both streaming and non-streaming calls.
"""

import asyncio
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import structlog

from tomato_common.projection import DeploymentConfig, RoutePolicy
from tomato_gateway.background import BackgroundTasks
from tomato_gateway.breaker import (
    BreakerState,
    CallOutcome,
    CircuitBreakerClient,
    HealthSnapshot,
)
from tomato_gateway.errors import (
    AllProvidersUnavailableError,
    DeadlineExceededError,
    GatewayError,
    InvalidRequestError,
    ProviderFailedError,
)
from tomato_gateway.overhead import ProviderClock
from tomato_gateway.providers.base import Completion, ErrorClass, ProviderAdapter, ProviderError
from tomato_gateway.schemas import ChatCompletionRequest
from tomato_gateway.settings import GatewaySettings
from tomato_gateway.sse import with_heartbeat
from tomato_gateway.streaming import StreamEvents, first_chunk

logger = structlog.get_logger(__name__)

# Failures that say "this provider is unhealthy". A 429 is "busy" and has its own cooldown;
# a 400 is the caller's fault and would fail the same way anywhere.
BREAKER_FAILURES = frozenset({ErrorClass.RETRYABLE, ErrorClass.FATAL_PROVIDER})


class AttemptOutcome(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CHAOS_FAILED = "chaos_failed"
    SKIPPED_UNAVAILABLE = "skipped_unavailable"
    SKIPPED_PROBE_TAKEN = "skipped_probe_taken"


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    deployment: str
    provider: str
    outcome: AttemptOutcome
    error_class: ErrorClass | None = None
    status_code: int | None = None
    latency_ms: int | None = None


@dataclass(frozen=True, slots=True)
class OpenedStream:
    first: dict[str, Any]
    events: StreamEvents


@dataclass(frozen=True, slots=True)
class Served[T]:
    deployment: DeploymentConfig
    value: T


type Attempt[T] = Callable[[ProviderAdapter, DeploymentConfig, float], Awaitable[T]]


def full_jitter_backoff_s(retry: int, base_s: float, cap_s: float, rng: random.Random) -> float:
    """Random wait in [0, min(cap, base * 2^retry)].

    Full jitter spreads retries from all replicas over the whole interval, so a provider that
    just recovered is not hit by every waiting request at the same instant.
    """
    return rng.uniform(0, min(cap_s, base_s * 2**retry))


class AttemptRunner:
    """Runs one request's attempts; create one per request.

    Order: candidates as routed, providers with an open breaker moved to the end. A provider is
    skipped when chaos-failed, cooling down after a 429, already rejected our key in this
    request, or half-open with its probe slot taken by another request.

    The total deadline starts when the runner is created and covers every call it makes,
    a schema repair included; each call (`complete`, `open_stream`) gets its own
    `max_attempts`.
    """

    def __init__(
        self,
        *,
        adapter_for: Callable[[DeploymentConfig], ProviderAdapter],
        breaker: CircuitBreakerClient,
        background: BackgroundTasks,
        health: HealthSnapshot,
        policy: RoutePolicy,
        chaos: frozenset[str],
        trace_id: str,
        settings: GatewaySettings,
        rng: random.Random,
        provider_clock: ProviderClock | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._adapter_for = adapter_for
        self._breaker = breaker
        self._background = background
        self._health = health
        self._policy = policy
        self._chaos = chaos
        self._trace_id = trace_id
        self._settings = settings
        self._rng = rng
        self._clock = clock
        self._provider_clock = provider_clock or ProviderClock()
        self._deadline = clock() + policy.total_deadline_ms / 1000
        self.attempts: list[AttemptRecord] = []
        self.network_attempts = 0

    async def complete(
        self, request: ChatCompletionRequest, candidates: Iterable[DeploymentConfig]
    ) -> Served[Completion]:
        async def attempt(
            adapter: ProviderAdapter, deployment: DeploymentConfig, timeout_s: float
        ) -> Completion:
            return await adapter.complete(request, deployment, read_timeout_s=timeout_s)

        return await self._run(
            candidates, attempt, self._policy.per_attempt_timeout_ms, is_stream=False
        )

    async def open_stream(
        self, request: ChatCompletionRequest, candidates: Iterable[DeploymentConfig]
    ) -> Served[OpenedStream]:
        """Fallback is only possible until the first chunk exists, so an attempt ends there and
        the TTFT timeout bounds it. Nothing has been sent to the client yet."""
        settings = self._settings

        async def attempt(
            adapter: ProviderAdapter, deployment: DeploymentConfig, _: float
        ) -> OpenedStream:
            provider_stream = adapter.stream(
                request, deployment, read_timeout_s=settings.stream_idle_timeout_s
            )
            events = with_heartbeat(provider_stream, settings.stream_heartbeat_s)
            try:
                first = await first_chunk(events)
            except BaseException:
                await events.aclose()
                raise
            if first is None:
                await events.aclose()
                raise ProviderError(
                    adapter.name, ErrorClass.RETRYABLE, "Provider returned an empty stream."
                )
            return OpenedStream(first, events)

        return await self._run(candidates, attempt, self._policy.ttft_timeout_ms, is_stream=True)

    def stream_interrupted(self, deployment: DeploymentConfig, error: ProviderError) -> None:
        """A failure after the commit point cannot fall back, but still counts against the
        provider's health."""
        if error.error_class in BREAKER_FAILURES:
            self._record_outcome(deployment.provider, CallOutcome.FAILURE, None)

    async def _run[T](
        self,
        candidates: Iterable[DeploymentConfig],
        attempt: Attempt[T],
        attempt_timeout_ms: int,
        *,
        is_stream: bool,
    ) -> Served[T]:
        deadline = self._deadline
        calls = 0
        queue = deque(self._order(candidates))
        retried: set[str] = set()
        unavailable: set[str] = set()
        failures: list[ProviderError] = []
        while queue and calls < self._policy.max_attempts:
            deployment = queue.popleft()
            provider = deployment.provider
            if provider in self._chaos:
                # Chaos never reaches the network or the breaker: it must not affect the
                # provider's health for other tenants.
                self._record(deployment, AttemptOutcome.CHAOS_FAILED)
                continue
            if provider in unavailable or self._health.of(provider).is_cooling_down:
                self._record(deployment, AttemptOutcome.SKIPPED_UNAVAILABLE)
                continue
            probe_token: str | None = None
            if self._health.of(provider).state is BreakerState.HALF_OPEN:
                # Only one request at a time tests a recovering provider.
                if not await self._breaker.try_acquire_probe(provider, self._trace_id):
                    self._record(deployment, AttemptOutcome.SKIPPED_PROBE_TAKEN)
                    continue
                probe_token = self._trace_id

            remaining_s = deadline - self._clock()
            if remaining_s <= 0:
                raise DeadlineExceededError("The request deadline was exceeded.")
            timeout_s = min(attempt_timeout_ms / 1000, remaining_s)
            calls += 1
            self.network_attempts += 1
            started = self._clock()
            # perf_counter, not the injectable clock: it is precise on every platform, and the
            # overhead metric subtracts this from a perf_counter interval.
            call_started = time.perf_counter()
            try:
                async with asyncio.timeout(timeout_s):
                    value = await attempt(self._adapter_for(deployment), deployment, timeout_s)
            except TimeoutError:
                error = ProviderError(
                    provider,
                    ErrorClass.RETRYABLE,
                    f"Provider '{provider}' did not answer within {timeout_s:.1f} s.",
                    timed_out=True,
                )
            except ProviderError as exc:
                error = exc
            else:
                self._provider_clock.add(time.perf_counter() - call_started)
                latency_ms = (self._clock() - started) * 1000
                self._record(deployment, AttemptOutcome.SUCCEEDED, latency_ms=latency_ms)
                self._record_outcome(provider, CallOutcome.SUCCESS, probe_token)
                if is_stream:
                    self._background.spawn(
                        self._breaker.record_ttft(deployment.id, latency_ms), "record_ttft"
                    )
                return Served(deployment, value)

            self._provider_clock.add(time.perf_counter() - call_started)
            failures.append(error)
            self._record(
                deployment,
                AttemptOutcome.TIMED_OUT if error.timed_out else AttemptOutcome.FAILED,
                error=error,
                latency_ms=(self._clock() - started) * 1000,
            )
            retry = self._handle_failure(
                deployment, error, probe_token, queue, unavailable, retried
            )
            if retry:
                await self._backoff(len(retried) - 1, deadline)
                queue.appendleft(deployment)
        if deadline - self._clock() <= 0:
            raise DeadlineExceededError("The request deadline was exceeded.")
        raise self._final_error(failures)

    def _handle_failure(
        self,
        deployment: DeploymentConfig,
        error: ProviderError,
        probe_token: str | None,
        queue: deque[DeploymentConfig],
        unavailable: set[str],
        retried: set[str],
    ) -> bool:
        """Apply the error-class rules; returns True when the same deployment is retried."""
        provider = deployment.provider
        if error.error_class in BREAKER_FAILURES:
            self._record_outcome(provider, CallOutcome.FAILURE, probe_token)
        elif probe_token:
            self._background.spawn(
                self._breaker.release_probe(provider, probe_token), "release_probe"
            )

        match error.error_class:
            case ErrorClass.FATAL_CLIENT:
                if error.is_context_length_exceeded:
                    larger = [d for d in queue if d.context_window > deployment.context_window]
                    if larger:
                        queue.clear()
                        queue.extend(larger)
                        return False
                raise InvalidRequestError(error.message) from error
            case ErrorClass.RATE_LIMITED:
                unavailable.add(provider)
                cooldown_s = min(
                    error.retry_after_s or self._settings.rate_limit_cooldown_default_s,
                    self._settings.rate_limit_cooldown_max_s,
                )
                self._background.spawn(self._breaker.cool_down(provider, cooldown_s), "cool_down")
                return False
            case ErrorClass.FATAL_PROVIDER:
                unavailable.add(provider)
                logger.error("provider_rejected_gateway_credentials", provider=provider)
                return False
            case ErrorClass.MODEL_UNAVAILABLE:
                logger.error("provider_model_unavailable", deployment=deployment.id)
                return False
            case ErrorClass.RETRYABLE:
                # A timeout already spent its full budget, and a failed probe reopened the
                # breaker: in both cases waiting on the same deployment again is wasted time.
                if error.timed_out or probe_token or deployment.id in retried:
                    return False
                retried.add(deployment.id)
                return True

    async def _backoff(self, retry: int, deadline: float) -> None:
        delay_s = full_jitter_backoff_s(
            retry,
            self._settings.retry_backoff_base_s,
            self._settings.retry_backoff_cap_s,
            self._rng,
        )
        waited = time.perf_counter()
        await asyncio.sleep(max(0.0, min(delay_s, deadline - self._clock())))
        self._provider_clock.add(time.perf_counter() - waited)

    def _order(self, candidates: Iterable[DeploymentConfig]) -> list[DeploymentConfig]:
        """Open-breaker providers go last: tried only when everything else has failed."""
        ordered = list(candidates)
        healthy = [d for d in ordered if self._health.of(d.provider).state is not BreakerState.OPEN]
        tripped = [d for d in ordered if self._health.of(d.provider).state is BreakerState.OPEN]
        return healthy + tripped

    def _record_outcome(self, provider: str, outcome: CallOutcome, probe_token: str | None) -> None:
        self._background.spawn(
            self._breaker.record_outcome(provider, outcome, probe_token), "record_breaker_outcome"
        )

    def _record(
        self,
        deployment: DeploymentConfig,
        outcome: AttemptOutcome,
        *,
        error: ProviderError | None = None,
        latency_ms: float | None = None,
    ) -> None:
        self.attempts.append(
            AttemptRecord(
                deployment=deployment.id,
                provider=deployment.provider,
                outcome=outcome,
                error_class=error.error_class if error else None,
                status_code=error.status_code if error else None,
                latency_ms=round(latency_ms) if latency_ms is not None else None,
            )
        )

    @staticmethod
    def _final_error(failures: list[ProviderError]) -> GatewayError:
        if failures and all(f.error_class is ErrorClass.FATAL_PROVIDER for f in failures):
            return ProviderFailedError("The provider rejected the gateway's credentials.")
        return AllProvidersUnavailableError("No provider could serve this request. Retry shortly.")
