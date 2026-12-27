"""Meaning-match settings of a route's response cache.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing routes get the defaults of a new route, as in 0004.
    columns = (
        sa.Column("cache_semantic", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("cache_threshold", sa.Float(), nullable=False, server_default="0.92"),
    )
    for column in columns:
        op.add_column("route_policies", column)
        op.alter_column("route_policies", column.name, server_default=None)
    op.create_check_constraint(
        "ck_route_policies_cache_threshold_range",
        "route_policies",
        "cache_threshold BETWEEN 0.8 AND 1",
    )


def downgrade() -> None:
    op.drop_constraint("ck_route_policies_cache_threshold_range", "route_policies", type_="check")
    for name in ("cache_threshold", "cache_semantic"):
        op.drop_column("route_policies", name)
