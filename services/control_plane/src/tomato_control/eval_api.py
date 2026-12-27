"""Eval endpoints of the admin API: datasets, runs, the report and the per-item view."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from tomato_control.api import ControlPlaneDep
from tomato_control.evals import (
    DATASET_NAME_PATTERN,
    MAX_DATASET_BYTES,
    InvalidDatasetError,
    NewEvalRun,
    VariantReport,
)
from tomato_control.models import EvalRun

MAX_ITEMS_PAGE = 100
MAX_RUNS_PAGE = 100


class DatasetView(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    items: int
    created_at: datetime


class DatasetList(BaseModel):
    datasets: list[DatasetView]


class EvalRunView(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    dataset_id: uuid.UUID
    prompt_id: uuid.UUID
    prompt_name: str
    scorer: dict[str, Any]
    status: str
    expected_results: int
    created_at: datetime
    finished_at: datetime | None


class CreatedEvalRun(EvalRunView):
    # 0 when the jobs could not be queued; `POST .../resume` queues them.
    enqueued: int


class EvalRunList(BaseModel):
    runs: list[EvalRunView]
    # Pass as `before` to get the next (older) page; None on the last page.
    next_before: uuid.UUID | None


class VariantView(BaseModel):
    variant_id: uuid.UUID
    prompt_version: int
    deployment_id: str
    results: int
    passes: int
    errors: int
    accuracy: float | None
    # 95% Wilson score interval of the accuracy.
    accuracy_low: float
    accuracy_high: float
    p50_latency_ms: float | None
    p95_latency_ms: float | None
    cost_micro_inr: int
    cost_per_item_micro_inr: int | None
    error_rate: float | None


class EvalReport(EvalRunView):
    completed_results: int
    variants: list[VariantView]


class ResultView(BaseModel):
    output: str
    score: float
    latency_ms: int
    cost_micro_inr: int
    served_model: str
    error: str | None
    trace_id: str | None


class ItemView(BaseModel):
    item_id: uuid.UUID
    variables: dict[str, Any]
    expected: Any
    tags: list[str]
    # Keyed by variant id.
    results: dict[uuid.UUID, ResultView]


class ItemPage(BaseModel):
    items: list[ItemView]
    next_after: uuid.UUID | None


class Resumed(BaseModel):
    enqueued: int


def _run_view(run: EvalRun, prompt_name: str) -> dict[str, Any]:
    return {
        "id": run.id,
        "team_id": run.team_id,
        "dataset_id": run.dataset_id,
        "prompt_id": run.prompt_id,
        "prompt_name": prompt_name,
        "scorer": run.scorer,
        "status": run.status,
        "expected_results": run.expected_results,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
    }


def _variant_view(variant: VariantReport) -> VariantView:
    return VariantView(
        variant_id=variant.variant_id,
        prompt_version=variant.prompt_version,
        deployment_id=variant.deployment_id,
        results=variant.results,
        passes=variant.passes,
        errors=variant.errors,
        accuracy=variant.accuracy,
        accuracy_low=variant.accuracy_low,
        accuracy_high=variant.accuracy_high,
        p50_latency_ms=variant.p50_latency_ms,
        p95_latency_ms=variant.p95_latency_ms,
        cost_micro_inr=variant.cost_micro_inr,
        cost_per_item_micro_inr=variant.cost_per_item_micro_inr,
        error_rate=variant.errors / variant.results if variant.results else None,
    )


def add_eval_routes(router: APIRouter, actor_dep: Any) -> None:
    ActorDep = Annotated[str, Depends(actor_dep)]  # noqa: N806 - a type alias

    @router.post("/teams/{team_id}/datasets", status_code=201)
    async def import_dataset(
        team_id: uuid.UUID,
        name: Annotated[str, Query(pattern=f"^{DATASET_NAME_PATTERN}$")],
        request: Request,
        control_plane: ControlPlaneDep,
        actor: ActorDep,
    ) -> DatasetView:
        """Body: JSONL, one `{"variables": {...}, "expected": ..., "tags": [...]}` per line."""
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_DATASET_BYTES:
            raise InvalidDatasetError(f"A dataset file can be at most {MAX_DATASET_BYTES} bytes.")
        dataset, items = await control_plane.evals.import_dataset(
            actor, team_id, name, await request.body()
        )
        return DatasetView(
            id=dataset.id,
            team_id=dataset.team_id,
            name=dataset.name,
            items=items,
            created_at=dataset.created_at,
        )

    @router.get("/teams/{team_id}/datasets")
    async def list_datasets(team_id: uuid.UUID, control_plane: ControlPlaneDep) -> DatasetList:
        listed = await control_plane.evals.list_datasets(team_id)
        return DatasetList(
            datasets=[
                DatasetView(
                    id=dataset.id,
                    team_id=dataset.team_id,
                    name=dataset.name,
                    items=items,
                    created_at=dataset.created_at,
                )
                for dataset, items in listed
            ]
        )

    @router.post("/eval-runs", status_code=201)
    async def create_run(
        body: NewEvalRun, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> CreatedEvalRun:
        run, enqueued = await control_plane.evals.create_run(actor, body)
        report = await control_plane.evals.report(run.id)
        return CreatedEvalRun(**_run_view(report.run, report.prompt_name), enqueued=enqueued)

    @router.get("/teams/{team_id}/eval-runs")
    async def list_runs(
        team_id: uuid.UUID,
        control_plane: ControlPlaneDep,
        limit: Annotated[int, Query(ge=1, le=MAX_RUNS_PAGE)] = 20,
        before: uuid.UUID | None = None,
    ) -> EvalRunList:
        runs = await control_plane.evals.list_runs(team_id, limit, before)
        return EvalRunList(
            runs=[EvalRunView(**_run_view(run, name)) for run, name in runs],
            next_before=runs[-1][0].id if len(runs) == limit else None,
        )

    @router.get("/eval-runs/{run_id}")
    async def report(run_id: uuid.UUID, control_plane: ControlPlaneDep) -> EvalReport:
        found = await control_plane.evals.report(run_id)
        return EvalReport(
            **_run_view(found.run, found.prompt_name),
            completed_results=sum(variant.results for variant in found.variants),
            variants=[_variant_view(variant) for variant in found.variants],
        )

    @router.get("/eval-runs/{run_id}/items")
    async def items(
        run_id: uuid.UUID,
        control_plane: ControlPlaneDep,
        limit: Annotated[int, Query(ge=1, le=MAX_ITEMS_PAGE)] = 20,
        after: uuid.UUID | None = None,
    ) -> ItemPage:
        page = await control_plane.evals.items(run_id, limit, after)
        views = [
            ItemView(
                item_id=entry.item.id,
                variables=entry.item.variables,
                expected=entry.item.expected,
                tags=entry.item.tags,
                results={
                    variant_id: ResultView.model_validate(result, from_attributes=True)
                    for variant_id, result in entry.results.items()
                },
            )
            for entry in page
        ]
        return ItemPage(items=views, next_after=views[-1].item_id if len(views) == limit else None)

    @router.post("/eval-runs/{run_id}/resume")
    async def resume(run_id: uuid.UUID, control_plane: ControlPlaneDep, actor: ActorDep) -> Resumed:
        return Resumed(enqueued=await control_plane.evals.resume(actor, run_id))
