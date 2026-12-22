"""Initial schema: organizations, teams, API keys, budgets, blocked topics, model catalog.

Revision ID: 0001
Revises:
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamp(name: str, *, nullable: bool = False, default_now: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default_now else None,
    )


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False),
        _timestamp("created_at", default_now=True),
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
    )
    op.create_table(
        "teams",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "org_id",
            sa.Uuid(),
            sa.ForeignKey(
                "organizations.id", ondelete="RESTRICT", name="fk_teams_org_id_organizations"
            ),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("default_strategy", sa.String(32), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.UniqueConstraint("org_id", "slug", name="uq_teams_org_id"),
        sa.CheckConstraint(
            "default_strategy IN ('cheapest', 'best_quality')",
            name="ck_teams_default_strategy",
        ),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "team_id",
            sa.Uuid(),
            sa.ForeignKey("teams.id", ondelete="CASCADE", name="fk_api_keys_team_id_teams"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("rpm_limit", sa.Integer(), nullable=True),
        _timestamp("expires_at"),
        _timestamp("revoked_at", nullable=True),
        _timestamp("created_at", default_now=True),
        sa.CheckConstraint("rpm_limit > 0", name="ck_api_keys_rpm_limit_positive"),
    )
    # Supports the team -> keys lookup and the ON DELETE CASCADE scan.
    op.create_index("ix_api_keys_team_id", "api_keys", ["team_id"])
    op.create_table(
        "budgets",
        sa.Column(
            "team_id",
            sa.Uuid(),
            sa.ForeignKey("teams.id", ondelete="CASCADE", name="fk_budgets_team_id_teams"),
            primary_key=True,
        ),
        sa.Column("period", sa.String(16), nullable=False),
        sa.Column("limit_micro_inr", sa.BigInteger(), nullable=True),
        sa.Column("limit_tokens", sa.BigInteger(), nullable=True),
        sa.CheckConstraint("period = 'monthly'", name="ck_budgets_period"),
        sa.CheckConstraint("limit_micro_inr >= 0", name="ck_budgets_limit_micro_inr_non_negative"),
        sa.CheckConstraint("limit_tokens >= 0", name="ck_budgets_limit_tokens_non_negative"),
    )
    op.create_table(
        "blocked_topics",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "team_id",
            sa.Uuid(),
            sa.ForeignKey("teams.id", ondelete="CASCADE", name="fk_blocked_topics_team_id_teams"),
            nullable=False,
        ),
        sa.Column("topic", sa.String(200), nullable=False),
        _timestamp("created_at", default_now=True),
        sa.UniqueConstraint("team_id", "topic", name="uq_blocked_topics_team_id"),
    )
    op.create_table(
        "providers",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("adapter", sa.String(32), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "adapter IN ('openai_compatible', 'anthropic')", name="ck_providers_adapter"
        ),
    )
    op.create_table(
        "deployments",
        sa.Column("id", sa.String(200), primary_key=True),
        sa.Column(
            "provider_name",
            sa.String(64),
            sa.ForeignKey(
                "providers.name", ondelete="RESTRICT", name="fk_deployments_provider_name_providers"
            ),
            nullable=False,
        ),
        sa.Column("model_id", sa.String(200), nullable=False),
        sa.Column("tier", sa.String(16), nullable=False),
        sa.Column("context_window", sa.Integer(), nullable=False),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False),
        sa.Column("supports_tools", sa.Boolean(), nullable=False),
        sa.Column("supports_vision", sa.Boolean(), nullable=False),
        sa.Column("supports_forced_tool_choice", sa.Boolean(), nullable=False),
        sa.Column("price_input_usd_per_mtok", sa.Numeric(12, 6), nullable=False),
        sa.Column("price_output_usd_per_mtok", sa.Numeric(12, 6), nullable=False),
        sa.Column("price_cached_input_usd_per_mtok", sa.Numeric(12, 6), nullable=False),
        sa.Column("quality_score", sa.Numeric(4, 3), nullable=False),
        sa.Column("request_overrides", postgresql.JSONB(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("provider_name", "model_id", name="uq_deployments_provider_name"),
        sa.CheckConstraint("tier IN ('small', 'large')", name="ck_deployments_tier"),
        sa.CheckConstraint("context_window > 0", name="ck_deployments_context_window_positive"),
        sa.CheckConstraint(
            "max_output_tokens > 0", name="ck_deployments_max_output_tokens_positive"
        ),
        sa.CheckConstraint(
            "price_input_usd_per_mtok >= 0 AND price_output_usd_per_mtok >= 0 "
            "AND price_cached_input_usd_per_mtok >= 0",
            name="ck_deployments_prices_non_negative",
        ),
        sa.CheckConstraint(
            "quality_score BETWEEN 0 AND 1", name="ck_deployments_quality_score_range"
        ),
    )
    op.create_table(
        "fx_rates",
        sa.Column("currency_pair", sa.String(7), primary_key=True),
        sa.Column("effective_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("rate", sa.Numeric(12, 6), nullable=False),
        sa.CheckConstraint("rate > 0", name="ck_fx_rates_rate_positive"),
    )


def downgrade() -> None:
    for table in (
        "fx_rates",
        "deployments",
        "providers",
        "blocked_topics",
        "budgets",
        "api_keys",
        "teams",
        "organizations",
    ):
        op.drop_table(table)
