"""Response cache settings per route.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing routes get the defaults of a new route; the server defaults are dropped after,
    # so every insert must state the values, as for the other route columns.
    columns = (
        sa.Column("cache_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("cache_ttl_s", sa.Integer(), nullable=False, server_default="3600"),
        sa.Column(
            "cache_allow_high_temperature", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    for column in columns:
        op.add_column("route_policies", column)
        op.alter_column("route_policies", column.name, server_default=None)
    op.create_check_constraint(
        "ck_route_policies_cache_ttl_range", "route_policies", "cache_ttl_s BETWEEN 60 AND 604800"
    )


def downgrade() -> None:
    op.drop_constraint("ck_route_policies_cache_ttl_range", "route_policies", type_="check")
    for name in ("cache_allow_high_temperature", "cache_ttl_s", "cache_enabled"):
        op.drop_column("route_policies", name)
