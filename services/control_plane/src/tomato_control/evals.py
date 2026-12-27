"""Eval datasets and runs: import, run creation, resume, the report and the per-item view.

Postgres holds the truth (items, variants, results); `stream:eval` only carries work. A job is
(run, item, variant); the eval worker answers it through the gateway and stores one result per
job, so a lost enqueue or a crashed worker is repaired by `resume`, which enqueues only the
jobs that have no result yet.
"""

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import orjson
import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.ids import new_id
from tomato_common.json_schema import canonical_json, compiled_validator, describe_error
from tomato_control.eval_scoring import Scorer, wilson_interval
from tomato_control.models import (
    Dataset,
    DatasetItem,
    Deployment,
    EvalResult,
    EvalRun,
    EvalVariant,
    Prompt,
    PromptVersion,
)
from tomato_control.paging import Page, offset_of
from tomato_control.repositories import AuditRepository, TeamRepository
from tomato_control.services import TeamNotFoundError

logger = structlog.get_logger(__name__)

EVAL_STREAM = "stream:eval"
EVAL_DEAD_LETTER_STREAM = "stream:eval:dlq"
EVAL_GROUP = "eval-workers"
DATASET_NAME_PATTERN = r"[a-z0-9][a-z0-9-]{0,63}"
MAX_DATASET_ITEMS = 5_000
MAX_DATASET_BYTES = 5_000_000
MAX_RUN_VERSIONS = 4
MAX_RUN_DEPLOYMENTS = 4
# XADDs sent per pipeline round trip when enqueueing a run.
ENQUEUE_CHUNK = 1_000


class DatasetNotFoundError(LookupError):
    pass


class EvalRunNotFoundError(LookupError):
    pass


class DatasetExistsError(ValueError):
    pass


class InvalidDatasetError(ValueError):
    pass


class InvalidEvalRunError(ValueError):
    pass


class DatasetLine(BaseModel):
    """One JSONL line of a dataset file."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    variables: dict[str, Any]
    # Whatever the run's scorer compares against: text, a number or a JSON object.
    expected: Any = None
    tags: list[str] = Field(default_factory=list, max_length=20)


class NewEvalRun(BaseModel):
    dataset_id: uuid.UUID
    prompt_id: uuid.UUID
    versions: list[int] = Field(min_length=1, max_length=MAX_RUN_VERSIONS)
    deployments: list[str] = Field(min_length=1, max_length=MAX_RUN_DEPLOYMENTS)
    scorer: dict[str, Any]


@dataclass(frozen=True, slots=True)
class EvalJob:
    run_id: uuid.UUID
    item_id: uuid.UUID
    variant_id: uuid.UUID

    def fields(self) -> dict[str, str]:
        return {"run": str(self.run_id), "item": str(self.item_id), "variant": str(self.variant_id)}


@dataclass(frozen=True, slots=True)
class VariantReport:
    variant_id: uuid.UUID
    prompt_version: int
    deployment_id: str
    results: int
    passes: int
    errors: int
    accuracy: float | None
    accuracy_low: float
    accuracy_high: float
    p50_latency_ms: float | None
    p95_latency_ms: float | None
    cost_micro_inr: int
    cost_per_item_micro_inr: int | None


@dataclass(frozen=True, slots=True)
class RunReport:
    run: EvalRun
    prompt_name: str
    variants: list[VariantReport]


@dataclass(frozen=True, slots=True)
class ItemResults:
    item: DatasetItem
    results: dict[uuid.UUID, EvalResult]


def parse_dataset(body: bytes) -> list[DatasetLine]:
    """Every line validated before anything is stored; the first bad line names itself."""
    if len(body) > MAX_DATASET_BYTES:
        raise InvalidDatasetError(f"A dataset file can be at most {MAX_DATASET_BYTES} bytes.")
    lines: list[DatasetLine] = []
    for number, raw in enumerate(body.splitlines(), start=1):
        if not raw.strip():
            continue
        if len(lines) == MAX_DATASET_ITEMS:
            raise InvalidDatasetError(f"A dataset can have at most {MAX_DATASET_ITEMS} items.")
        try:
            lines.append(DatasetLine.model_validate(orjson.loads(raw)))
        except orjson.JSONDecodeError as exc:
            raise InvalidDatasetError(f"Line {number} is not valid JSON.") from exc
        except ValidationError as exc:
            first = exc.errors()[0]
            location = ".".join(str(part) for part in first["loc"]) or "line"
            raise InvalidDatasetError(f"Line {number}: {location}: {first['msg']}") from exc
    if not lines:
        raise InvalidDatasetError("The dataset file has no items.")
    return lines


class EvalService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], redis: Redis) -> None:
        self._sessions = sessions
        self._redis = redis

    async def import_dataset(
        self, actor: str, team_id: uuid.UUID, name: str, body: bytes
    ) -> tuple[Dataset, int]:
        if not re.fullmatch(DATASET_NAME_PATTERN, name):
            raise InvalidDatasetError(
                "Dataset names use lower-case letters, digits and '-' (max 64)."
            )
        lines = parse_dataset(body)
        dataset = Dataset(id=new_id(), team_id=team_id, name=name)
        async with self._sessions() as session, session.begin():
            if await TeamRepository(session).get_team(team_id) is None:
                raise TeamNotFoundError(f"Team '{team_id}' does not exist.")
            if await session.scalar(
                select(Dataset.id).where(Dataset.team_id == team_id, Dataset.name == name)
            ):
                raise DatasetExistsError(f"The team already has a dataset named '{name}'.")
            session.add(dataset)
            await session.flush()
            # One multi-row INSERT for the whole file.
            await session.execute(
                insert(DatasetItem),
                [
                    {
                        "id": new_id(),
                        "dataset_id": dataset.id,
                        "variables": line.variables,
                        "expected": line.expected,
                        "tags": line.tags,
                    }
                    for line in lines
                ],
            )
            await AuditRepository(session).record(
                actor,
                "dataset.import",
                "dataset",
                str(dataset.id),
                {"team_id": str(team_id), "name": name, "items": len(lines)},
            )
        return dataset, len(lines)

    async def list_datasets(self, team_id: uuid.UUID) -> list[tuple[Dataset, int]]:
        async with self._sessions() as session:
            if await TeamRepository(session).get_team(team_id) is None:
                raise TeamNotFoundError(f"Team '{team_id}' does not exist.")
            rows = await session.execute(
                select(Dataset, func.count(DatasetItem.id))
                .outerjoin(DatasetItem, DatasetItem.dataset_id == Dataset.id)
                .where(Dataset.team_id == team_id)
                .group_by(Dataset.id)
                .order_by(Dataset.name)
            )
            return [(dataset, count) for dataset, count in rows]

    async def create_run(self, actor: str, request: NewEvalRun) -> tuple[EvalRun, int]:
        """Store the run and its variants, then enqueue its jobs; returns the run and how many
        jobs were enqueued (0 when Redis failed: `resume` enqueues them later)."""
        try:
            scorer = Scorer.parse(request.scorer)
        except ValidationError as exc:
            raise InvalidEvalRunError(f"Invalid scorer: {exc.errors()[0]['msg']}") from exc
        versions, deployments = sorted(set(request.versions)), sorted(set(request.deployments))
        async with self._sessions() as session, session.begin():
            dataset = await session.get(Dataset, request.dataset_id)
            if dataset is None:
                raise DatasetNotFoundError(f"Dataset '{request.dataset_id}' does not exist.")
            prompt = await session.get(Prompt, request.prompt_id)
            if prompt is None or prompt.team_id != dataset.team_id:
                raise InvalidEvalRunError("The prompt must exist and belong to the dataset's team.")
            schemas = await self._version_schemas(session, prompt.id, versions)
            known = set(
                (
                    await session.scalars(
                        select(Deployment.id).where(Deployment.id.in_(deployments))
                    )
                ).all()
            )
            if unknown := [d for d in deployments if d not in known]:
                raise InvalidEvalRunError(f"Unknown deployments: {unknown}.")
            items = (
                await session.execute(
                    select(DatasetItem.id, DatasetItem.variables)
                    .where(DatasetItem.dataset_id == dataset.id)
                    .order_by(DatasetItem.id)
                )
            ).all()
            _check_items_fit(items, schemas)
            run = EvalRun(
                id=new_id(),
                team_id=dataset.team_id,
                dataset_id=dataset.id,
                prompt_id=prompt.id,
                scorer=scorer.config.model_dump(),
                status="queued",
                expected_results=len(items) * len(versions) * len(deployments),
            )
            session.add(run)
            await session.flush()
            session.add_all(
                EvalVariant(id=new_id(), run_id=run.id, prompt_version=v, deployment_id=d)
                for v in versions
                for d in deployments
            )
            await AuditRepository(session).record(
                actor,
                "eval_run.create",
                "eval_run",
                str(run.id),
                {"versions": versions, "deployments": deployments, "items": len(items)},
            )
        return run, await self._enqueue_missing(run.id)

    async def resume(self, actor: str, run_id: uuid.UUID) -> int:
        """Enqueue every job of the run that has no result yet; returns how many."""
        async with self._sessions() as session, session.begin():
            run = await session.get(EvalRun, run_id)
            if run is None:
                raise EvalRunNotFoundError(f"Eval run '{run_id}' does not exist.")
            await AuditRepository(session).record(actor, "eval_run.resume", "eval_run", str(run_id))
        return await self._enqueue_missing(run_id)

    async def report(self, run_id: uuid.UUID) -> RunReport:
        """Per-variant numbers from one aggregate query over the run's results."""
        async with self._sessions() as session:
            found = (
                await session.execute(
                    select(EvalRun, Prompt.name)
                    .join(Prompt, Prompt.id == EvalRun.prompt_id)
                    .where(EvalRun.id == run_id)
                )
            ).first()
            if found is None:
                raise EvalRunNotFoundError(f"Eval run '{run_id}' does not exist.")
            run, prompt_name = found
            succeeded = EvalResult.error.is_(None)
            rows = await session.execute(
                select(
                    EvalVariant.id,
                    EvalVariant.prompt_version,
                    EvalVariant.deployment_id,
                    func.count(EvalResult.item_id),
                    func.coalesce(func.sum(EvalResult.score), 0),
                    func.count(EvalResult.item_id).filter(EvalResult.error.is_not(None)),
                    func.percentile_cont(0.5).within_group(EvalResult.latency_ms).filter(succeeded),
                    func.percentile_cont(0.95)
                    .within_group(EvalResult.latency_ms)
                    .filter(succeeded),
                    func.coalesce(func.sum(EvalResult.cost_micro_inr), 0),
                )
                .outerjoin(
                    EvalResult,
                    (EvalResult.run_id == EvalVariant.run_id)
                    & (EvalResult.variant_id == EvalVariant.id),
                )
                .where(EvalVariant.run_id == run_id)
                .group_by(EvalVariant.id)
                .order_by(EvalVariant.prompt_version, EvalVariant.deployment_id)
            )
            variants = [_variant_report(*row) for row in rows]
        return RunReport(run=run, prompt_name=prompt_name, variants=variants)

    async def items(self, run_id: uuid.UUID, limit: int, page: int = 1) -> Page[ItemResults]:
        """A page of the run's items, each with every variant's result; a fixed number of
        queries."""
        async with self._sessions() as session:
            run = await session.get(EvalRun, run_id)
            if run is None:
                raise EvalRunNotFoundError(f"Eval run '{run_id}' does not exist.")
            of_run = DatasetItem.dataset_id == run.dataset_id
            items = (
                await session.scalars(
                    select(DatasetItem)
                    .where(of_run)
                    .order_by(DatasetItem.id)
                    .limit(limit)
                    .offset(offset_of(page, limit))
                )
            ).all()
            total = await session.execute(
                select(func.count()).select_from(DatasetItem).where(of_run)
            )
            results = await session.scalars(
                select(EvalResult).where(
                    EvalResult.run_id == run_id,
                    EvalResult.item_id.in_([item.id for item in items]),
                )
            )
            by_item: dict[uuid.UUID, dict[uuid.UUID, EvalResult]] = {item.id: {} for item in items}
            for result in results:
                by_item[result.item_id][result.variant_id] = result
            return Page([ItemResults(item, by_item[item.id]) for item in items], total.scalar_one())

    async def list_runs(
        self, team_id: uuid.UUID, limit: int, page: int = 1
    ) -> Page[tuple[EvalRun, str]]:
        async with self._sessions() as session:
            if await TeamRepository(session).get_team(team_id) is None:
                raise TeamNotFoundError(f"Team '{team_id}' does not exist.")
            runs = await session.execute(
                select(EvalRun, Prompt.name)
                .join(Prompt, Prompt.id == EvalRun.prompt_id)
                .where(EvalRun.team_id == team_id)
                .order_by(EvalRun.id.desc())
                .limit(limit)
                .offset(offset_of(page, limit))
            )
            total = await session.execute(
                select(func.count()).select_from(EvalRun).where(EvalRun.team_id == team_id)
            )
            return Page([(run, name) for run, name in runs], total.scalar_one())

    @staticmethod
    async def _version_schemas(
        session: AsyncSession, prompt_id: uuid.UUID, versions: Sequence[int]
    ) -> dict[int, dict[str, Any]]:
        rows = await session.execute(
            select(PromptVersion.version, PromptVersion.variables_schema).where(
                PromptVersion.prompt_id == prompt_id, PromptVersion.version.in_(versions)
            )
        )
        schemas = dict(rows.all())
        if missing := [v for v in versions if v not in schemas]:
            raise InvalidEvalRunError(f"The prompt has no versions {missing}.")
        return schemas

    async def _enqueue_missing(self, run_id: uuid.UUID) -> int:
        async with self._sessions() as session:
            jobs = [
                EvalJob(run_id, item_id, variant_id)
                for item_id, variant_id in await _jobs_without_result(session, run_id)
            ]
        try:
            for start in range(0, len(jobs), ENQUEUE_CHUNK):
                async with self._redis.pipeline(transaction=False) as pipe:
                    for job in jobs[start : start + ENQUEUE_CHUNK]:
                        pipe.xadd(EVAL_STREAM, job.fields())  # type: ignore[arg-type]
                    await pipe.execute()
        except RedisError as exc:
            # The run stays as stored; `resume` enqueues whatever is still missing.
            logger.warning("eval_enqueue_failed", run_id=str(run_id), error=str(exc))
            return 0
        return len(jobs)


async def _jobs_without_result(
    session: AsyncSession, run_id: uuid.UUID
) -> Sequence[tuple[uuid.UUID, uuid.UUID]]:
    rows = await session.execute(
        select(DatasetItem.id, EvalVariant.id)
        .join(EvalRun, EvalRun.dataset_id == DatasetItem.dataset_id)
        .join(EvalVariant, EvalVariant.run_id == EvalRun.id)
        .where(EvalRun.id == run_id)
        .where(
            ~select(EvalResult.item_id)
            .where(
                EvalResult.run_id == run_id,
                EvalResult.item_id == DatasetItem.id,
                EvalResult.variant_id == EvalVariant.id,
            )
            .exists()
        )
        .order_by(DatasetItem.id, EvalVariant.id)
    )
    return [(item_id, variant_id) for item_id, variant_id in rows]


def _check_items_fit(
    items: Sequence[tuple[uuid.UUID, dict[str, Any]]], schemas: dict[int, dict[str, Any]]
) -> None:
    """Refuse a run whose items would fail every call: their variables must fit each version."""
    if not items:
        raise InvalidEvalRunError("The dataset has no items.")
    for version, schema in sorted(schemas.items()):
        validator = compiled_validator(canonical_json(schema))
        for number, (_, variables) in enumerate(items, start=1):
            if error := next(iter(validator.iter_errors(variables)), None):
                raise InvalidEvalRunError(
                    f"Item {number} does not fit version {version}: {describe_error(error)}"
                )


def _variant_report(
    variant_id: uuid.UUID,
    prompt_version: int,
    deployment_id: str,
    results: int,
    passes: float,
    errors: int,
    p50: float | None,
    p95: float | None,
    cost: int,
) -> VariantReport:
    passed = round(passes)
    low, high = wilson_interval(passed, results)
    return VariantReport(
        variant_id=variant_id,
        prompt_version=prompt_version,
        deployment_id=deployment_id,
        results=results,
        passes=passed,
        errors=errors,
        accuracy=passed / results if results else None,
        accuracy_low=low,
        accuracy_high=high,
        p50_latency_ms=p50,
        p95_latency_ms=p95,
        cost_micro_inr=int(cost),
        cost_per_item_micro_inr=-(-int(cost) // results) if results else None,
    )
