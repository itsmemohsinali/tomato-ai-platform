"""Budgets and limits: strict budgets, cache-write prices, route output cap.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_PRICE_CHECK = (
    "price_input_usd_per_mtok >= 0 AND price_output_usd_per_mtok >= 0 "
    "AND price_cached_input_usd_per_mtok >= 0"
)


def upgrade() -> None:
    op.add_column(
        "budgets", sa.Column("strict", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.alter_column("budgets", "strict", server_default=None)
    op.create_check_constraint(
        "ck_budgets_has_a_limit",
        "budgets",
        "limit_micro_inr IS NOT NULL OR limit_tokens IS NOT NULL",
    )

    op.add_column(
        "deployments", sa.Column("price_cache_write_usd_per_mtok", sa.Numeric(12, 6), nullable=True)
    )
    op.drop_constraint("ck_deployments_prices_non_negative", "deployments", type_="check")
    op.create_check_constraint(
        "ck_deployments_prices_non_negative",
        "deployments",
        f"{OLD_PRICE_CHECK} AND price_cache_write_usd_per_mtok >= 0",
    )

    op.add_column("route_policies", sa.Column("max_output_tokens", sa.Integer(), nullable=True))
    op.create_check_constraint(
        "ck_route_policies_max_output_tokens_positive", "route_policies", "max_output_tokens > 0"
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_route_policies_max_output_tokens_positive", "route_policies", type_="check"
    )
    op.drop_column("route_policies", "max_output_tokens")

    op.drop_constraint("ck_deployments_prices_non_negative", "deployments", type_="check")
    op.create_check_constraint("ck_deployments_prices_non_negative", "deployments", OLD_PRICE_CHECK)
    op.drop_column("deployments", "price_cache_write_usd_per_mtok")

    op.drop_constraint("ck_budgets_has_a_limit", "budgets", type_="check")
    op.drop_column("budgets", "strict")
