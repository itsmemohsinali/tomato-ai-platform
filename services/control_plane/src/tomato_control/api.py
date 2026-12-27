from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from tomato_common.ids import new_id
from tomato_common.money import inr_to_micro_inr
from tomato_control.analytics import Analytics
from tomato_control.evals import EvalService
from tomato_control.prompt_registry import PromptService
from tomato_control.providers import ProviderService
from tomato_control.services import (
    MAX_BLOCKED_TOPICS,
    MAX_TOPIC_CHARS,
    TEST_HOOK_ACTOR,
    AuditService,
    CatalogService,
    NewTeam,
    TeamService,
)

TopicName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TOPIC_CHARS)
]


@dataclass(frozen=True, slots=True)
class ControlPlane:
    engine: AsyncEngine
    redis: Redis
    teams: TeamService
    catalog: CatalogService
    prompts: PromptService
    audit: AuditService
    evals: EvalService
    analytics: Analytics
    providers: ProviderService


def get_control_plane(request: Request) -> ControlPlane:
    control_plane: ControlPlane = request.app.state.control_plane
    return control_plane


ControlPlaneDep = Annotated[ControlPlane, Depends(get_control_plane)]


health_router = APIRouter(prefix="/api")


@health_router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@health_router.get("/readyz")
async def readyz(control_plane: ControlPlaneDep) -> dict[str, str]:
    try:
        async with control_plane.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        await control_plane.redis.ping()
    except (SQLAlchemyError, RedisError) as exc:
        raise HTTPException(status_code=503, detail="A dependency is not reachable.") from exc
    return {"status": "ready"}


eval_router = APIRouter(prefix="/api/eval", tags=["test hooks"])


class EvalTeamRequest(BaseModel):
    rpm: int | None = Field(default=None, ge=1, le=1_000_000)
    budget_inr: Decimal | None = Field(default=None, ge=0, le=1_000_000_000)
    blocked_topics: list[TopicName] = Field(default_factory=list, max_length=MAX_BLOCKED_TOPICS)


class EvalTeamResponse(BaseModel):
    api_key: str


class ProvidersResponse(BaseModel):
    providers: list[str]


@eval_router.post("/team", status_code=201)
async def create_eval_team(
    control_plane: ControlPlaneDep,
    body: Annotated[EvalTeamRequest | None, Body()] = None,
) -> EvalTeamResponse:
    request = body or EvalTeamRequest()
    suffix = new_id().hex[-12:]
    api_key = (
        await control_plane.teams.create_team_with_key(
            TEST_HOOK_ACTOR,
            NewTeam(
                name=f"Eval team {suffix}",
                slug=f"eval-{suffix}",
                key_name="eval",
                rpm_limit=request.rpm,
                budget_micro_inr=(
                    inr_to_micro_inr(request.budget_inr) if request.budget_inr is not None else None
                ),
                blocked_topics=request.blocked_topics,
            ),
        )
    ).api_key
    return EvalTeamResponse(api_key=api_key)


@eval_router.get("/providers")
async def list_providers(
    control_plane: ControlPlaneDep,
) -> ProvidersResponse:
    return ProvidersResponse(providers=await control_plane.catalog.routable_provider_names())
