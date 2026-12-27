"""Data access, one repository per aggregate. Only this module knows SQL details."""

import uuid
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, String, cast, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from tomato_common.ids import new_id
from tomato_common.projection import BudgetPolicy, RoutePolicy
from tomato_control.models import (
    ApiKey,
    AuditEntry,
    BlockedTopic,
    Budget,
    Deployment,
    EvalRun,
    FxRate,
    Organization,
    Prompt,
    PromptLabel,
    PromptVersion,
    Provider,
    Route,
    Team,
)

USD_INR_PAIR = "USD_INR"
# Audit action of a new team; it also tells who created a team that still exists.
TEAM_CREATED = "team.create"


def route_columns(policy: RoutePolicy) -> dict[str, Any]:
    """The `route_policies` column values of a policy; its nested blocks are stored flat."""
    return {
        **policy.model_dump(mode="json", exclude={"cache", "guardrails", "shadow"}),
        "cache_enabled": policy.cache.enabled,
        "cache_ttl_s": policy.cache.ttl_s,
        "cache_allow_high_temperature": policy.cache.allow_high_temperature,
        "cache_semantic": policy.cache.semantic,
        "cache_threshold": policy.cache.threshold,
        "pii_mode": policy.guardrails.pii_mode.value,
        "schema_repair": policy.guardrails.schema_repair,
        "shadow_deployment": policy.shadow.deployment if policy.shadow else None,
        "shadow_sample_rate": policy.shadow.sample_rate if policy.shadow else None,
    }


@dataclass(frozen=True, slots=True)
class CatalogRows:
    providers: Sequence[Provider]
    deployments: Sequence[Deployment]
    usd_inr_rate: Decimal


@dataclass(slots=True)
class TeamPolicies:
    """Everything a team's projected config needs besides the team row itself."""

    routes: list[Route] = field(default_factory=list)
    key_rpm: dict[str, int] = field(default_factory=dict)
    budget: Budget | None = None
    blocked_topics: list[str] = field(default_factory=list)
    # (prompt name, version) and (prompt name, label, version) of the team's prompts.
    prompt_versions: list[tuple[str, PromptVersion]] = field(default_factory=list)
    prompt_labels: list[tuple[str, str, int]] = field(default_factory=list)


class OrganizationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_or_create(self, slug: str, name: str) -> Organization:
        # ON CONFLICT keeps concurrent first-time callers from racing on the unique slug.
        await self._session.execute(
            insert(Organization)
            .values(id=new_id(), slug=slug, name=name)
            .on_conflict_do_nothing(index_elements=[Organization.slug])
        )
        return (
            await self._session.scalars(select(Organization).where(Organization.slug == slug))
        ).one()


class TeamRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_team(
        self,
        team: Team,
        default_route: Route,
        api_key: ApiKey,
        budget: Budget | None,
        blocked_topics: Sequence[str],
    ) -> bool:
        """False, adding nothing, when the organization already has a team with this slug."""
        # ON CONFLICT instead of a pre-check: two admins creating the same team at once must
        # get a clean "exists", not a constraint error.
        created = await self._session.scalar(
            insert(Team)
            .values(
                id=team.id,
                org_id=team.org_id,
                name=team.name,
                slug=team.slug,
                is_active=team.is_active,
                created_at=team.created_at,
                updated_at=team.updated_at,
            )
            .on_conflict_do_nothing(index_elements=[Team.org_id, Team.slug])
            .returning(Team.id)
        )
        if created is None:
            return False
        # Models declare no relationship(), so the unit of work does not order inserts by
        # foreign key: the team row is inserted first, then the rows that reference it.
        self._session.add_all([default_route, api_key] + ([budget] if budget else []))
        await self._session.flush()
        await self._insert_topics(team.id, blocked_topics)
        return True

    async def add_key(self, api_key: ApiKey) -> None:
        self._session.add(api_key)
        await self._session.flush()

    async def keys_by_team(
        self, team_ids: Collection[uuid.UUID] | None = None
    ) -> dict[uuid.UUID, list[ApiKey]]:
        """Keys of the given teams (all when None), newest first, in one query."""
        query = select(ApiKey).order_by(ApiKey.team_id, ApiKey.created_at.desc(), ApiKey.id)
        if team_ids is not None:
            query = query.where(ApiKey.team_id.in_(team_ids))
        keys: dict[uuid.UUID, list[ApiKey]] = defaultdict(list)
        for key in await self._session.scalars(query):
            keys[key.team_id].append(key)
        return keys

    async def revoke_key(self, key_id: uuid.UUID, now: datetime) -> ApiKey | None:
        """Mark the key revoked unless it already is; None when the key does not exist."""
        await self._session.execute(
            update(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        return await self._session.scalar(
            select(ApiKey).where(ApiKey.id == key_id).execution_options(populate_existing=True)
        )

    async def revoked_unexpired_keys(self, now: datetime) -> Sequence[ApiKey]:
        return (
            await self._session.scalars(
                select(ApiKey).where(ApiKey.revoked_at.is_not(None), ApiKey.expires_at > now)
            )
        ).all()

    async def get_team(self, team_id: uuid.UUID) -> Team | None:
        return await self._session.get(Team, team_id)

    async def names(self, team_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, str]:
        rows = await self._session.execute(select(Team.id, Team.name).where(Team.id.in_(team_ids)))
        return dict(rows.all())

    async def list_teams(self) -> Sequence[Team]:
        return (await self._session.scalars(select(Team).order_by(Team.id))).all()

    async def page(self, limit: int, search: str = "", offset: int = 0) -> Sequence[Team]:
        """Teams by name. The skipped rows are counted off in the (name, id) index alone; only
        the page itself is read from the table."""
        ids = (
            select(Team.id)
            .where(*self._matching(search))
            .order_by(Team.name, Team.id)
            .limit(limit)
            .offset(offset)
        )
        query = select(Team).where(Team.id.in_(ids)).order_by(Team.name, Team.id)
        return (await self._session.scalars(query)).all()

    async def count(self, search: str = "") -> int:
        query = select(func.count()).select_from(Team).where(*self._matching(search))
        return (await self._session.execute(query)).scalar_one()

    @staticmethod
    def _matching(search: str) -> list[ColumnElement[bool]]:
        return [Team.name.icontains(search, autoescape=True)] if search else []

    async def ids_created_by(self, actor: str) -> list[uuid.UUID]:
        """Existing teams this actor created, according to the audit log."""
        rows = await self._session.scalars(
            select(Team.id)
            .join(AuditEntry, AuditEntry.target_id == cast(Team.id, String))
            .where(AuditEntry.action == TEAM_CREATED, AuditEntry.actor == actor)
        )
        return list(rows)

    async def delete_teams(self, team_ids: Collection[uuid.UUID]) -> Sequence[Team]:
        """Delete teams and all they own; returns the deleted rows."""
        # Runs restrict the deletion of the datasets and prompts they used, so they go first.
        await self._session.execute(delete(EvalRun).where(EvalRun.team_id.in_(team_ids)))
        return (
            await self._session.scalars(delete(Team).where(Team.id.in_(team_ids)).returning(Team))
        ).all()

    async def touch_team(self, team_id: uuid.UUID, now: datetime) -> Team | None:
        """Bump `updated_at`, which versions the projected config; None if the team is unknown."""
        return await self._session.scalar(
            update(Team).where(Team.id == team_id).values(updated_at=now).returning(Team)
        )

    async def policies_by_team(
        self, now: datetime, team_ids: Collection[uuid.UUID] | None = None
    ) -> dict[uuid.UUID, TeamPolicies]:
        """The teams' settings plus their prompts: everything the gateway's config needs."""
        policies = await self.settings_by_team(now, team_ids)
        versions = select(Prompt.team_id, Prompt.name, PromptVersion).join(
            Prompt, Prompt.id == PromptVersion.prompt_id
        )
        labels = select(Prompt.team_id, Prompt.name, PromptLabel.label, PromptLabel.version).join(
            Prompt, Prompt.id == PromptLabel.prompt_id
        )
        if team_ids is not None:
            versions = versions.where(Prompt.team_id.in_(team_ids))
            labels = labels.where(Prompt.team_id.in_(team_ids))
        for team_id, name, version in await self._session.execute(versions):
            policies[team_id].prompt_versions.append((name, version))
        for team_id, name, label, number in await self._session.execute(labels):
            policies[team_id].prompt_labels.append((name, label, number))
        return policies

    async def settings_by_team(
        self, now: datetime, team_ids: Collection[uuid.UUID] | None = None
    ) -> dict[uuid.UUID, TeamPolicies]:
        """Routes, key limits, budgets and blocked topics of the given teams (all when None).

        Four queries whatever the number of teams. Only keys that still work (not revoked,
        not expired) contribute a rate limit.
        """
        routes = select(Route).order_by(Route.team_id, Route.name)
        keys = select(ApiKey).where(
            ApiKey.rpm_limit.is_not(None), ApiKey.revoked_at.is_(None), ApiKey.expires_at > now
        )
        budgets = select(Budget)
        topics = select(BlockedTopic.team_id, BlockedTopic.topic)
        if team_ids is not None:
            routes = routes.where(Route.team_id.in_(team_ids))
            keys = keys.where(ApiKey.team_id.in_(team_ids))
            budgets = budgets.where(Budget.team_id.in_(team_ids))
            topics = topics.where(BlockedTopic.team_id.in_(team_ids))

        policies: dict[uuid.UUID, TeamPolicies] = defaultdict(TeamPolicies)
        for route in await self._session.scalars(routes):
            policies[route.team_id].routes.append(route)
        for key in await self._session.scalars(keys):
            if key.rpm_limit is not None:
                policies[key.team_id].key_rpm[str(key.id)] = key.rpm_limit
        for budget in await self._session.scalars(budgets):
            policies[budget.team_id].budget = budget
        for team_id, topic in await self._session.execute(topics):
            policies[team_id].blocked_topics.append(topic)
        return policies

    async def replace_blocked_topics(self, team_id: uuid.UUID, topics: Sequence[str]) -> None:
        await self._session.execute(delete(BlockedTopic).where(BlockedTopic.team_id == team_id))
        await self._insert_topics(team_id, topics)

    async def _insert_topics(self, team_id: uuid.UUID, topics: Sequence[str]) -> None:
        if topics:
            await self._session.execute(
                insert(BlockedTopic),
                [{"id": new_id(), "team_id": team_id, "topic": topic} for topic in topics],
            )

    async def upsert_route(self, team_id: uuid.UUID, name: str, policy: RoutePolicy) -> None:
        values = {"team_id": team_id, "name": name, **route_columns(policy)}
        statement = insert(Route).values(values)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[Route.team_id, Route.name],
                set_={
                    key: statement.excluded[key] for key in values if key not in ("team_id", "name")
                },
            )
        )

    async def delete_route(self, team_id: uuid.UUID, name: str) -> bool:
        result = await self._session.execute(
            delete(Route).where(Route.team_id == team_id, Route.name == name).returning(Route.name)
        )
        return result.scalar() is not None

    async def upsert_budget(self, team_id: uuid.UUID, policy: BudgetPolicy) -> None:
        values = {"team_id": team_id, "period": "monthly", **policy.model_dump()}
        statement = insert(Budget).values(values)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[Budget.team_id],
                set_={key: statement.excluded[key] for key in values if key != "team_id"},
            )
        )

    async def delete_budget(self, team_id: uuid.UUID) -> bool:
        result = await self._session.execute(
            delete(Budget).where(Budget.team_id == team_id).returning(Budget.team_id)
        )
        return result.scalar() is not None

    async def set_key_rpm(self, key_id: uuid.UUID, rpm_limit: int | None) -> uuid.UUID | None:
        """Returns the key's team, or None when the key does not exist."""
        return await self._session.scalar(
            update(ApiKey)
            .where(ApiKey.id == key_id)
            .values(rpm_limit=rpm_limit)
            .returning(ApiKey.team_id)
        )


@dataclass(frozen=True, slots=True)
class PromptRows:
    prompt: Prompt
    versions: Sequence[PromptVersion]
    labels: dict[str, int]


class PromptRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_prompt(self, prompt: Prompt) -> bool:
        """False when the team already has a prompt of that name (left unchanged)."""
        inserted = await self._session.scalar(
            insert(Prompt)
            .values(
                id=prompt.id,
                team_id=prompt.team_id,
                name=prompt.name,
                description=prompt.description,
            )
            .on_conflict_do_nothing(index_elements=[Prompt.team_id, Prompt.name])
            .returning(Prompt.id)
        )
        return inserted is not None

    async def count_for_team(self, team_id: uuid.UUID) -> int:
        return (
            await self._session.scalar(
                select(func.count()).select_from(Prompt).where(Prompt.team_id == team_id)
            )
            or 0
        )

    async def get(self, prompt_id: uuid.UUID) -> Prompt | None:
        return await self._session.get(Prompt, prompt_id)

    async def lock(self, prompt_id: uuid.UUID) -> Prompt | None:
        """The prompt row, locked until commit: version numbers and labels of one prompt are
        then written one transaction at a time."""
        return await self._session.scalar(
            select(Prompt).where(Prompt.id == prompt_id).with_for_update()
        )

    async def latest_version(self, prompt_id: uuid.UUID) -> PromptVersion | None:
        return await self._session.scalar(
            select(PromptVersion)
            .where(PromptVersion.prompt_id == prompt_id)
            .order_by(PromptVersion.version.desc())
            .limit(1)
        )

    async def add_version(self, version: PromptVersion) -> None:
        self._session.add(version)
        await self._session.flush()

    async def has_version(self, prompt_id: uuid.UUID, version: int) -> bool:
        found = await self._session.scalar(
            select(PromptVersion.id).where(
                PromptVersion.prompt_id == prompt_id, PromptVersion.version == version
            )
        )
        return found is not None

    async def set_label(
        self, prompt_id: uuid.UUID, label: str, version: int, now: datetime
    ) -> int | None:
        """Point the label at `version`; returns the version it pointed at before, if any."""
        previous = await self._session.scalar(
            select(PromptLabel.version).where(
                PromptLabel.prompt_id == prompt_id, PromptLabel.label == label
            )
        )
        statement = insert(PromptLabel).values(
            prompt_id=prompt_id, label=label, version=version, updated_at=now
        )
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[PromptLabel.prompt_id, PromptLabel.label],
                set_={"version": statement.excluded.version, "updated_at": now},
            )
        )
        return previous

    async def rows(self, prompt: Prompt) -> PromptRows:
        versions = await self._session.scalars(
            select(PromptVersion)
            .where(PromptVersion.prompt_id == prompt.id)
            .order_by(PromptVersion.version)
        )
        labels = await self._labels([prompt.id])
        return PromptRows(prompt, versions.all(), labels[prompt.id])

    async def list_for_team(
        self, team_id: uuid.UUID
    ) -> list[tuple[Prompt, int | None, dict[str, int]]]:
        """Each prompt with its latest version number and labels; three queries."""
        prompts = (
            await self._session.scalars(
                select(Prompt).where(Prompt.team_id == team_id).order_by(Prompt.name)
            )
        ).all()
        ids = [prompt.id for prompt in prompts]
        latest_rows = await self._session.execute(
            select(PromptVersion.prompt_id, func.max(PromptVersion.version))
            .where(PromptVersion.prompt_id.in_(ids))
            .group_by(PromptVersion.prompt_id)
        )
        latest = dict(latest_rows.all())
        labels = await self._labels(ids)
        return [(prompt, latest.get(prompt.id), labels[prompt.id]) for prompt in prompts]

    async def _labels(self, prompt_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, dict[str, int]]:
        labels: dict[uuid.UUID, dict[str, int]] = defaultdict(dict)
        rows = await self._session.execute(
            select(PromptLabel.prompt_id, PromptLabel.label, PromptLabel.version)
            .where(PromptLabel.prompt_id.in_(prompt_ids))
            .order_by(PromptLabel.label)
        )
        for prompt_id, label, version in rows:
            labels[prompt_id][label] = version
        return labels


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        actor: str,
        action: str,
        target_type: str,
        target_id: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._session.add(
            AuditEntry(
                id=new_id(),
                actor=actor,
                action=action,
                target_type=target_type,
                target_id=target_id,
                details=details or {},
            )
        )
        await self._session.flush()

    async def record_many(
        self, actor: str, action: str, target_type: str, details: dict[str, dict[str, Any]]
    ) -> None:
        """One entry per target id, in one insert."""
        self._session.add_all(
            AuditEntry(
                id=new_id(),
                actor=actor,
                action=action,
                target_type=target_type,
                target_id=target_id,
                details=entry,
            )
            for target_id, entry in details.items()
        )
        await self._session.flush()

    async def newest(self, limit: int, offset: int = 0) -> Sequence[AuditEntry]:
        """Newest first; like the team pages, skipped rows are only read from the index."""
        ids = select(AuditEntry.id).order_by(AuditEntry.id.desc()).limit(limit).offset(offset)
        query = select(AuditEntry).where(AuditEntry.id.in_(ids)).order_by(AuditEntry.id.desc())
        return (await self._session.scalars(query)).all()

    async def count(self) -> int:
        query = select(func.count()).select_from(AuditEntry)
        return (await self._session.execute(query)).scalar_one()


class CatalogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def load(self) -> CatalogRows:
        providers = (
            await self._session.scalars(
                select(Provider).where(Provider.is_enabled).order_by(Provider.name)
            )
        ).all()
        deployments = (
            await self._session.scalars(
                select(Deployment)
                .join(Provider, Provider.name == Deployment.provider_name)
                .where(Deployment.is_enabled, Provider.is_enabled)
                .order_by(Deployment.id)
            )
        ).all()
        return CatalogRows(providers, deployments, await self._latest_usd_inr_rate())

    async def all_providers(self) -> Sequence[Provider]:
        return (await self._session.scalars(select(Provider).order_by(Provider.name))).all()

    async def all_deployments(self) -> Sequence[Deployment]:
        return (await self._session.scalars(select(Deployment).order_by(Deployment.id))).all()

    async def existing_deployment_ids(self, ids: Collection[str]) -> set[str]:
        rows = await self._session.scalars(select(Deployment.id).where(Deployment.id.in_(ids)))
        return set(rows)

    async def routable_provider_names(self) -> list[str]:
        """Enabled providers that have at least one enabled deployment."""
        rows = await self._session.scalars(
            select(Provider.name)
            .join(Deployment, Deployment.provider_name == Provider.name)
            .where(Provider.is_enabled, Deployment.is_enabled)
            .distinct()
            .order_by(Provider.name)
        )
        return list(rows)

    async def upsert_providers(self, rows: Sequence[dict[str, object]]) -> None:
        statement = insert(Provider)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[Provider.name],
                set_={
                    "adapter": statement.excluded.adapter,
                    "base_url": statement.excluded.base_url,
                    "is_enabled": statement.excluded.is_enabled,
                },
            ),
            rows,
        )

    async def upsert_deployments(self, rows: Sequence[dict[str, object]]) -> None:
        statement = insert(Deployment)
        updatable = [column.name for column in Deployment.__table__.columns if column.name != "id"]
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[Deployment.id],
                set_={name: statement.excluded[name] for name in updatable},
            ),
            rows,
        )

    async def add_fx_rates(self, rows: Sequence[dict[str, object]]) -> None:
        await self._session.execute(insert(FxRate).on_conflict_do_nothing(), rows)

    async def _latest_usd_inr_rate(self) -> Decimal:
        rate = await self._session.scalar(
            select(FxRate.rate)
            .where(FxRate.currency_pair == USD_INR_PAIR)
            .order_by(FxRate.effective_at.desc())
            .limit(1)
        )
        if rate is None:
            raise LookupError("No USD_INR exchange rate is configured; seed the catalog first.")
        return rate
