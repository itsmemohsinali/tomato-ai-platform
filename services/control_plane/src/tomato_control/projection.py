"""Projects committed Postgres state into Redis for the gateway, and pushes the change."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from redis.asyncio import Redis

from tomato_common.money import TokenPrices, usd_per_mtok_to_micro_inr_per_mtok
from tomato_common.projection import (
    CATALOG_KEY,
    CONFIG_CHANNEL,
    BudgetPolicy,
    CatalogConfig,
    CatalogUpdate,
    ConfigUpdate,
    DeploymentConfig,
    PromptConfig,
    PromptVersionConfig,
    ProviderConfig,
    RoutePolicy,
    TeamConfig,
    TeamConfigUpdate,
    revoked_api_key_key,
    team_config_key,
)
from tomato_control.models import Budget, Deployment, PromptVersion, Route, Team
from tomato_control.repositories import CatalogRows, TeamPolicies


def version_from(timestamp: datetime) -> int:
    return int(timestamp.timestamp() * 1_000_000)


def team_config(team: Team, policies: TeamPolicies) -> TeamConfig:
    return TeamConfig(
        version=version_from(team.updated_at),
        team_id=str(team.id),
        org_id=str(team.org_id),
        is_active=team.is_active,
        routes={route.name: route_policy(route) for route in policies.routes},
        key_rpm=policies.key_rpm,
        budget=budget_policy(policies.budget) if policies.budget else None,
        blocked_topics=tuple(sorted(policies.blocked_topics, key=str.casefold)),
        prompts=prompt_configs(policies.prompt_versions, policies.prompt_labels),
    )


def prompt_configs(
    versions: Sequence[tuple[str, PromptVersion]], labels: Sequence[tuple[str, str, int]]
) -> dict[str, PromptConfig]:
    """Prompts with at least one version; a prompt without versions has nothing to serve."""
    by_name: dict[str, dict[int, PromptVersionConfig]] = defaultdict(dict)
    for name, version in versions:
        by_name[name][version.version] = PromptVersionConfig.model_validate(
            {
                "messages": version.messages,
                "variables_schema": version.variables_schema,
                "temperature": version.temperature,
                "response_format": version.response_format,
            }
        )
    labels_by_name: dict[str, dict[str, int]] = defaultdict(dict)
    for name, label, number in labels:
        labels_by_name[name][label] = number
    return {
        name: PromptConfig(versions=numbered, labels=labels_by_name[name])
        for name, numbered in sorted(by_name.items())
    }


def budget_policy(budget: Budget) -> BudgetPolicy:
    return BudgetPolicy(
        limit_micro_inr=budget.limit_micro_inr,
        limit_tokens=budget.limit_tokens,
        strict=budget.strict,
    )


def route_policy(route: Route) -> RoutePolicy:
    return RoutePolicy.model_validate(
        {
            "strategy": route.strategy,
            "candidates": route.candidates,
            "strict_model": route.strict_model,
            "max_attempts": route.max_attempts,
            "per_attempt_timeout_ms": route.per_attempt_timeout_ms,
            "ttft_timeout_ms": route.ttft_timeout_ms,
            "total_deadline_ms": route.total_deadline_ms,
            "max_output_tokens": route.max_output_tokens,
            "cache": {
                "enabled": route.cache_enabled,
                "ttl_s": route.cache_ttl_s,
                "allow_high_temperature": route.cache_allow_high_temperature,
                "semantic": route.cache_semantic,
                "threshold": route.cache_threshold,
            },
            "guardrails": {"pii_mode": route.pii_mode, "schema_repair": route.schema_repair},
            "shadow": (
                {"deployment": route.shadow_deployment, "sample_rate": route.shadow_sample_rate}
                if route.shadow_deployment is not None
                else None
            ),
        }
    )


def catalog_config(rows: CatalogRows, version: int) -> CatalogConfig:
    return CatalogConfig(
        version=version,
        providers=tuple(
            ProviderConfig.model_validate(
                {"name": p.name, "adapter": p.adapter, "base_url": p.base_url}
            )
            for p in rows.providers
        ),
        deployments=tuple(_deployment_config(d, rows.usd_inr_rate) for d in rows.deployments),
    )


def _deployment_config(deployment: Deployment, usd_inr_rate: Decimal) -> DeploymentConfig:
    def to_micro_inr(price_usd: Decimal) -> int:
        return usd_per_mtok_to_micro_inr_per_mtok(price_usd, usd_inr_rate)

    return DeploymentConfig.model_validate(
        {
            "id": deployment.id,
            "provider": deployment.provider_name,
            "model_id": deployment.model_id,
            "tier": deployment.tier,
            "context_window": deployment.context_window,
            "max_output_tokens": deployment.max_output_tokens,
            "supports_tools": deployment.supports_tools,
            "supports_vision": deployment.supports_vision,
            "supports_forced_tool_choice": deployment.supports_forced_tool_choice,
            "prices": TokenPrices(
                input=to_micro_inr(deployment.price_input_usd_per_mtok),
                output=to_micro_inr(deployment.price_output_usd_per_mtok),
                cached_input=to_micro_inr(deployment.price_cached_input_usd_per_mtok),
                cache_write=to_micro_inr(
                    deployment.price_cache_write_usd_per_mtok
                    if deployment.price_cache_write_usd_per_mtok is not None
                    else deployment.price_input_usd_per_mtok
                ),
            ),
            "quality_score": float(deployment.quality_score),
            "request_overrides": deployment.request_overrides,
        }
    )


class ConfigProjector:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def publish_teams(self, configs: Sequence[TeamConfig]) -> None:
        async with self._redis.pipeline(transaction=False) as pipe:
            for config in configs:
                message = ConfigUpdate(update=TeamConfigUpdate(config=config))
                pipe.set(team_config_key(config.team_id), config.model_dump_json())
                pipe.publish(CONFIG_CHANNEL, message.model_dump_json())
            await pipe.execute()

    async def retire_teams(self, configs: Sequence[TeamConfig]) -> None:
        """Forget deleted teams. Gateways that hold one in memory get its inactive config, since
        a deleted key alone would not reach them."""
        async with self._redis.pipeline(transaction=False) as pipe:
            for config in configs:
                message = ConfigUpdate(update=TeamConfigUpdate(config=config))
                pipe.delete(team_config_key(config.team_id))
                pipe.publish(CONFIG_CHANNEL, message.model_dump_json())
            await pipe.execute()

    async def publish_revocations(self, revocations: Sequence[tuple[str, str, int]]) -> None:
        """Mark (team id, key id, seconds to live) keys revoked for the gateway's check."""
        if not revocations:
            return
        async with self._redis.pipeline(transaction=False) as pipe:
            for team_id, key_id, ttl_s in revocations:
                pipe.set(revoked_api_key_key(team_id, key_id), "1", ex=ttl_s)
            await pipe.execute()

    async def publish_catalog(self, config: CatalogConfig) -> None:
        message = ConfigUpdate(update=CatalogUpdate(config=config))
        async with self._redis.pipeline(transaction=False) as pipe:
            pipe.set(CATALOG_KEY, config.model_dump_json())
            pipe.publish(CONFIG_CHANNEL, message.model_dump_json())
            await pipe.execute()
