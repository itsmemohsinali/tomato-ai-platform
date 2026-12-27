"""Team endpoints of the admin API: teams, their API keys, budgets, limits, topics and routes."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field, StringConstraints

from tomato_common.money import inr_to_micro_inr
from tomato_common.projection import BudgetPolicy, RoutePolicy
from tomato_control.api import ControlPlaneDep, TopicName
from tomato_control.models import ApiKey
from tomato_control.projection import budget_policy, route_policy
from tomato_control.services import (
    MAX_BLOCKED_TOPICS,
    IssuedKey,
    NewTeam,
    TeamOverview,
    slug_of,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
MAX_TEAMS_PAGE = 100
PageLimit = Annotated[int, Query(ge=1, le=MAX_TEAMS_PAGE)]
Search = Annotated[str, Query(max_length=200)]
RpmLimit = Annotated[int, Field(ge=1, le=1_000_000)]


class KeyView(BaseModel):
    id: uuid.UUID
    team_id: uuid.UUID
    name: str
    # Only the last characters are kept: the key itself is shown once and never stored.
    last4: str
    rpm_limit: int | None
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None


class TeamView(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    is_active: bool
    created_at: datetime
    budget: BudgetPolicy | None
    blocked_topics: list[str]
    routes: dict[str, RoutePolicy]
    keys: list[KeyView]


class TeamList(BaseModel):
    teams: list[TeamView]
    # Pass as `after` to get the next page; None on the last page.
    next_after: uuid.UUID | None


class TeamName(BaseModel):
    id: uuid.UUID
    name: str


class TeamNames(BaseModel):
    teams: list[TeamName]


class NewTeamRequest(BaseModel):
    name: Name
    rpm_limit: RpmLimit | None = None
    budget_inr: Decimal | None = Field(default=None, ge=0, le=1_000_000_000)
    blocked_topics: list[TopicName] = Field(default_factory=list, max_length=MAX_BLOCKED_TOPICS)


class NewKeyRequest(BaseModel):
    name: Name
    rpm_limit: RpmLimit | None = None


class IssuedKeyView(BaseModel):
    team_id: uuid.UUID
    key_id: uuid.UUID
    # Shown in this response only; it cannot be retrieved again.
    api_key: str


class CreatedTeam(IssuedKeyView):
    team: TeamView


class RpmRequest(BaseModel):
    # None removes the limit.
    rpm_limit: RpmLimit | None


class TopicsRequest(BaseModel):
    topics: list[TopicName] = Field(max_length=MAX_BLOCKED_TOPICS)


class DeploymentView(BaseModel):
    id: str
    provider: str
    model: str
    tier: str
    quality_score: float


class DeploymentList(BaseModel):
    deployments: list[DeploymentView]


def _key_view(key: ApiKey) -> KeyView:
    return KeyView.model_validate(key, from_attributes=True)


def _team_view(overview: TeamOverview) -> TeamView:
    team, policies = overview.team, overview.policies
    return TeamView(
        id=team.id,
        name=team.name,
        slug=team.slug,
        is_active=team.is_active,
        created_at=team.created_at,
        budget=budget_policy(policies.budget) if policies.budget else None,
        blocked_topics=sorted(policies.blocked_topics, key=str.casefold),
        routes={route.name: route_policy(route) for route in policies.routes},
        keys=[_key_view(key) for key in overview.keys],
    )


def _issued(issued: IssuedKey) -> dict[str, Any]:
    return {"team_id": issued.team_id, "key_id": issued.key_id, "api_key": issued.api_key}


def add_team_routes(router: APIRouter, actor_dep: Any) -> None:
    ActorDep = Annotated[str, Depends(actor_dep)]  # noqa: N806 - a type alias

    @router.get("/teams")
    async def list_teams(
        control_plane: ControlPlaneDep,
        limit: PageLimit = 50,
        q: Search = "",
        after: uuid.UUID | None = None,
    ) -> TeamList:
        page = await control_plane.teams.page(limit, q, after)
        views = [_team_view(team) for team in page]
        return TeamList(teams=views, next_after=views[-1].id if len(views) == limit else None)

    @router.get("/team-names")
    async def list_team_names(
        control_plane: ControlPlaneDep, limit: PageLimit = 20, q: Search = ""
    ) -> TeamNames:
        teams = await control_plane.teams.names(limit, q)
        return TeamNames(
            teams=[TeamName.model_validate(team, from_attributes=True) for team in teams]
        )

    @router.post("/teams", status_code=201)
    async def create_team(
        body: NewTeamRequest, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> CreatedTeam:
        issued = await control_plane.teams.create_team_with_key(
            actor,
            NewTeam(
                name=body.name,
                slug=slug_of(body.name),
                key_name="default",
                rpm_limit=body.rpm_limit,
                budget_micro_inr=(
                    inr_to_micro_inr(body.budget_inr) if body.budget_inr is not None else None
                ),
                blocked_topics=body.blocked_topics,
            ),
        )
        team = await control_plane.teams.get_team(issued.team_id)
        return CreatedTeam(**_issued(issued), team=_team_view(team))

    @router.get("/teams/{team_id}")
    async def get_team(team_id: uuid.UUID, control_plane: ControlPlaneDep) -> TeamView:
        return _team_view(await control_plane.teams.get_team(team_id))

    @router.put("/teams/{team_id}/budget")
    async def set_budget(
        team_id: uuid.UUID, body: BudgetPolicy, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> TeamView:
        await control_plane.teams.set_budget(actor, team_id, body)
        return _team_view(await control_plane.teams.get_team(team_id))

    @router.delete("/teams/{team_id}/budget", status_code=204)
    async def clear_budget(
        team_id: uuid.UUID, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> Response:
        await control_plane.teams.clear_budget(actor, team_id)
        return Response(status_code=204)

    @router.put("/teams/{team_id}/blocked-topics")
    async def set_blocked_topics(
        team_id: uuid.UUID, body: TopicsRequest, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> TeamView:
        await control_plane.teams.set_blocked_topics(actor, team_id, body.topics)
        return _team_view(await control_plane.teams.get_team(team_id))

    @router.put("/teams/{team_id}/routes/{name}")
    async def set_route(
        team_id: uuid.UUID,
        name: str,
        body: RoutePolicy,
        control_plane: ControlPlaneDep,
        actor: ActorDep,
    ) -> TeamView:
        await control_plane.teams.set_route(actor, team_id, name, body)
        return _team_view(await control_plane.teams.get_team(team_id))

    @router.delete("/teams/{team_id}/routes/{name}", status_code=204)
    async def delete_route(
        team_id: uuid.UUID, name: str, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> Response:
        await control_plane.teams.delete_route(actor, team_id, name)
        return Response(status_code=204)

    @router.post("/teams/{team_id}/keys", status_code=201)
    async def create_key(
        team_id: uuid.UUID, body: NewKeyRequest, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> IssuedKeyView:
        issued = await control_plane.teams.create_key(actor, team_id, body.name, body.rpm_limit)
        return IssuedKeyView(**_issued(issued))

    @router.put("/keys/{key_id}/rpm")
    async def set_key_rpm(
        key_id: uuid.UUID, body: RpmRequest, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> Response:
        await control_plane.teams.set_key_rpm(actor, key_id, body.rpm_limit)
        return Response(status_code=204)

    @router.post("/keys/{key_id}/revoke")
    async def revoke_key(
        key_id: uuid.UUID, control_plane: ControlPlaneDep, actor: ActorDep
    ) -> KeyView:
        return _key_view(await control_plane.teams.revoke_key(actor, key_id))

    @router.get("/deployments")
    async def list_deployments(control_plane: ControlPlaneDep) -> DeploymentList:
        return DeploymentList(
            deployments=[
                DeploymentView(
                    id=deployment.id,
                    provider=deployment.provider_name,
                    model=deployment.model_id,
                    tier=deployment.tier,
                    quality_score=float(deployment.quality_score),
                )
                for deployment in await control_plane.catalog.deployments()
            ]
        )
