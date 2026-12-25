"""Eval worker: answers `stream:eval` jobs through the gateway and stores the scored results.

Calls go through the gateway as the team that owns the run, with a short-lived key the worker
signs for that run (never stored; key id `eval-<run id>`). The gateway therefore resolves the
team's own prompt, and every eval call is traced, costed, guarded and budgeted like the
team's other traffic. Delivery is at least once; the result's
primary key makes a redelivered job a no-op, and a job that already has a result is skipped
before any call is made.
"""

import asyncio
import socket
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import orjson
import structlog
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import case, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.api_keys import ApiKeyClaims, ApiKeySigner
from tomato_common.projection import CATALOG_KEY, CatalogConfig, DeploymentConfig
from tomato_common.streams import (
    ConsumerOptions,
    StoreUnavailableError,
    StreamConsumer,
    StreamMessage,
)
from tomato_control.eval_scoring import Scorer
from tomato_control.evals import EVAL_DEAD_LETTER_STREAM, EVAL_GROUP, EVAL_STREAM
from tomato_control.models import DatasetItem, EvalResult, EvalRun, EvalVariant, Prompt, Team

logger = structlog.get_logger(__name__)

# Gateway answers that mean "busy, try again", not "this variant failed".
_RETRY_LATER = frozenset({"rate_limit_exceeded", "service_not_ready", "state_store_unavailable"})
MAX_STORED_OUTPUT_CHARS = 20_000
KEY_RENEW_MARGIN = timedelta(minutes=1)


class EvalWorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TOMATO_", env_nested_delimiter="__", extra="ignore", frozen=True
    )

    database_url: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato"
    redis_state_url: str = "redis://localhost:6379/0"
    redis_timeout_s: float = Field(default=5.0, gt=0)
    eval_gateway_url: str = "http://localhost:8000"
    # The control plane's signing key: the worker signs a short-lived key per run.
    jwt_issuer: str = "tomato-control-plane"
    jwt_signing_key_id: str
    jwt_private_key: SecretStr
    eval_key_lifetime_s: int = Field(default=900, ge=120)
    # Gateway calls in flight at once, per worker.
    eval_concurrency: int = Field(default=8, gt=0, le=64)
    eval_call_timeout_s: float = Field(default=120.0, gt=0)
    # Unique per running worker; the container hostname is.
    consumer_name: str = Field(default_factory=socket.gethostname, min_length=1)
    # Small batches: each job is a model call. A job unacknowledged for 5 minutes belongs to a
    # worker that died, and is claimed by another.
    eval_stream: ConsumerOptions = Field(
        default_factory=lambda: ConsumerOptions(batch_size=16, claim_idle_ms=300_000)
    )
    log_level: str = "INFO"
    log_json: bool = True


class GatewayBusyError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Job:
    message_id: str
    run_id: uuid.UUID
    item_id: uuid.UUID
    variant_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class _Context:
    """What one job needs, loaded for the whole batch in three queries."""

    # run id -> (run, prompt name, org id)
    runs: Mapping[uuid.UUID, tuple[EvalRun, str, uuid.UUID]]
    variants: Mapping[uuid.UUID, EvalVariant]
    items: Mapping[uuid.UUID, DatasetItem]


class EvalWorker(StreamConsumer):
    def __init__(
        self,
        redis: Redis,
        sessions: async_sessionmaker[AsyncSession],
        gateway: httpx.AsyncClient,
        *,
        signer: ApiKeySigner,
        key_lifetime: timedelta,
        consumer: str,
        options: ConsumerOptions,
        concurrency: int,
    ) -> None:
        super().__init__(
            redis,
            stream=EVAL_STREAM,
            group=EVAL_GROUP,
            consumer=consumer,
            dead_letter_stream=EVAL_DEAD_LETTER_STREAM,
            options=options,
        )
        self._state = redis
        self._sessions = sessions
        self._gateway = gateway
        self._signer = signer
        self._key_lifetime = key_lifetime
        self._keys: dict[uuid.UUID, tuple[str, datetime]] = {}
        self._slots = asyncio.Semaphore(concurrency)

    async def handle_batch(self, messages: Sequence[StreamMessage]) -> Mapping[str, str]:
        jobs, rejected = _parse(messages)
        try:
            context = await self._load(jobs)
            done = await self._answered(jobs)
        except (OperationalError, InterfaceError, OSError) as exc:
            raise StoreUnavailableError(str(exc)) from exc
        deployments = await self._deployments()
        todo: list[_Job] = []
        for job in jobs:
            if job.run_id not in context.runs or job.variant_id not in context.variants:
                rejected[job.message_id] = "unknown run or variant"
            elif job.item_id not in context.items:
                rejected[job.message_id] = "unknown item"
            elif (job.item_id, job.variant_id) not in done.get(job.run_id, set()):
                todo.append(job)
        outcomes = await asyncio.gather(
            *(self._answer(job, context, deployments) for job in todo), return_exceptions=True
        )
        await self._store([outcome for outcome in outcomes if isinstance(outcome, dict)])
        # Stored results are kept either way; the retried batch skips them.
        failures = [o for o in outcomes if isinstance(o, BaseException)]
        if unexpected := [o for o in failures if not isinstance(o, GatewayBusyError)]:
            # Left pending: redelivered later, and dead-lettered if it keeps failing.
            raise unexpected[0]
        if failures:
            # Busy is not this job's fault: retried in place, never dead-lettered.
            raise StoreUnavailableError(f"gateway busy or unreachable: {failures[0]}")
        return rejected

    async def _load(self, jobs: Sequence[_Job]) -> _Context:
        async with self._sessions() as session:
            runs = await session.execute(
                select(EvalRun, Prompt.name, Team.org_id)
                .join(Prompt, Prompt.id == EvalRun.prompt_id)
                .join(Team, Team.id == EvalRun.team_id)
                .where(EvalRun.id.in_({job.run_id for job in jobs}))
            )
            variants = await session.scalars(
                select(EvalVariant).where(EvalVariant.id.in_({job.variant_id for job in jobs}))
            )
            items = await session.scalars(
                select(DatasetItem).where(DatasetItem.id.in_({job.item_id for job in jobs}))
            )
            return _Context(
                runs={run.id: (run, name, org_id) for run, name, org_id in runs},
                variants={variant.id: variant for variant in variants},
                items={item.id: item for item in items},
            )

    async def _answered(
        self, jobs: Sequence[_Job]
    ) -> dict[uuid.UUID, set[tuple[uuid.UUID, uuid.UUID]]]:
        keys = [(job.run_id, job.item_id, job.variant_id) for job in jobs]
        if not keys:
            return {}
        async with self._sessions() as session:
            rows = await session.execute(
                select(EvalResult.run_id, EvalResult.item_id, EvalResult.variant_id).where(
                    tuple_(EvalResult.run_id, EvalResult.item_id, EvalResult.variant_id).in_(keys)
                )
            )
        answered: dict[uuid.UUID, set[tuple[uuid.UUID, uuid.UUID]]] = {}
        for run_id, item_id, variant_id in rows:
            answered.setdefault(run_id, set()).add((item_id, variant_id))
        return answered

    async def _deployments(self) -> dict[str, DeploymentConfig]:
        """The deployments and prices the gateway bills with, read once per batch from the
        published catalog."""
        try:
            raw = await self._state.get(CATALOG_KEY)
        except RedisError as exc:
            raise StoreUnavailableError(str(exc)) from exc
        if raw is None:
            raise StoreUnavailableError("the catalog is not published yet")
        catalog = CatalogConfig.model_validate_json(raw)
        return {deployment.id: deployment for deployment in catalog.deployments}

    async def _answer(
        self, job: _Job, context: _Context, deployments: Mapping[str, DeploymentConfig]
    ) -> dict[str, Any]:
        run, prompt_name, org_id = context.runs[job.run_id]
        variant = context.variants[job.variant_id]
        item = context.items[job.item_id]
        headers = {
            "Authorization": f"Bearer {self._key_for(run, org_id)}",
            "X-Tomato-Prompt": f"{prompt_name}@v{variant.prompt_version}",
            # A cached answer would hide the model's real latency and cost.
            "X-Tomato-Cache-Control": "no-cache",
            "X-Tomato-Session-Id": f"eval-{run.id}",
        }
        body = {"model": variant.deployment_id, "messages": [], "tomato_variables": item.variables}
        async with self._slots:
            started = time.monotonic()
            try:
                response = await self._gateway.post(
                    "/v1/chat/completions", content=orjson.dumps(body), headers=headers
                )
            except httpx.TimeoutException:
                return _result(job, _elapsed_ms(started), error="timeout")
            except httpx.TransportError as exc:
                raise GatewayBusyError(str(exc)) from exc
            latency_ms = _elapsed_ms(started)
        scorer = Scorer.parse(run.scorer)
        deployment = deployments.get(variant.deployment_id)
        return _from_response(job, response, latency_ms, deployment, scorer, item.expected)

    def _key_for(self, run: EvalRun, org_id: uuid.UUID) -> str:
        """The run's key, re-signed when less than a minute of it is left."""
        now = datetime.now(UTC)
        cached = self._keys.get(run.id)
        if cached is not None and cached[1] - now > KEY_RENEW_MARGIN:
            return cached[0]
        claims = ApiKeyClaims(key_id=f"eval-{run.id}", org_id=str(org_id), team_id=str(run.team_id))
        key = self._signer.issue(claims, issued_at=now, lifetime=self._key_lifetime)
        self._keys[run.id] = (key, now + self._key_lifetime)
        return key

    async def _store(self, results: Sequence[dict[str, Any]]) -> None:
        if not results:
            return
        run_ids = sorted({result["run_id"] for result in results})
        try:
            async with self._sessions() as session, session.begin():
                # Locked in id order: two workers finishing the same run's last jobs are
                # serialised, so one of them always sees the full count and marks it done.
                await session.execute(
                    select(EvalRun.id)
                    .where(EvalRun.id.in_(run_ids))
                    .order_by(EvalRun.id)
                    .with_for_update()
                )
                await session.execute(insert(EvalResult).on_conflict_do_nothing(), results)
                stored = (
                    select(func.count())
                    .select_from(EvalResult)
                    .where(EvalResult.run_id == EvalRun.id)
                    .scalar_subquery()
                )
                changed = await session.execute(
                    update(EvalRun)
                    .where(EvalRun.id.in_(run_ids), EvalRun.status != "done")
                    .values(
                        status=case((stored >= EvalRun.expected_results, "done"), else_="running"),
                        finished_at=case((stored >= EvalRun.expected_results, func.now())),
                    )
                    .returning(EvalRun.id, EvalRun.status)
                    .execution_options(synchronize_session=False)
                )
                finished = [str(run_id) for run_id, status in changed if status == "done"]
        except (OperationalError, InterfaceError, OSError) as exc:
            raise StoreUnavailableError(str(exc)) from exc
        for run_id in finished:
            logger.info("eval_run_finished", run_id=run_id)


def _parse(messages: Sequence[StreamMessage]) -> tuple[list[_Job], dict[str, str]]:
    jobs: list[_Job] = []
    rejected: dict[str, str] = {}
    for message in messages:
        try:
            jobs.append(
                _Job(
                    message.id,
                    uuid.UUID(message.fields[b"run"].decode()),
                    uuid.UUID(message.fields[b"item"].decode()),
                    uuid.UUID(message.fields[b"variant"].decode()),
                )
            )
        except (KeyError, ValueError, UnicodeDecodeError):
            rejected[message.id] = "not an eval job"
    return jobs, rejected


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _result(job: _Job, latency_ms: int, **fields: Any) -> dict[str, Any]:
    """An `eval_results` row; a failed call keeps the defaults: no output, score 0."""
    return {
        "run_id": job.run_id,
        "item_id": job.item_id,
        "variant_id": job.variant_id,
        "output": "",
        "score": 0.0,
        "latency_ms": latency_ms,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cost_micro_inr": 0,
        "served_model": "",
        "error": None,
        "trace_id": None,
        **fields,
    }


def _from_response(
    job: _Job,
    response: httpx.Response,
    latency_ms: int,
    deployment: DeploymentConfig | None,
    scorer: Scorer,
    expected: Any,
) -> dict[str, Any]:
    trace_id = response.headers.get("X-Tomato-Trace-Id")
    payload = _json(response)
    if response.status_code != 200:
        code = str((payload.get("error") or {}).get("code", ""))
        if code in _RETRY_LATER:
            raise GatewayBusyError(code)
        error = f"{response.status_code} {code or 'error'}"
        return _result(job, latency_ms, trace_id=trace_id, error=error)
    provider = response.headers.get("X-Tomato-Provider", "")
    model = response.headers.get("X-Tomato-Model", "")
    usage = payload.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    choices = payload.get("choices") or [{}]
    output = str(((choices[0] or {}).get("message") or {}).get("content") or "")
    answered = _result(
        job,
        latency_ms,
        trace_id=trace_id,
        served_model=f"{provider}/{model}",
        output=output[:MAX_STORED_OUTPUT_CHARS],
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_micro_inr=(
            deployment.prices.cost_micro_inr(prompt_tokens, completion_tokens, cached)
            if deployment
            else 0
        ),
    )
    if deployment is None or (provider, model) != (deployment.provider, deployment.model_id):
        # Comparing models is the point: an answer from another model must not count.
        return {**answered, "error": f"served by {provider}/{model}"}
    return {**answered, "score": scorer.score(output, expected)}


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = orjson.loads(response.content)
    except orjson.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}
