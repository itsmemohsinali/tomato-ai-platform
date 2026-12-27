"""Business operations. Each runs one transaction, then projects the result to Redis."""

import re
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.api_keys import ApiKeyClaims, ApiKeySigner
from tomato_common.ids import new_id
from tomato_common.projection import (
    DEFAULT_ROUTE,
    ROUTE_NAME_PATTERN,
    BudgetPolicy,
    CatalogConfig,
    RoutePolicy,
    TeamConfig,
)
from tomato_control.models import ApiKey, AuditEntry, Budget, Deployment, Route, Team
from tomato_control.projection import ConfigProjector, catalog_config, team_config, version_from
from tomato_control.repositories import (
    TEAM_CREATED,
    AuditRepository,
    CatalogRepository,
    OrganizationRepository,
    TeamPolicies,
    TeamRepository,
    route_columns,
)

# Matches the `blocked_topics.topic` column; the count keeps the gateway's matcher small.
MAX_TOPIC_CHARS = 200
MAX_BLOCKED_TOPICS = 100
# Audit actor of the graders' hook; teams it created are test data.
TEST_HOOK_ACTOR = "test-hook"


@dataclass(frozen=True, slots=True)
class NewTeam:
    name: str
    slug: str
    key_name: str
    rpm_limit: int | None = None
    budget_micro_inr: int | None = None
    blocked_topics: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class IssuedKey:
    """A newly signed API key: shown to its caller once, never stored."""

    team_id: uuid.UUID
    key_id: uuid.UUID
    api_key: str


@dataclass(frozen=True, slots=True)
class TeamOverview:
    team: Team
    policies: TeamPolicies
    keys: list[ApiKey]


class TeamNotFoundError(LookupError):
    pass


class TeamExistsError(ValueError):
    pass


class RouteNotFoundError(LookupError):
    pass


class ApiKeyNotFoundError(LookupError):
    pass


class InvalidRouteError(ValueError):
    pass


class InvalidTopicsError(ValueError):
    pass


def slug_of(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:100] or "team"


def normalise_topics(topics: list[str]) -> list[str]:
    """Trim, drop empties and de-duplicate case-insensitively, keeping first spelling."""
    unique: dict[str, str] = {}
    for topic in topics:
        cleaned = topic.strip()
        if cleaned:
            unique.setdefault(cleaned.casefold(), cleaned)
    return list(unique.values())


async def touch_team(teams: TeamRepository, team_id: uuid.UUID) -> Team:
    """Lock the team row and bump its config version; every change to a team's config does
    this first, so concurrent changes to one team are applied one at a time."""
    team = await teams.touch_team(team_id, datetime.now(UTC))
    if team is None:
        raise TeamNotFoundError(f"Team '{team_id}' does not exist.")
    return team


async def current_config(teams: TeamRepository, team: Team) -> TeamConfig:
    policies = await teams.policies_by_team(datetime.now(UTC), [team.id])
    return team_config(team, policies[team.id])


def _revocation_ttl(key: ApiKey, now: datetime) -> int:
    # The marker only has to outlive the key: after `expires_at` the signature check refuses
    # it anyway, so Redis drops the marker by itself instead of a cleanup job.
    return max(1, int((key.expires_at - now).total_seconds()))


class TeamService:
    """Teams, their API keys and policies. Every change is audited in its own transaction
    and published to the gateway only after commit."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        projector: ConfigProjector,
        signer: ApiKeySigner,
        *,
        org_slug: str,
        org_name: str,
        key_lifetime: timedelta,
    ) -> None:
        self._sessions = sessions
        self._projector = projector
        self._signer = signer
        self._org_slug = org_slug
        self._org_name = org_name
        self._key_lifetime = key_lifetime

    async def create_team_with_key(self, actor: str, new_team: NewTeam) -> IssuedKey:
        """Create a team and its first API key; the key is returned once and never stored."""
        now = datetime.now(UTC)
        team_id = new_id()
        async with self._sessions() as session, session.begin():
            org = await OrganizationRepository(session).get_or_create(
                self._org_slug, self._org_name
            )
            team = Team(
                id=team_id,
                org_id=org.id,
                name=new_team.name,
                slug=new_team.slug,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            default_route = Route(
                team_id=team_id, name=DEFAULT_ROUTE, **route_columns(RoutePolicy())
            )
            issued, key_row = self._issue(org.id, team_id, new_team.key_name, new_team.rpm_limit)
            budget = (
                Budget(
                    team_id=team_id,
                    period="monthly",
                    limit_micro_inr=new_team.budget_micro_inr,
                    strict=False,
                )
                if new_team.budget_micro_inr is not None
                else None
            )
            blocked_topics = normalise_topics(new_team.blocked_topics)
            teams = TeamRepository(session)
            if not await teams.add_team(team, default_route, key_row, budget, blocked_topics):
                raise TeamExistsError(f"A team with the short name '{new_team.slug}' exists.")
            await AuditRepository(session).record(
                actor,
                TEAM_CREATED,
                "team",
                str(team_id),
                {"name": new_team.name, "key_id": str(key_row.id)},
            )
        policies = TeamPolicies(
            routes=[default_route],
            key_rpm={str(key_row.id): new_team.rpm_limit} if new_team.rpm_limit else {},
            budget=budget,
            blocked_topics=blocked_topics,
        )
        # Published only after commit so the gateway never sees a team that was rolled back.
        await self._projector.publish_teams([team_config(team, policies)])
        return issued

    async def page(
        self, limit: int, search: str = "", after: uuid.UUID | None = None
    ) -> list[TeamOverview]:
        """One page of teams by name with their settings and keys, in a fixed number of queries."""
        async with self._sessions() as session:
            teams = TeamRepository(session)
            rows = await self._page(teams, limit, search, after)
            ids = [team.id for team in rows]
            settings = await teams.settings_by_team(datetime.now(UTC), ids)
            keys = await teams.keys_by_team(ids)
        return [TeamOverview(team, settings[team.id], keys.get(team.id, [])) for team in rows]

    async def names(self, limit: int, search: str = "") -> Sequence[Team]:
        """The first teams by name, without their settings: the choices of a team picker."""
        async with self._sessions() as session:
            return await TeamRepository(session).page(limit, search)

    @staticmethod
    async def _page(
        teams: TeamRepository, limit: int, search: str, after: uuid.UUID | None
    ) -> Sequence[Team]:
        cursor = await teams.get_team(after) if after is not None else None
        if after is not None and cursor is None:
            raise TeamNotFoundError(f"Team '{after}' does not exist, so no page follows it.")
        return await teams.page(limit, search, cursor)

    async def test_team_ids(self) -> list[uuid.UUID]:
        """Teams made through the graders' hook, known from the audit log and not by name."""
        async with self._sessions() as session:
            return await TeamRepository(session).ids_created_by(TEST_HOOK_ACTOR)

    async def delete_teams(self, actor: str, team_ids: Collection[uuid.UUID]) -> int:
        """Delete teams with their keys, settings, prompts and evals; their keys stop working at
        once. The audit log keeps its history."""
        if not team_ids:
            return 0
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            deleted = await TeamRepository(session).delete_teams(team_ids)
            audit = AuditRepository(session)
            await audit.record_many(
                actor,
                "team.delete",
                "team",
                {str(team.id): {"name": team.name} for team in deleted},
            )
        await self._projector.retire_teams(
            [
                TeamConfig(
                    version=version_from(now),
                    team_id=str(team.id),
                    org_id=str(team.org_id),
                    is_active=False,
                )
                for team in deleted
            ]
        )
        return len(deleted)

    async def get_team(self, team_id: uuid.UUID) -> TeamOverview:
        async with self._sessions() as session:
            teams = TeamRepository(session)
            team = await teams.get_team(team_id)
            if team is None:
                raise TeamNotFoundError(f"Team '{team_id}' does not exist.")
            policies = await teams.policies_by_team(datetime.now(UTC), [team_id])
            keys = await teams.keys_by_team([team_id])
        return TeamOverview(team, policies[team_id], keys.get(team_id, []))

    async def create_key(
        self, actor: str, team_id: uuid.UUID, name: str, rpm_limit: int | None
    ) -> IssuedKey:
        """Add an API key to a team, e.g. to rotate one: issue the new key, then revoke the
        old one once callers have switched."""
        async with self._sessions() as session, session.begin():
            teams = TeamRepository(session)
            team = await touch_team(teams, team_id)
            issued, key_row = self._issue(team.org_id, team_id, name, rpm_limit)
            await teams.add_key(key_row)
            await AuditRepository(session).record(
                actor, "key.create", "api_key", str(key_row.id), {"team_id": str(team_id)}
            )
            config = await current_config(teams, team)
        await self._projector.publish_teams([config])
        return issued

    async def revoke_key(self, actor: str, key_id: uuid.UUID) -> ApiKey:
        """Revoke an API key; the gateway refuses it from its next request. Revoking twice is
        harmless and keeps the first revocation time."""
        now = datetime.now(UTC)
        async with self._sessions() as session, session.begin():
            teams = TeamRepository(session)
            key = await teams.revoke_key(key_id, now)
            if key is None:
                raise ApiKeyNotFoundError(f"API key '{key_id}' does not exist.")
            team = await touch_team(teams, key.team_id)
            await AuditRepository(session).record(
                actor, "key.revoke", "api_key", str(key_id), {"team_id": str(key.team_id)}
            )
            config = await current_config(teams, team)
        await self._projector.publish_revocations(
            [(str(key.team_id), str(key.id), _revocation_ttl(key, now))]
        )
        await self._projector.publish_teams([config])
        return key

    async def set_route(
        self, actor: str, team_id: uuid.UUID, name: str, policy: RoutePolicy
    ) -> None:
        """Create or replace a named route; the gateway applies it on the next request."""
        if not re.fullmatch(ROUTE_NAME_PATTERN, name):
            raise InvalidRouteError(
                "Route names use lower-case letters, digits, '-' and '_' (max 64)."
            )
        async with self._sessions() as session, session.begin():
            named = set(policy.candidates)
            if policy.shadow is not None:
                named.add(policy.shadow.deployment)
            known = await CatalogRepository(session).existing_deployment_ids(named)
            if unknown := sorted(named - known):
                raise InvalidRouteError(f"Unknown deployments: {', '.join(unknown)}.")
            teams = TeamRepository(session)
            team = await touch_team(teams, team_id)
            await teams.upsert_route(team_id, name, policy)
            await AuditRepository(session).record(
                actor,
                "route.set",
                "team",
                str(team_id),
                {"route": name, **policy.model_dump(mode="json")},
            )
            config = await current_config(teams, team)
        await self._projector.publish_teams([config])

    async def delete_route(self, actor: str, team_id: uuid.UUID, name: str) -> None:
        if name == DEFAULT_ROUTE:
            raise InvalidRouteError(f"The '{DEFAULT_ROUTE}' route cannot be deleted.")
        async with self._sessions() as session, session.begin():
            teams = TeamRepository(session)
            team = await touch_team(teams, team_id)
            if not await teams.delete_route(team_id, name):
                raise RouteNotFoundError(f"Route '{name}' does not exist.")
            await AuditRepository(session).record(
                actor, "route.delete", "team", str(team_id), {"route": name}
            )
            config = await current_config(teams, team)
        await self._projector.publish_teams([config])

    async def set_budget(self, actor: str, team_id: uuid.UUID, policy: BudgetPolicy) -> None:
        """Create or replace the team's monthly budget; enforced from the next request."""
        async with self._sessions() as session, session.begin():
            teams = TeamRepository(session)
            team = await touch_team(teams, team_id)
            await teams.upsert_budget(team_id, policy)
            await AuditRepository(session).record(
                actor, "budget.set", "team", str(team_id), policy.model_dump(mode="json")
            )
            config = await current_config(teams, team)
        await self._projector.publish_teams([config])

    async def clear_budget(self, actor: str, team_id: uuid.UUID) -> None:
        """Remove the budget; spending stays counted but is no longer limited."""
        async with self._sessions() as session, session.begin():
            teams = TeamRepository(session)
            team = await touch_team(teams, team_id)
            await teams.delete_budget(team_id)
            await AuditRepository(session).record(actor, "budget.clear", "team", str(team_id))
            config = await current_config(teams, team)
        await self._projector.publish_teams([config])

    async def set_key_rpm(self, actor: str, key_id: uuid.UUID, rpm_limit: int | None) -> None:
        """Set (or with None, remove) the requests-per-minute limit of one API key."""
        async with self._sessions() as session, session.begin():
            teams = TeamRepository(session)
            team_id = await teams.set_key_rpm(key_id, rpm_limit)
            if team_id is None:
                raise ApiKeyNotFoundError(f"API key '{key_id}' does not exist.")
            team = await touch_team(teams, team_id)
            await AuditRepository(session).record(
                actor, "key.rpm.set", "api_key", str(key_id), {"rpm_limit": rpm_limit}
            )
            config = await current_config(teams, team)
        await self._projector.publish_teams([config])

    async def set_blocked_topics(self, actor: str, team_id: uuid.UUID, topics: list[str]) -> None:
        """Replace the team's blocked topics (an empty list clears them)."""
        topics = normalise_topics(topics)
        if len(topics) > MAX_BLOCKED_TOPICS:
            raise InvalidTopicsError(f"A team can block at most {MAX_BLOCKED_TOPICS} topics.")
        if any(len(topic) > MAX_TOPIC_CHARS for topic in topics):
            raise InvalidTopicsError(f"A topic can be at most {MAX_TOPIC_CHARS} characters.")
        async with self._sessions() as session, session.begin():
            teams = TeamRepository(session)
            team = await touch_team(teams, team_id)
            await teams.replace_blocked_topics(team_id, topics)
            await AuditRepository(session).record(
                actor, "topics.set", "team", str(team_id), {"topics": topics}
            )
            config = await current_config(teams, team)
        await self._projector.publish_teams([config])

    async def publish_all(self) -> int:
        """Re-publish every team, and the revocation of every key that has not expired yet."""
        now = datetime.now(UTC)
        async with self._sessions() as session:
            repository = TeamRepository(session)
            teams = await repository.list_teams()
            policies = await repository.policies_by_team(now)
            revoked = await repository.revoked_unexpired_keys(now)
        await self._projector.publish_revocations(
            [(str(key.team_id), str(key.id), _revocation_ttl(key, now)) for key in revoked]
        )
        await self._projector.publish_teams(
            [team_config(team, policies[team.id]) for team in teams]
        )
        return len(teams)

    def _issue(
        self, org_id: uuid.UUID, team_id: uuid.UUID, name: str, rpm_limit: int | None
    ) -> tuple[IssuedKey, ApiKey]:
        now = datetime.now(UTC)
        key_id = new_id()
        api_key = self._signer.issue(
            ApiKeyClaims(key_id=str(key_id), org_id=str(org_id), team_id=str(team_id)),
            issued_at=now,
            lifetime=self._key_lifetime,
        )
        row = ApiKey(
            id=key_id,
            team_id=team_id,
            name=name,
            last4=api_key[-4:],
            rpm_limit=rpm_limit,
            expires_at=now + self._key_lifetime,
            revoked_at=None,
            created_at=now,
        )
        return IssuedKey(team_id=team_id, key_id=key_id, api_key=api_key), row


class AuditService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def newest(self, limit: int, before: uuid.UUID | None = None) -> Sequence[AuditEntry]:
        async with self._sessions() as session:
            return await AuditRepository(session).newest(limit, before)


class ProviderSeed(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    adapter: Literal["openai_compatible", "anthropic"]
    base_url: str
    is_enabled: bool = True


class DeploymentSeed(BaseModel):
    id: str
    provider_name: str
    model_id: str
    tier: Literal["small", "large"]
    context_window: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    supports_tools: bool
    supports_vision: bool
    supports_forced_tool_choice: bool
    price_input_usd_per_mtok: Decimal = Field(ge=0)
    price_output_usd_per_mtok: Decimal = Field(ge=0)
    price_cached_input_usd_per_mtok: Decimal = Field(ge=0)
    price_cache_write_usd_per_mtok: Decimal | None = Field(default=None, ge=0)
    quality_score: Decimal = Field(ge=0, le=1)
    request_overrides: dict[str, Any] = Field(default_factory=dict)
    is_enabled: bool = True


class FxRateSeed(BaseModel):
    currency_pair: str
    rate: Decimal = Field(gt=0)
    effective_at: datetime


class CatalogSeed(BaseModel):
    fx_rates: list[FxRateSeed]
    providers: list[ProviderSeed]
    deployments: list[DeploymentSeed]


class CatalogService:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], projector: ConfigProjector
    ) -> None:
        self._sessions = sessions
        self._projector = projector

    async def import_seed(self, seed: CatalogSeed) -> CatalogConfig:
        async with self._sessions() as session, session.begin():
            repository = CatalogRepository(session)
            await repository.add_fx_rates([rate.model_dump() for rate in seed.fx_rates])
            await repository.upsert_providers([p.model_dump() for p in seed.providers])
            await repository.upsert_deployments([d.model_dump() for d in seed.deployments])
        return await self.publish()

    async def publish(self) -> CatalogConfig:
        async with self._sessions() as session:
            rows = await CatalogRepository(session).load()
        config = catalog_config(rows, version=version_from(datetime.now(UTC)))
        await self._projector.publish_catalog(config)
        return config

    async def deployments(self) -> Sequence[Deployment]:
        """Enabled deployments of enabled providers: the candidates a route may name."""
        async with self._sessions() as session:
            return (await CatalogRepository(session).load()).deployments

    async def routable_provider_names(self) -> list[str]:
        async with self._sessions() as session:
            return await CatalogRepository(session).routable_provider_names()
