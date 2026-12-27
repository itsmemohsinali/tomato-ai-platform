"""HTTP routes of the gateway: OpenAI-compatible endpoints and health probes."""

import asyncio
import random
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Any, NoReturn

import orjson
import structlog
from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.datastructures import Headers
from starlette.responses import Response

from tomato_common.ids import new_id
from tomato_common.pii import PiiRedactor
from tomato_common.projection import (
    DEFAULT_ROUTE,
    CatalogConfig,
    DeploymentConfig,
    PiiMode,
    RoutePolicy,
    TeamConfig,
)
from tomato_common.shadow import MAX_SHADOW_EVENT_BYTES
from tomato_common.traces import SchemaResult
from tomato_gateway.accounting import Estimate, cap_output_tokens, estimate_request, sum_usage
from tomato_gateway.attempts import AttemptRunner, Served
from tomato_gateway.auth import Authenticator, Caller
from tomato_gateway.background import BackgroundTasks
from tomato_gateway.breaker import CircuitBreakerClient, HealthSnapshot
from tomato_gateway.cache import CacheHit, ResponseCache
from tomato_gateway.cache_rules import (
    CACHE_CONTROL_HEADER,
    CACHE_HEADER,
    CacheKeys,
    bypass_reason,
    cache_keys,
    wants_no_cache,
)
from tomato_gateway.chaos import CHAOS_HEADER, parse_chaos
from tomato_gateway.config_store import ConfigStore
from tomato_gateway.errors import (
    TRACE_ID_HEADER,
    AllProvidersUnavailableError,
    BlockedTopicError,
    ClientDisconnectedError,
    GatewayError,
    InvalidRequestError,
    PiiDetectedError,
    RequestTooLargeError,
    SchemaValidationFailedError,
    ServiceNotReadyError,
    StateStoreUnavailableError,
)
from tomato_gateway.guardrails import SCHEMA_CHECKS, TOPIC_BLOCKS, count_pii, redact_request
from tomato_gateway.ledger import RequestLedger
from tomato_gateway.limits import Admission, LimitsClient, rate_limit_headers
from tomato_gateway.overhead import provider_clock
from tomato_gateway.prompts import apply_prompt, session_id
from tomato_gateway.providers.base import Completion, ProviderAdapter, ProviderError
from tomato_gateway.providers.registry import ProviderRegistry
from tomato_gateway.routing import MODEL_ALIASES, eligible_deployments, order_candidates
from tomato_gateway.schema_guard import (
    MAX_REPORTED_ERRORS,
    OutputCheck,
    OutputRequirement,
    check_output,
    output_requirement,
    repair_request,
)
from tomato_gateway.schemas import ChatCompletionRequest
from tomato_gateway.settings import GatewaySettings
from tomato_gateway.shadowing import ShadowEmitter, shadow_candidate
from tomato_gateway.streaming import (
    STREAM_INTERRUPTED,
    ProviderStreamResponse,
    relay_events,
    replay_answer,
    replay_completion,
    unless_client_leaves,
)
from tomato_gateway.topics import find_blocked_topic
from tomato_gateway.tracing import TraceEmitter

logger = structlog.get_logger(__name__)
router = APIRouter()

AUTO_MODEL = "auto"
ROUTE_HEADER = "X-Tomato-Route"
SCHEMA_HEADER = "X-Tomato-Schema"


@dataclass(frozen=True, slots=True)
class Gateway:
    """Long-lived services shared by all requests; built once in the app lifespan."""

    settings: GatewaySettings
    redis: Redis
    config_store: ConfigStore
    authenticator: Authenticator
    providers: ProviderRegistry
    breaker: CircuitBreakerClient
    limits: LimitsClient
    traces: TraceEmitter
    shadows: ShadowEmitter
    background: BackgroundTasks
    # None when no cache Redis is configured: every request then goes to a provider.
    cache: ResponseCache | None
    # Retry jitter only; not used for anything security-sensitive.
    rng: random.Random

    def require_catalog(self) -> CatalogConfig:
        catalog = self.config_store.catalog
        if catalog is None:
            raise ServiceNotReadyError("Model catalog is not loaded yet. Retry shortly.")
        return catalog


def get_gateway(request: Request) -> Gateway:
    gateway: Gateway = request.app.state.gateway
    return gateway


GatewayDep = Annotated[Gateway, Depends(get_gateway)]


async def get_caller(request: Request, gateway: GatewayDep) -> Caller:
    return await gateway.authenticator.authenticate(request.headers.get("authorization"))


CallerDep = Annotated[Caller, Depends(get_caller)]


@router.post("/v1/chat/completions")
async def create_chat_completion(
    request: Request,
    caller: CallerDep,
    gateway: GatewayDep,
) -> Response:
    route = request.headers.get(ROUTE_HEADER, DEFAULT_ROUTE)
    trace_id = str(new_id())
    request.state.trace_id = trace_id
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        trace_id=trace_id, team_id=caller.team.team_id, route=route
    )
    ledger = RequestLedger(
        limits=gateway.limits,
        traces=gateway.traces,
        shadows=gateway.shadows,
        background=gateway.background,
        caller=caller,
        route=route,
        trace_id=trace_id,
    )
    try:
        return await _serve_chat(request, caller, gateway, route, ledger)
    except BaseException as exc:
        # Refusals, failures and the client leaving all end up here; each is traced, and an
        # admitted request's reservation is freed.
        ledger.close(*_outcome_of(exc))
        raise


async def _serve_chat(
    request: Request, caller: Caller, gateway: Gateway, route: str, ledger: RequestLedger
) -> Response:
    catalog = gateway.require_catalog()
    policy = _route_policy(caller.team, route)
    ledger.session(session_id(request.headers))
    chat_request, prompt = apply_prompt(
        await _read_chat_request(request, gateway.settings.max_request_bytes),
        request.headers,
        caller.team,
    )
    if prompt is not None:
        ledger.prompt_used(prompt)
    # The prompt is rendered first: limits, guardrails and the cache key see the whole request.
    chat_request = cap_output_tokens(chat_request, policy)
    ledger.describe(chat_request, policy)
    chat_request = _apply_input_guardrails(chat_request, caller.team, policy, ledger)
    requirement = output_requirement(chat_request)
    chaos = (
        parse_chaos(request.headers.get(CHAOS_HEADER))
        if gateway.settings.test_hooks_enabled
        else frozenset()
    )
    keys = _cache_keys(gateway, request.headers, caller, route, policy, chat_request, chaos)
    if keys is None and gateway.cache is not None:
        ledger.cache_bypassed()
    providers_by_name = {provider.name: provider for provider in catalog.providers}

    def is_available(deployment: DeploymentConfig) -> bool:
        return deployment.provider in providers_by_name and gateway.providers.has_credentials(
            deployment.provider
        )

    def adapter_for(deployment: DeploymentConfig) -> ProviderAdapter:
        return gateway.providers.adapter_for(providers_by_name[deployment.provider])

    eligible = eligible_deployments(chat_request, catalog, policy, is_available)
    if not eligible:
        raise AllProvidersUnavailableError("No configured model can serve this request.")

    # The lookup runs alongside admission, so a miss adds no round trip. Admission still
    # decides first: a refused request is refused even when its answer is cached.
    lookup = (
        asyncio.ensure_future(gateway.cache.find(caller.team.team_id, keys, policy.cache.threshold))
        if gateway.cache is not None and keys is not None
        else None
    )
    estimate = estimate_request(chat_request, eligible)
    if requirement is not None and policy.guardrails.schema_repair:
        # A repair is a second provider call; a strict budget must cover it too.
        estimate = estimate.times(2)
    try:
        admission, health = await _admit(gateway, caller, estimate, eligible, ledger.trace_id)
    except BaseException:
        if lookup is not None:
            lookup.cancel()
        raise
    ledger.admitted(admission)
    if lookup is not None and (hit := await lookup) is not None:
        return _serve_from_cache(hit, chat_request, ledger, admission)
    recorder = (
        ledger.keep_answer(
            gateway.cache,
            keys,
            policy.cache.ttl_s,
            gateway.settings.cache_max_entry_bytes,
        )
        if gateway.cache is not None and keys is not None
        else None
    )
    # A cache hit returned above and is never shadowed: it made no provider call to compare.
    # Neither is a JSON-format request: its answer goes through the schema check, not the
    # recorder, and a candidate's answer would need the same check to be comparable.
    if requirement is None and (
        candidate := shadow_candidate(policy, request.headers, gateway.rng)
    ):
        recorder = ledger.shadow_to(candidate, chat_request, MAX_SHADOW_EVENT_BYTES)
    cache_headers = {CACHE_HEADER: ledger.cache_status} if gateway.cache is not None else {}
    candidates = order_candidates(
        chat_request, eligible, policy, health.ttft_ms, gateway.settings.preferred_provider
    )
    runner = AttemptRunner(
        adapter_for=adapter_for,
        breaker=gateway.breaker,
        background=gateway.background,
        health=health,
        policy=policy,
        chaos=chaos,
        trace_id=ledger.trace_id,
        settings=gateway.settings,
        rng=gateway.rng,
        provider_clock=provider_clock(request.scope.get("state", {})),
    )
    ledger.attempts_from(runner.attempts)
    if requirement is not None:
        served = await _complete_checked(
            request, chat_request, requirement, policy, runner, candidates, ledger, caller
        )
        headers = {
            **_response_headers(ledger.trace_id, served.deployment, runner, admission),
            **cache_headers,
        }
        if ledger.schema_result is not None:
            headers[SCHEMA_HEADER] = ledger.schema_result
        if chat_request.stream:
            ledger.first_byte()
            body = replay_completion(
                served.value.body, include_usage=chat_request.include_usage_in_stream
            )
            return ProviderStreamResponse(body, headers, on_close=ledger.close)
        ledger.close()
        return Response(
            orjson.dumps(served.value.body), media_type="application/json", headers=headers
        )
    if chat_request.stream:
        opened = await unless_client_leaves(request, runner.open_stream(chat_request, candidates))
        ledger.first_byte()

        def on_provider_error(error: ProviderError) -> None:
            runner.stream_interrupted(opened.deployment, error)
            ledger.interrupted(STREAM_INTERRUPTED)

        body = relay_events(
            opened.value.first,
            opened.value.events,
            meter=ledger.meter(opened.deployment, chat_request),
            include_usage=chat_request.include_usage_in_stream,
            on_provider_error=on_provider_error,
            recorder=recorder,
        )
        headers = {
            **_response_headers(ledger.trace_id, opened.deployment, runner, admission),
            **cache_headers,
        }
        # The ledger closes when the stream ends, however it ends.
        return ProviderStreamResponse(body, headers, on_close=ledger.close)

    served = await unless_client_leaves(request, runner.complete(chat_request, candidates))
    ledger.meter(served.deployment, chat_request).record_usage(served.value.usage)
    if recorder is not None:
        recorder.record_completion(served.value.body)
    ledger.close()
    return Response(
        orjson.dumps(served.value.body),
        media_type="application/json",
        headers={
            **_response_headers(ledger.trace_id, served.deployment, runner, admission),
            **cache_headers,
        },
    )


def _apply_input_guardrails(
    request: ChatCompletionRequest, team: TeamConfig, policy: RoutePolicy, ledger: RequestLedger
) -> ChatCompletionRequest:
    """Personal data out, blocked topics refused. Memory only and before admission, so a
    refused request uses no rate-limit slot and reserves no money."""
    redactor = PiiRedactor()
    redacted = redact_request(request, redactor)
    if counts := redactor.counts:
        ledger.pii_redacted(counts)
        count_pii(team.team_id, counts)
        if policy.guardrails.pii_mode is PiiMode.BLOCK:
            raise PiiDetectedError.for_types(counts)
    if topic := find_blocked_topic(redacted, team.blocked_topics):
        ledger.topic_blocked(topic)
        TOPIC_BLOCKS.labels(team=team.team_id).inc()
        raise BlockedTopicError.for_topic(topic)
    return redacted


async def _complete_checked(
    request: Request,
    chat_request: ChatCompletionRequest,
    requirement: OutputRequirement,
    policy: RoutePolicy,
    runner: AttemptRunner,
    candidates: Sequence[DeploymentConfig],
    ledger: RequestLedger,
    caller: Caller,
) -> Served[Completion]:
    """A JSON answer, checked before anything is sent, with at most one repair call.

    The provider is called without streaming even for a streaming caller: the whole answer is
    needed before it can be checked, and the checked answer is then replayed as a stream.
    Both calls are billed. The returned body carries the clean JSON and their summed usage.
    """
    team_id = caller.team.team_id
    served = await unless_client_leaves(request, runner.complete(chat_request, candidates))
    ledger.meter(served.deployment, chat_request).record_usage(served.value.usage)
    check = _check_answer(requirement, served.value.body)
    if check is None:
        return served
    if check.is_valid:
        ledger.schema_checked(SchemaResult.VALID)
        SCHEMA_CHECKS.labels(team=team_id, result=SchemaResult.VALID).inc()
        body = _with_content(served.value.body, check.content)
        return Served(served.deployment, Completion(body, served.value.usage))
    if not policy.guardrails.schema_repair:
        _schema_failed(ledger, team_id, check, "repair is turned off for this route")
    repair = repair_request(chat_request, check.content, check.errors)
    fallbacks = [deployment for deployment in candidates if deployment.id != served.deployment.id]
    try:
        repaired = await unless_client_leaves(
            request, runner.complete(repair, [served.deployment, *fallbacks])
        )
    except ClientDisconnectedError:
        raise
    except GatewayError as exc:
        _schema_failed(ledger, team_id, check, "the repair call could not be made", cause=exc)
    ledger.meter(repaired.deployment, repair).record_usage(repaired.value.usage)
    second = _check_answer(requirement, repaired.value.body)
    if second is None:
        return repaired
    if not second.is_valid:
        _schema_failed(ledger, team_id, second, "still invalid after one repair")
    ledger.schema_checked(SchemaResult.REPAIRED)
    SCHEMA_CHECKS.labels(team=team_id, result=SchemaResult.REPAIRED).inc()
    body = _with_content(repaired.value.body, second.content)
    usages = [usage for usage in (served.value.usage, repaired.value.usage) if usage is not None]
    if len(usages) == 2:
        body["usage"] = sum_usage(usages).to_openai()
    return Served(repaired.deployment, Completion(body, repaired.value.usage))


def _check_answer(requirement: OutputRequirement, body: dict[str, Any]) -> OutputCheck | None:
    """The check of a final text answer; None for a tool call, which is not the final answer."""
    choices = body.get("choices") or [{}]
    message = choices[0].get("message") or {}
    if message.get("tool_calls"):
        return None
    content = message.get("content")
    return check_output(requirement, content if isinstance(content, str) else "")


def _with_content(body: dict[str, Any], content: str) -> dict[str, Any]:
    choice = body["choices"][0]
    return {
        **body,
        "choices": [{**choice, "message": {**choice["message"], "content": content}}],
    }


def _schema_failed(
    ledger: RequestLedger,
    team_id: str,
    check: OutputCheck,
    repair: str,
    *,
    cause: BaseException | None = None,
) -> NoReturn:
    ledger.schema_checked(SchemaResult.FAILED)
    SCHEMA_CHECKS.labels(team=team_id, result=SchemaResult.FAILED).inc()
    raise SchemaValidationFailedError.for_errors(
        check.errors[:MAX_REPORTED_ERRORS], repair=repair
    ) from cause


def _cache_keys(
    gateway: Gateway,
    headers: Headers,
    caller: Caller,
    route: str,
    policy: RoutePolicy,
    chat_request: ChatCompletionRequest,
    chaos: frozenset[str],
) -> CacheKeys | None:
    """The keys of this request's answer when it may use the cache, else None."""
    if gateway.cache is None:
        return None
    reason = bypass_reason(
        chat_request,
        policy.cache,
        no_cache=wants_no_cache(headers.get(CACHE_CONTROL_HEADER)),
        chaos=bool(chaos),
    )
    if reason is not None:
        gateway.cache.count_bypass(caller.team.team_id)
        logger.debug("cache_bypassed", reason=reason)
        return None
    return cache_keys(caller.team.team_id, route, policy, chat_request)


def _serve_from_cache(
    hit: CacheHit,
    chat_request: ChatCompletionRequest,
    ledger: RequestLedger,
    admission: Admission,
) -> Response:
    """A cache hit: no provider is called, and the team pays nothing for it."""
    ledger.served_from_cache(hit)
    answer = hit.answer
    completion_id = f"chatcmpl-{ledger.trace_id}"
    created = int(time.time())
    headers = {
        TRACE_ID_HEADER: ledger.trace_id,
        CACHE_HEADER: hit.status,
        "X-Tomato-Attempts": "0",
        **rate_limit_headers(admission),
    }
    if chat_request.stream:
        ledger.first_byte()
        body = replay_answer(
            answer, completion_id, created, include_usage=chat_request.include_usage_in_stream
        )
        return ProviderStreamResponse(body, headers, on_close=ledger.close)
    ledger.close()
    return Response(
        orjson.dumps(answer.to_completion(completion_id, created)),
        media_type="application/json",
        headers=headers,
    )


@router.get("/v1/models")
async def list_models(caller: CallerDep, gateway: GatewayDep) -> Response:
    await gateway.authenticator.ensure_not_revoked(caller.claims)
    catalog = gateway.require_catalog()
    models = [
        {
            "id": deployment.model_id,
            "object": "model",
            "created": 0,
            "owned_by": deployment.provider,
        }
        for deployment in catalog.deployments
        if gateway.providers.has_credentials(deployment.provider)
    ]
    models.extend(
        {"id": name, "object": "model", "created": 0, "owned_by": "tomato"}
        for name in (AUTO_MODEL, *MODEL_ALIASES)
    )
    return Response(orjson.dumps({"object": "list", "data": models}), media_type="application/json")


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(gateway: GatewayDep) -> dict[str, str]:
    try:
        await gateway.redis.ping()
    except RedisError as exc:
        raise ServiceNotReadyError("Redis is not reachable.") from exc
    gateway.require_catalog()
    return {"status": "ready"}


async def _read_chat_request(request: Request, max_bytes: int) -> ChatCompletionRequest:
    declared_length = request.headers.get("content-length")
    if declared_length and declared_length.isdigit() and int(declared_length) > max_bytes:
        raise RequestTooLargeError(f"Request body exceeds {max_bytes} bytes.")
    body = await request.body()
    if len(body) > max_bytes:
        raise RequestTooLargeError(f"Request body exceeds {max_bytes} bytes.")
    try:
        payload = orjson.loads(body)
    except orjson.JSONDecodeError as exc:
        raise InvalidRequestError("Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise InvalidRequestError("Request body must be a JSON object.")
    try:
        return ChatCompletionRequest.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first["loc"])
        raise InvalidRequestError(f"{location}: {first['msg']}", param=location) from exc


def _route_policy(team: TeamConfig, route: str) -> RoutePolicy:
    policy = team.routes.get(route)
    if policy is None:
        raise InvalidRequestError(f"Unknown route '{route[:64]}'.", param=ROUTE_HEADER)
    return policy


async def _admit(
    gateway: Gateway,
    caller: Caller,
    estimate: Estimate,
    eligible: Sequence[DeploymentConfig],
    trace_id: str,
) -> tuple[Admission, HealthSnapshot]:
    """One Redis round trip: the admission script (revocation, rate limit, budget) and the
    provider health reads share a pipeline. Raises 401/429 when the request is refused."""
    try:
        async with gateway.redis.pipeline(transaction=False) as pipe:
            admission_from = await gateway.limits.queue_preflight(
                pipe, caller.team, caller.claims.key_id, estimate, trace_id
            )
            health_from = gateway.breaker.queue_health_reads(
                pipe,
                {deployment.provider for deployment in eligible},
                [deployment.id for deployment in eligible],
            )
            results = await pipe.execute()
    except RedisError as exc:
        logger.warning("breaker_state_unavailable", error=str(exc))
        return gateway.limits.admit_without_redis(caller.team, trace_id, exc), HealthSnapshot()
    return admission_from(results[:1]), health_from(results[1:])


def _outcome_of(exc: BaseException) -> tuple[int, str]:
    """The status code and error code the client receives for `exc` (see `errors.py`)."""
    if isinstance(exc, GatewayError):
        return exc.status_code, exc.code
    if isinstance(exc, RedisError):
        return StateStoreUnavailableError.status_code, StateStoreUnavailableError.code
    if isinstance(exc, asyncio.CancelledError):
        return ClientDisconnectedError.status_code, ClientDisconnectedError.code
    return GatewayError.status_code, GatewayError.code


def _response_headers(
    trace_id: str, deployment: DeploymentConfig, runner: AttemptRunner, admission: Admission
) -> dict[str, str]:
    return {
        TRACE_ID_HEADER: trace_id,
        "X-Tomato-Provider": deployment.provider,
        "X-Tomato-Model": deployment.model_id,
        "X-Tomato-Attempts": str(runner.network_attempts),
        **rate_limit_headers(admission),
    }
