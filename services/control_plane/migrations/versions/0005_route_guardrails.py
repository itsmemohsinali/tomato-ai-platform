"""Guardrail settings per route.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing routes get the defaults of a new route; the server defaults are dropped after,
    # so every insert must state the values, as for the other route columns.
    columns = (
        sa.Column("pii_mode", sa.String(16), nullable=False, server_default="redact"),
        sa.Column("schema_repair", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    for column in columns:
        op.add_column("route_policies", column)
        op.alter_column("route_policies", column.name, server_default=None)
    op.create_check_constraint(
        "ck_route_policies_pii_mode", "route_policies", "pii_mode IN ('redact', 'block')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_route_policies_pii_mode", "route_policies", type_="check")
    for name in ("schema_repair", "pii_mode"):
        op.drop_column("route_policies", name)
