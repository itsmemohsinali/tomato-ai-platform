"""Administration API (`/api/v1`), used by the Admin UI and scripts.

Mounted only when an admin token is configured. Every write is audited by the service it
calls, in the same transaction as the change.
"""

import hmac
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from tomato_common.projection import PromptMessage
from tomato_control.analytics import (
    AnalyticsUnavailableError,
    InvalidCursorError,
    SessionNotFoundError,
    TraceNotFoundError,
)
from tomato_control.api import ControlPlaneDep
from tomato_control.eval_api import add_eval_routes
from tomato_control.evals import (
    DatasetExistsError,
    DatasetNotFoundError,
    EvalRunNotFoundError,
    InvalidDatasetError,
    InvalidEvalRunError,
)
from tomato_control.models import Prompt
from tomato_control.observability_api import add_observability_routes
from tomato_control.prompt_registry import (
    InvalidPromptError,
    PromptExistsError,
    PromptNotFoundError,
    PromptVersionDraft,
    PromptVersionNotFoundError,
    PromptVersionUnchangedError,
)
from tomato_control.provider_api import add_provider_routes
from tomato_control.providers import GatewayUnavailableError, ProviderNotFoundError
from tomato_control.repositories import PromptRows
from tomato_control.services import (
    ApiKeyNotFoundError,
    InvalidRouteError,
    InvalidTopicsError,
    RouteNotFoundError,
    TeamExistsError,
    TeamNotFoundError,
)
from tomato_control.team_api import add_team_routes

ADMIN_ACTOR = "admin"
MAX_AUDIT_PAGE = 200


class AdminAuthError(Exception):
    pass


# Domain errors and the HTTP status and code each maps to: the one place this is decided.
_ERROR_STATUS: dict[type[Exception], tuple[int, str]] = {
    AdminAuthError: (401, "invalid_admin_token"),
    TeamNotFoundError: (404, "team_not_found"),
    TeamExistsError: (409, "team_exists"),
    RouteNotFoundError: (404, "route_not_found"),
    ApiKeyNotFoundError: (404, "api_key_not_found"),
    InvalidRouteError: (422, "invalid_route"),
    InvalidTopicsError: (422, "invalid_topics"),
    PromptNotFoundError: (404, "prompt_not_found"),
    PromptVersionNotFoundError: (404, "prompt_version_not_found"),
    PromptExistsError: (409, "prompt_exists"),
    PromptVersionUnchangedError: (409, "prompt_version_unchanged"),
    InvalidPromptError: (422, "invalid_prompt"),
    DatasetNotFoundError: (404, "dataset_not_found"),
    EvalRunNotFoundError: (404, "eval_run_not_found"),
    DatasetExistsError: (409, "dataset_exists"),
    InvalidDatasetError: (422, "invalid_dataset"),
    InvalidEvalRunError: (422, "invalid_eval_run"),
    TraceNotFoundError: (404, "trace_not_found"),
    SessionNotFoundError: (404, "session_not_found"),
    InvalidCursorError: (422, "invalid_cursor"),
    ProviderNotFoundError: (404, "provider_not_found"),
    GatewayUnavailableError: (503, "gateway_unavailable"),
    AnalyticsUnavailableError: (503, "analytics_unavailable"),
}


def _error_body(code: str, message: str, param: str | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "param": param}}


async def _domain_error(_request: Request, exc: Exception) -> JSONResponse:
    status, code = next(
        mapped for error_type, mapped in _ERROR_STATUS.items() if isinstance(exc, error_type)
    )
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse(_error_body(code, str(exc)), status_code=status, headers=headers)


async def _validation_error(_request: Request, exc: Exception) -> JSONResponse:
    errors = exc.errors() if isinstance(exc, RequestValidationError) else []
    first = errors[0] if errors else {"loc": (), "msg": "Invalid request."}
    location = ".".join(str(part) for part in first["loc"] if part != "body")
    message = f"{location}: {first['msg']}" if location else str(first["msg"])
    return JSONResponse(_error_body("invalid_request", message, location or None), status_code=422)


def require_admin(request: Request) -> str:
    """The acting admin; refuses any request without the configured admin token."""
    expected: bytes = request.app.state.admin_token
    scheme, _, presented = request.headers.get("authorization", "").partition(" ")
    # Constant-time comparison: response timing must not reveal how much of a guess matched.
    if scheme.lower() != "bearer" or not hmac.compare_digest(presented.encode(), expected):
        raise AdminAuthError("A valid admin token is required.")
    return ADMIN_ACTOR


ActorDep = Annotated[str, Depends(require_admin)]


def install_admin_api(app: FastAPI, admin_token: str) -> None:
    app.state.admin_token = admin_token.encode()
    router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_admin)], tags=["admin"])
    _add_routes(router)
    add_eval_routes(router, require_admin)
    add_team_routes(router, require_admin)
    add_observability_routes(router)
    add_provider_routes(router)
    app.include_router(router)
    for error_type in _ERROR_STATUS:
        app.add_exception_handler(error_type, _domain_error)
    app.add_exception_handler(RequestValidationError, _validation_error)


class WhoAmI(BaseModel):
    actor: str


class NewPrompt(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)


class PromptVersionView(BaseModel):
    version: int
    messages: list[PromptMessage]
    variables_schema: dict[str, Any]
    temperature: float | None
    response_format: dict[str, Any] | None
    content_hash: str
    created_at: datetime


class PromptSummary(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    description: str
    latest_version: int | None
    labels: dict[str, int]
    created_at: datetime


class PromptDetail(PromptSummary):
    versions: list[PromptVersionView]


class PromptList(BaseModel):
    prompts: list[PromptSummary]


class LabelTarget(BaseModel):
    version: int = Field(gt=0)


class AuditEntryView(BaseModel):
    id: uuid.UUID
    at: datetime
    actor: str
    action: str
    target_type: str
    target_id: str
    details: dict[str, Any]


class AuditPage(BaseModel):
    entries: list[AuditEntryView]
    # Pass as `before` to get the next (older) page; None on the last page.
    next_before: uuid.UUID | None


def _summary(prompt: Prompt, latest: int | None, labels: dict[str, int]) -> PromptSummary:
    return PromptSummary(
        id=prompt.id,
        team_id=prompt.team_id,
        name=prompt.name,
        description=prompt.description,
        latest_version=latest,
        labels=labels,
        created_at=prompt.created_at,
    )


def _detail(rows: PromptRows) -> PromptDetail:
    latest = rows.versions[-1].version if rows.versions else None
    return PromptDetail(
        **_summary(rows.prompt, latest, rows.labels).model_dump(),
        versions=[
            PromptVersionView.model_validate(version, from_attributes=True)
            for version in rows.versions
        ],
    )


def _add_routes(router: APIRouter) -> None:
    @router.get("/whoami")
    async def whoami(actor: ActorDep) -> WhoAmI:
        return WhoAmI(actor=actor)

    @router.post("/teams/{team_id}/prompts", status_code=201)
    async def create_prompt(
        team_id: uuid.UUID, body: NewPrompt, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> PromptDetail:
        rows = await control_plane.prompts.create_prompt(
            actor, team_id, body.name, body.description
        )
        return _detail(rows)

    @router.get("/teams/{team_id}/prompts")
    async def list_prompts(team_id: uuid.UUID, control_plane: ControlPlaneDep) -> PromptList:
        listed = await control_plane.prompts.list_prompts(team_id)
        return PromptList(prompts=[_summary(*entry) for entry in listed])

    @router.get("/prompts/{prompt_id}")
    async def get_prompt(prompt_id: uuid.UUID, control_plane: ControlPlaneDep) -> PromptDetail:
        return _detail(await control_plane.prompts.get_prompt(prompt_id))

    @router.post("/prompts/{prompt_id}/versions", status_code=201)
    async def add_version(
        prompt_id: uuid.UUID,
        body: PromptVersionDraft,
        control_plane: ControlPlaneDep,
        actor: ActorDep,
    ) -> PromptDetail:
        return _detail(await control_plane.prompts.add_version(actor, prompt_id, body))

    @router.put("/prompts/{prompt_id}/labels/{label}")
    async def set_label(
        prompt_id: uuid.UUID,
        label: str,
        body: LabelTarget,
        control_plane: ControlPlaneDep,
        actor: ActorDep,
    ) -> PromptDetail:
        rows = await control_plane.prompts.set_label(actor, prompt_id, label, body.version)
        return _detail(rows)

    @router.get("/audit")
    async def audit(
        control_plane: ControlPlaneDep,
        limit: Annotated[int, Query(ge=1, le=MAX_AUDIT_PAGE)] = 50,
        before: uuid.UUID | None = None,
    ) -> AuditPage:
        entries = await control_plane.audit.newest(limit, before)
        views = [AuditEntryView.model_validate(entry, from_attributes=True) for entry in entries]
        return AuditPage(entries=views, next_before=views[-1].id if len(views) == limit else None)
