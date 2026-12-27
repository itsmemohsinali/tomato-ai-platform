"""Control-plane tables. Integrity rules live in the database as constraints."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tomato_control.db import Base

ROUTING_STRATEGIES = ("cheapest", "fastest", "best_quality")
PROVIDER_ADAPTERS = ("openai_compatible", "anthropic")
DEPLOYMENT_TIERS = ("small", "large")
PII_MODES = ("redact", "block")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (
        UniqueConstraint("org_id", "slug"),
        Index("ix_teams_name", "name", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Route(Base):
    """One named use case of a team (`X-Tomato-Route`) and how it routes and retries."""

    __tablename__ = "route_policies"
    __table_args__ = (
        CheckConstraint("name ~ '^[a-z0-9][a-z0-9_-]{0,63}$'", name="name_format"),
        CheckConstraint(_in_list("strategy", ROUTING_STRATEGIES), name="strategy"),
        CheckConstraint("max_attempts BETWEEN 1 AND 10", name="max_attempts_range"),
        CheckConstraint(
            "per_attempt_timeout_ms > 0 AND ttft_timeout_ms > 0 "
            "AND per_attempt_timeout_ms <= total_deadline_ms "
            "AND ttft_timeout_ms <= total_deadline_ms",
            name="timeouts_fit_deadline",
        ),
        CheckConstraint("max_output_tokens > 0", name="max_output_tokens_positive"),
        CheckConstraint("cache_ttl_s BETWEEN 60 AND 604800", name="cache_ttl_range"),
        CheckConstraint("cache_threshold BETWEEN 0.8 AND 1", name="cache_threshold_range"),
        CheckConstraint(_in_list("pii_mode", PII_MODES), name="pii_mode"),
        # A shadow candidate and its sample rate are set together or not at all.
        CheckConstraint(
            "(shadow_deployment IS NULL) = (shadow_sample_rate IS NULL)", name="shadow_complete"
        ),
        CheckConstraint("shadow_sample_rate BETWEEN 0 AND 1", name="shadow_sample_rate_range"),
    )

    team_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    strategy: Mapped[str] = mapped_column(String(32))
    candidates: Mapped[list[str]] = mapped_column(ARRAY(String(200)))
    strict_model: Mapped[bool]
    max_attempts: Mapped[int]
    per_attempt_timeout_ms: Mapped[int]
    ttft_timeout_ms: Mapped[int]
    total_deadline_ms: Mapped[int]
    max_output_tokens: Mapped[int | None]
    cache_enabled: Mapped[bool]
    cache_ttl_s: Mapped[int]
    cache_allow_high_temperature: Mapped[bool]
    cache_semantic: Mapped[bool]
    cache_threshold: Mapped[float] = mapped_column(Float)
    pii_mode: Mapped[str] = mapped_column(String(16))
    schema_repair: Mapped[bool]
    shadow_deployment: Mapped[str | None] = mapped_column(String(200))
    shadow_sample_rate: Mapped[float | None] = mapped_column(Float)


class ApiKey(Base):
    """Metadata only: the signed key itself is shown once and never stored."""

    __tablename__ = "api_keys"
    __table_args__ = (CheckConstraint("rpm_limit > 0", name="rpm_limit_positive"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    team_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    last4: Mapped[str] = mapped_column(String(4))
    rpm_limit: Mapped[int | None]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Budget(Base):
    __tablename__ = "budgets"
    __table_args__ = (
        CheckConstraint("period = 'monthly'", name="period"),
        CheckConstraint("limit_micro_inr >= 0", name="limit_micro_inr_non_negative"),
        CheckConstraint("limit_tokens >= 0", name="limit_tokens_non_negative"),
        CheckConstraint(
            "limit_micro_inr IS NOT NULL OR limit_tokens IS NOT NULL", name="has_a_limit"
        ),
    )

    team_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True
    )
    period: Mapped[str] = mapped_column(String(16), default="monthly")
    limit_micro_inr: Mapped[int | None] = mapped_column(BigInteger)
    limit_tokens: Mapped[int | None] = mapped_column(BigInteger)
    strict: Mapped[bool] = mapped_column(default=False)


class BlockedTopic(Base):
    __tablename__ = "blocked_topics"
    __table_args__ = (UniqueConstraint("team_id", "topic"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    topic: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Provider(Base):
    __tablename__ = "providers"
    __table_args__ = (CheckConstraint(_in_list("adapter", PROVIDER_ADAPTERS), name="adapter"),)

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    adapter: Mapped[str] = mapped_column(String(32))
    base_url: Mapped[str] = mapped_column(String(500))
    is_enabled: Mapped[bool] = mapped_column(default=True)


class Deployment(Base):
    __tablename__ = "deployments"
    __table_args__ = (
        UniqueConstraint("provider_name", "model_id"),
        CheckConstraint(_in_list("tier", DEPLOYMENT_TIERS), name="tier"),
        CheckConstraint("context_window > 0", name="context_window_positive"),
        CheckConstraint("max_output_tokens > 0", name="max_output_tokens_positive"),
        CheckConstraint(
            "price_input_usd_per_mtok >= 0 AND price_output_usd_per_mtok >= 0 "
            "AND price_cached_input_usd_per_mtok >= 0 "
            "AND price_cache_write_usd_per_mtok >= 0",
            name="prices_non_negative",
        ),
        CheckConstraint("quality_score BETWEEN 0 AND 1", name="quality_score_range"),
    )

    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    provider_name: Mapped[str] = mapped_column(ForeignKey("providers.name", ondelete="RESTRICT"))
    model_id: Mapped[str] = mapped_column(String(200))
    tier: Mapped[str] = mapped_column(String(16))
    context_window: Mapped[int]
    max_output_tokens: Mapped[int]
    supports_tools: Mapped[bool]
    supports_vision: Mapped[bool]
    supports_forced_tool_choice: Mapped[bool]
    price_input_usd_per_mtok: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    price_output_usd_per_mtok: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    price_cached_input_usd_per_mtok: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    # NULL means cache writes cost the same as plain input.
    price_cache_write_usd_per_mtok: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    quality_score: Mapped[Decimal] = mapped_column(Numeric(4, 3))
    request_overrides: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    is_enabled: Mapped[bool] = mapped_column(default=True)


class FxRate(Base):
    __tablename__ = "fx_rates"
    __table_args__ = (CheckConstraint("rate > 0", name="rate_positive"),)

    currency_pair: Mapped[str] = mapped_column(String(7), primary_key=True)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    rate: Mapped[Decimal] = mapped_column(Numeric(12, 6))


class Prompt(Base):
    """A named prompt of one team; its content lives in immutable versions."""

    __tablename__ = "prompts"
    __table_args__ = (
        UniqueConstraint("team_id", "name"),
        CheckConstraint("name ~ '^[a-z0-9][a-z0-9-]{0,63}$'", name="name_format"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PromptVersion(Base):
    """Never changed once written: a database trigger rejects every UPDATE (migration 0006)."""

    __tablename__ = "prompt_versions"
    __table_args__ = (
        UniqueConstraint("prompt_id", "version"),
        CheckConstraint("version > 0", name="version_positive"),
        CheckConstraint("temperature BETWEEN 0 AND 2", name="temperature_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    prompt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prompts.id", ondelete="CASCADE"))
    version: Mapped[int]
    messages: Mapped[list[dict[str, str]]] = mapped_column(JSONB)
    variables_schema: Mapped[dict[str, Any]] = mapped_column(JSONB)
    temperature: Mapped[float | None] = mapped_column(Float)
    # The answer format the version asks for (`json_object` or `json_schema`); added by 0007.
    response_format: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PromptLabel(Base):
    """A movable name (`production`, `staging`) for one version of the same prompt.

    The composite foreign key makes the database refuse a label that points at another
    prompt's version.
    """

    __tablename__ = "prompt_labels"
    __table_args__ = (
        ForeignKeyConstraint(
            ["prompt_id", "version"],
            ["prompt_versions.prompt_id", "prompt_versions.version"],
            name="fk_prompt_labels_version",
        ),
        CheckConstraint("label ~ '^[a-z0-9][a-z0-9-]{0,31}$'", name="label_format"),
    )

    prompt_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("prompts.id", ondelete="CASCADE"), primary_key=True
    )
    label: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuditEntry(Base):
    """One administrative change, written in the same transaction as the change itself.

    Ids are UUIDv7, so they sort by time and serve as the listing cursor without another index.
    """

    __tablename__ = "audit_log"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


EVAL_RUN_STATUSES = ("queued", "running", "done")


class Dataset(Base):
    __tablename__ = "datasets"
    __table_args__ = (
        UniqueConstraint("team_id", "name"),
        CheckConstraint("name ~ '^[a-z0-9][a-z0-9-]{0,63}$'", name="name_format"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DatasetItem(Base):
    __tablename__ = "dataset_items"
    __table_args__ = (Index("ix_dataset_items_dataset_id", "dataset_id", "id"),)

    # UUIDv7: ids sort in import order, so they double as the paging cursor.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"))
    variables: Mapped[dict[str, Any]] = mapped_column(JSONB)
    expected: Mapped[Any] = mapped_column(JSONB, nullable=True)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String(64)), default=list)


class EvalRun(Base):
    __tablename__ = "eval_runs"
    __table_args__ = (
        Index("ix_eval_runs_team_id", "team_id", "id"),
        CheckConstraint(_in_list("status", EVAL_RUN_STATUSES), name="status"),
        CheckConstraint("expected_results > 0", name="expected_results_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    # Kept while runs refer to them: a report must stay explainable.
    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id", ondelete="RESTRICT"))
    prompt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prompts.id", ondelete="RESTRICT"))
    scorer: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    expected_results: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvalVariant(Base):
    """One prompt version on one deployment within a run."""

    __tablename__ = "eval_variants"
    __table_args__ = (UniqueConstraint("run_id", "prompt_version", "deployment_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("eval_runs.id", ondelete="CASCADE"))
    prompt_version: Mapped[int]
    deployment_id: Mapped[str] = mapped_column(
        String(200), ForeignKey("deployments.id", ondelete="RESTRICT")
    )


class EvalResult(Base):
    """One item answered by one variant. The key makes a redelivered job a no-op."""

    __tablename__ = "eval_results"
    __table_args__ = (
        CheckConstraint("score BETWEEN 0 AND 1", name="score_range"),
        CheckConstraint("cost_micro_inr >= 0", name="cost_non_negative"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("eval_runs.id", ondelete="CASCADE"), primary_key=True
    )
    item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dataset_items.id", ondelete="CASCADE"), primary_key=True
    )
    variant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("eval_variants.id", ondelete="CASCADE"), primary_key=True
    )
    output: Mapped[str] = mapped_column(default="")
    score: Mapped[float] = mapped_column(Float)
    latency_ms: Mapped[int]
    prompt_tokens: Mapped[int] = mapped_column(default=0)
    completion_tokens: Mapped[int] = mapped_column(default=0)
    cost_micro_inr: Mapped[int] = mapped_column(BigInteger, default=0)
    served_model: Mapped[str] = mapped_column(String(200), default="")
    # Set when the call failed; such a result scores 0 and counts in the error rate.
    error: Mapped[str | None]
    trace_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
