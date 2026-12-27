"""Sample teams for a demo: created like any team, plus 30 days of invented traffic.

The traffic is trace events sent down the same Redis stream the gateway uses, so the dashboard
shows them like real requests. They are not real usage: seed only a demo installation.
"""

import random
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import batched
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from tomato_common.ids import new_id
from tomato_common.money import inr_to_micro_inr
from tomato_common.projection import (
    DEFAULT_ROUTE,
    CatalogConfig,
    DeploymentConfig,
    RoutePolicy,
    RoutingStrategy,
)
from tomato_common.traces import (
    TRACE_FIELD,
    TRACE_STREAM,
    CacheStatus,
    TraceAttempt,
    TraceEvent,
)
from tomato_control.api import ControlPlane
from tomato_control.evals import NewEvalRun
from tomato_control.prompt_registry import PromptVersionDraft
from tomato_control.services import IssuedKey, NewTeam, TeamExistsError, slug_of
from tomato_control.team_api import NewTeamRequest

DAYS = 30
EVENTS_PER_PIPELINE = 500
IST = timezone(timedelta(hours=5, minutes=30))
# Relative load by hour of the day in India: a food app peaks at lunch and at dinner.
HOUR_WEIGHTS = (2, 1, 1, 1, 1, 1, 2, 4, 6, 7, 8, 11, 16, 17, 11, 8, 8, 10, 14, 19, 21, 17, 10, 5)
WEEKEND_FACTOR = 1.3


class DemoTraffic(BaseModel):
    requests_per_day: int = Field(gt=0, le=5_000)
    prompt_tokens: int = Field(gt=0)
    completion_tokens: int = Field(gt=0)
    cache_share: float = Field(default=0, ge=0, le=1)


class DemoPrompt(BaseModel):
    name: str
    description: str
    # Written here, or the path of a file next to the seed file.
    versions: list[PromptVersionDraft | Path] = Field(min_length=1)
    labels: dict[str, int]


class DemoEval(BaseModel):
    dataset: str
    file: Path
    prompt: str
    versions: list[int]
    deployments: list[str]
    scorer: dict[str, Any]


class DemoTeam(NewTeamRequest):
    routes: dict[str, RoutePolicy] = Field(default_factory=dict)
    prompts: list[DemoPrompt] = Field(default_factory=list)
    eval: DemoEval | None = None
    traffic: DemoTraffic


class DemoSeed(BaseModel):
    teams: list[DemoTeam]


@dataclass(frozen=True, slots=True)
class DemoResult:
    created: int
    skipped: int
    events: int


async def seed_demo(
    control_plane: ControlPlane,
    actor: str,
    seed: DemoSeed,
    folder: Path,
    now: datetime,
    rng: random.Random,
) -> DemoResult:
    """Create the teams that do not exist yet. An existing team is left alone, traffic included,
    so running it again adds nothing twice."""
    catalog = await control_plane.catalog.publish()
    created = events = 0
    for team in seed.teams:
        try:
            issued = await _create_team(control_plane, actor, team)
        except TeamExistsError:
            continue
        await _add_prompts_and_eval(control_plane, actor, issued.team_id, team, folder)
        overview = await control_plane.teams.get_team(issued.team_id)
        traffic = demo_traffic(team, issued, str(overview.team.org_id), catalog, now, rng)
        for batch in batched(traffic, EVENTS_PER_PIPELINE, strict=False):
            async with control_plane.redis.pipeline(transaction=False) as pipe:
                for event in batch:
                    pipe.xadd(TRACE_STREAM, {TRACE_FIELD: event.encode()})
                await pipe.execute()
            events += len(batch)
        created += 1
    return DemoResult(created=created, skipped=len(seed.teams) - created, events=events)


async def _create_team(control_plane: ControlPlane, actor: str, team: DemoTeam) -> IssuedKey:
    issued = await control_plane.teams.create_team_with_key(
        actor,
        NewTeam(
            name=team.name,
            slug=slug_of(team.name),
            key_name="production",
            rpm_limit=team.rpm_limit,
            budget_micro_inr=(
                inr_to_micro_inr(team.budget_inr) if team.budget_inr is not None else None
            ),
            blocked_topics=team.blocked_topics,
        ),
    )
    for name, policy in team.routes.items():
        await control_plane.teams.set_route(actor, issued.team_id, name, policy)
    return issued


async def _add_prompts_and_eval(
    control_plane: ControlPlane, actor: str, team_id: uuid.UUID, team: DemoTeam, folder: Path
) -> None:
    prompt_ids: dict[str, uuid.UUID] = {}
    for prompt in team.prompts:
        rows = await control_plane.prompts.create_prompt(
            actor, team_id, prompt.name, prompt.description
        )
        prompt_ids[prompt.name] = rows.prompt.id
        for version in prompt.versions:
            draft = (
                PromptVersionDraft.model_validate_json((folder / version).read_bytes())
                if isinstance(version, Path)
                else version
            )
            await control_plane.prompts.add_version(actor, rows.prompt.id, draft)
        for label, number in prompt.labels.items():
            await control_plane.prompts.set_label(actor, rows.prompt.id, label, number)
    if team.eval is None:
        return
    dataset, _ = await control_plane.evals.import_dataset(
        actor, team_id, team.eval.dataset, (folder / team.eval.file).read_bytes()
    )
    # The eval worker answers this run through the gateway, so its results are measured.
    await control_plane.evals.create_run(
        actor,
        NewEvalRun(
            dataset_id=dataset.id,
            prompt_id=prompt_ids[team.eval.prompt],
            versions=team.eval.versions,
            deployments=team.eval.deployments,
            scorer=team.eval.scorer,
        ),
    )


def demo_traffic(
    team: DemoTeam,
    issued: IssuedKey,
    org_id: str,
    catalog: CatalogConfig,
    now: datetime,
    rng: random.Random,
) -> Iterator[TraceEvent]:
    """Invented requests of one team over the last `DAYS` days, none later than `now`."""
    routes = {DEFAULT_ROUTE: RoutePolicy(), **team.routes}
    today = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    for days_ago in range(DAYS, -1, -1):
        day = today - timedelta(days=days_ago)
        load = team.traffic.requests_per_day * (WEEKEND_FACTOR if day.weekday() >= 5 else 1)
        count = max(0, round(rng.gauss(load, load * 0.12)))
        for hour in rng.choices(range(24), weights=HOUR_WEIGHTS, k=count):
            at = day + timedelta(hours=hour, seconds=rng.uniform(0, 3600))
            if at > now:
                continue
            name = rng.choice(list(routes))
            yield TraceEvent.model_validate(
                {
                    "trace_id": str(new_id()),
                    "ts": at,
                    "org_id": org_id,
                    "team_id": str(issued.team_id),
                    "key_id": str(issued.key_id),
                    "route": name,
                    "requested_model": "auto",
                    "strategy": routes[name].strategy,
                    "stream": rng.random() < 0.6,
                    **_outcome(team, routes[name], catalog, rng),
                }
            )


def _outcome(
    team: DemoTeam, policy: RoutePolicy, catalog: CatalogConfig, rng: random.Random
) -> dict[str, Any]:
    """The fields that depend on how the request went; most requests simply succeed."""
    roll = rng.random()
    if roll < 0.006:
        return _refused(429, "rate_limit_exceeded", rng)
    if roll < 0.012 and team.blocked_topics:
        topic = rng.choice(team.blocked_topics)
        return {**_refused(400, "blocked_topic", rng), "blocked_topic": topic}
    prompt_tokens = _around(team.traffic.prompt_tokens, rng)
    completion_tokens = _around(team.traffic.completion_tokens, rng)
    ranked = _ranked(policy, catalog.deployments)
    served = ranked[0] if rng.random() < 0.75 else rng.choice(ranked)
    cost = served.prices.cost_micro_inr(prompt_tokens, completion_tokens)
    if rng.random() < team.traffic.cache_share:
        return {
            "status_code": 200,
            "cache": CacheStatus.EXACT,
            "saved_micro_inr": cost,
            "latency_ms": _around(18, rng),
        }
    latency_ms = _around((450 if served.tier == "small" else 900) + completion_tokens * 5, rng)
    attempts = [
        TraceAttempt(
            deployment=served.id,
            provider=served.provider,
            outcome="succeeded",
            latency_ms=latency_ms,
        )
    ]
    others = [deployment for deployment in ranked if deployment.provider != served.provider]
    if others and rng.random() < 0.025:
        failed = rng.choice(others)
        wasted_ms = _around(300, rng)
        latency_ms += wasted_ms
        attempts.insert(
            0,
            TraceAttempt(
                deployment=failed.id,
                provider=failed.provider,
                outcome="failed",
                error_class="retryable",
                status_code=503,
                latency_ms=wasted_ms,
            ),
        )
    return {
        "status_code": 200,
        "served_provider": served.provider,
        "served_model": served.model_id,
        "attempts": attempts,
        "fallback_used": len(attempts) > 1,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cost_micro_inr": cost,
        "latency_ms": latency_ms,
        "ttft_ms": round(latency_ms * 0.4),
        "pii_counts": {"phone": 1} if rng.random() < 0.05 else {},
    }


def _refused(status_code: int, error_code: str, rng: random.Random) -> dict[str, Any]:
    return {"status_code": status_code, "error_code": error_code, "latency_ms": _around(6, rng)}


def _around(middle: float, rng: random.Random) -> int:
    # Log-normal: mostly near the middle with a long tail, as token counts and latencies are.
    return max(1, round(middle * rng.lognormvariate(0, 0.35)))


def _ranked(policy: RoutePolicy, deployments: Sequence[DeploymentConfig]) -> list[DeploymentConfig]:
    allowed = [d for d in deployments if not policy.candidates or d.id in policy.candidates]
    if policy.strategy is RoutingStrategy.BEST_QUALITY:
        return sorted(allowed, key=lambda d: -d.quality_score)
    # The smaller models are both the cheap and the fast ones.
    return sorted(allowed, key=lambda d: (d.tier != "small", d.prices.output))
