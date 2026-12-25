"""Eval datasets, runs, variants and results; the answer format of a prompt version.

Indexes, each serving a real query:
- `uq_datasets_team_id (team_id, name)`: a team's datasets, and lookup by name;
- `ix_dataset_items_dataset_id (dataset_id, id)`: a dataset's items in order, paged by id;
- `ix_eval_runs_team_id (team_id, id)`: a team's runs, newest first (UUIDv7 ids);
- `uq_eval_variants_run_id (run_id, prompt_version, deployment_id)`: a run's variants;
- `pk_eval_results (run_id, item_id, variant_id)`: one result per job (a redelivered job is a
  no-op), the per-run report and the run's progress count.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _created_at() -> sa.Column[sa.DateTime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def upgrade() -> None:
    # Adding a column is not an UPDATE: existing versions keep their content (no format).
    op.add_column("prompt_versions", sa.Column("response_format", JSONB(), nullable=True))
    op.create_table(
        "datasets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        _created_at(),
        sa.PrimaryKeyConstraint("id", name="pk_datasets"),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_datasets_team_id_teams", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("team_id", "name", name="uq_datasets_team_id"),
        sa.CheckConstraint("name ~ '^[a-z0-9][a-z0-9-]{0,63}$'", name="ck_datasets_name_format"),
    )
    op.create_table(
        "dataset_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("variables", JSONB(), nullable=False),
        sa.Column("expected", JSONB(), nullable=True),
        sa.Column("tags", ARRAY(sa.String(64)), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_dataset_items"),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name="fk_dataset_items_dataset_id_datasets",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_dataset_items_dataset_id", "dataset_items", ["dataset_id", "id"])
    op.create_table(
        "eval_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=False),
        sa.Column("prompt_id", sa.Uuid(), nullable=False),
        sa.Column("scorer", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("expected_results", sa.Integer(), nullable=False),
        _created_at(),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_eval_runs"),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_eval_runs_team_id_teams", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["datasets.id"],
            name="fk_eval_runs_dataset_id_datasets",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_id"],
            ["prompts.id"],
            name="fk_eval_runs_prompt_id_prompts",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("status IN ('queued', 'running', 'done')", name="ck_eval_runs_status"),
        sa.CheckConstraint("expected_results > 0", name="ck_eval_runs_expected_results_positive"),
    )
    op.create_index("ix_eval_runs_team_id", "eval_runs", ["team_id", "id"])
    op.create_table(
        "eval_variants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("prompt_version", sa.Integer(), nullable=False),
        sa.Column("deployment_id", sa.String(200), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_eval_variants"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["eval_runs.id"],
            name="fk_eval_variants_run_id_eval_runs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"],
            ["deployments.id"],
            name="fk_eval_variants_deployment_id_deployments",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "run_id", "prompt_version", "deployment_id", name="uq_eval_variants_run_id"
        ),
    )
    op.create_table(
        "eval_results",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("item_id", sa.Uuid(), nullable=False),
        sa.Column("variant_id", sa.Uuid(), nullable=False),
        sa.Column("output", sa.String(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_micro_inr", sa.BigInteger(), nullable=False),
        sa.Column("served_model", sa.String(200), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("trace_id", sa.String(64), nullable=True),
        _created_at(),
        sa.PrimaryKeyConstraint("run_id", "item_id", "variant_id", name="pk_eval_results"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["eval_runs.id"],
            name="fk_eval_results_run_id_eval_runs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["dataset_items.id"],
            name="fk_eval_results_item_id_dataset_items",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["eval_variants.id"],
            name="fk_eval_results_variant_id_eval_variants",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("score BETWEEN 0 AND 1", name="ck_eval_results_score_range"),
        sa.CheckConstraint("cost_micro_inr >= 0", name="ck_eval_results_cost_non_negative"),
    )


def downgrade() -> None:
    op.drop_table("eval_results")
    op.drop_table("eval_variants")
    op.drop_index("ix_eval_runs_team_id", table_name="eval_runs")
    op.drop_table("eval_runs")
    op.drop_index("ix_dataset_items_dataset_id", table_name="dataset_items")
    op.drop_table("dataset_items")
    op.drop_table("datasets")
    op.drop_column("prompt_versions", "response_format")
