"""Route policies: named per-team use cases replace the single team routing strategy.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "route_policies",
        sa.Column(
            "team_id",
            sa.Uuid(),
            sa.ForeignKey("teams.id", ondelete="CASCADE", name="fk_route_policies_team_id_teams"),
            primary_key=True,
        ),
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("strategy", sa.String(32), nullable=False),
        sa.Column("candidates", postgresql.ARRAY(sa.String(200)), nullable=False),
        sa.Column("strict_model", sa.Boolean(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("per_attempt_timeout_ms", sa.Integer(), nullable=False),
        sa.Column("ttft_timeout_ms", sa.Integer(), nullable=False),
        sa.Column("total_deadline_ms", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "name ~ '^[a-z0-9][a-z0-9_-]{0,63}$'", name="ck_route_policies_name_format"
        ),
        sa.CheckConstraint(
            "strategy IN ('cheapest', 'fastest', 'best_quality')",
            name="ck_route_policies_strategy",
        ),
        sa.CheckConstraint(
            "max_attempts BETWEEN 1 AND 10", name="ck_route_policies_max_attempts_range"
        ),
        sa.CheckConstraint(
            "per_attempt_timeout_ms > 0 AND ttft_timeout_ms > 0 "
            "AND per_attempt_timeout_ms <= total_deadline_ms "
            "AND ttft_timeout_ms <= total_deadline_ms",
            name="ck_route_policies_timeouts_fit_deadline",
        ),
    )
    op.execute(
        "INSERT INTO route_policies (team_id, name, strategy, candidates, strict_model, "
        "max_attempts, per_attempt_timeout_ms, ttft_timeout_ms, total_deadline_ms) "
        "SELECT id, 'default', default_strategy, '{}', false, 4, 60000, 15000, 120000 FROM teams"
    )
    op.drop_constraint("ck_teams_default_strategy", "teams", type_="check")
    op.drop_column("teams", "default_strategy")


def downgrade() -> None:
    op.add_column("teams", sa.Column("default_strategy", sa.String(32), nullable=True))
    op.execute(
        "UPDATE teams SET default_strategy = CASE route_policies.strategy "
        "WHEN 'best_quality' THEN 'best_quality' ELSE 'cheapest' END "
        "FROM route_policies WHERE route_policies.team_id = teams.id "
        "AND route_policies.name = 'default'"
    )
    op.alter_column("teams", "default_strategy", nullable=False)
    op.create_check_constraint(
        "ck_teams_default_strategy", "teams", "default_strategy IN ('cheapest', 'best_quality')"
    )
    op.drop_table("route_policies")
