"""Shadow candidate per route.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Nullable: existing routes have no shadow candidate.
    op.add_column("route_policies", sa.Column("shadow_deployment", sa.String(200)))
    op.add_column("route_policies", sa.Column("shadow_sample_rate", sa.Float()))
    op.create_check_constraint(
        "ck_route_policies_shadow_complete",
        "route_policies",
        "(shadow_deployment IS NULL) = (shadow_sample_rate IS NULL)",
    )
    op.create_check_constraint(
        "ck_route_policies_shadow_sample_rate_range",
        "route_policies",
        "shadow_sample_rate BETWEEN 0 AND 1",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_route_policies_shadow_sample_rate_range", "route_policies", type_="check"
    )
    op.drop_constraint("ck_route_policies_shadow_complete", "route_policies", type_="check")
    op.drop_column("route_policies", "shadow_sample_rate")
    op.drop_column("route_policies", "shadow_deployment")
