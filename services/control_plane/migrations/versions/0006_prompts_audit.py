"""Prompt registry (prompts, immutable versions, labels) and the audit log.

Indexes come only from the keys, each serving a real query:
- `uq_prompts_team_id (team_id, name)`: a team's prompts, and lookup by name;
- `uq_prompt_versions_prompt_id (prompt_id, version)`: a prompt's versions, the next number;
- `pk_prompt_labels (prompt_id, label)`: a prompt's labels;
- `pk_audit_log (id)`: UUIDv7 ids sort by time, so the newest-first listing uses the key.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IMMUTABLE_FUNCTION = """
CREATE FUNCTION prompt_versions_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'prompt versions are immutable; add a new version instead'
        USING ERRCODE = 'restrict_violation';
END;
$$
"""
_IMMUTABLE_TRIGGER = """
CREATE TRIGGER prompt_versions_immutable
BEFORE UPDATE ON prompt_versions
FOR EACH ROW EXECUTE FUNCTION prompt_versions_immutable()
"""


def upgrade() -> None:
    op.create_table(
        "prompts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_prompts"),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_prompts_team_id_teams", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("team_id", "name", name="uq_prompts_team_id"),
        sa.CheckConstraint("name ~ '^[a-z0-9][a-z0-9-]{0,63}$'", name="ck_prompts_name_format"),
    )
    op.create_table(
        "prompt_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("prompt_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("messages", JSONB(), nullable=False),
        sa.Column("variables_schema", JSONB(), nullable=False),
        sa.Column("temperature", sa.Float(), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_prompt_versions"),
        sa.ForeignKeyConstraint(
            ["prompt_id"],
            ["prompts.id"],
            name="fk_prompt_versions_prompt_id_prompts",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("prompt_id", "version", name="uq_prompt_versions_prompt_id"),
        sa.CheckConstraint("version > 0", name="ck_prompt_versions_version_positive"),
        sa.CheckConstraint(
            "temperature BETWEEN 0 AND 2", name="ck_prompt_versions_temperature_range"
        ),
    )
    op.execute(_IMMUTABLE_FUNCTION)
    op.execute(_IMMUTABLE_TRIGGER)
    op.create_table(
        "prompt_labels",
        sa.Column("prompt_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("prompt_id", "label", name="pk_prompt_labels"),
        sa.ForeignKeyConstraint(
            ["prompt_id"],
            ["prompts.id"],
            name="fk_prompt_labels_prompt_id_prompts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["prompt_id", "version"],
            ["prompt_versions.prompt_id", "prompt_versions.version"],
            name="fk_prompt_labels_version",
        ),
        sa.CheckConstraint(
            "label ~ '^[a-z0-9][a-z0-9-]{0,31}$'", name="ck_prompt_labels_label_format"
        ),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target_type", sa.String(32), nullable=False),
        sa.Column("target_id", sa.String(64), nullable=False),
        sa.Column("details", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_audit_log"),
    )


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("prompt_labels")
    op.execute("DROP TRIGGER prompt_versions_immutable ON prompt_versions")
    op.execute("DROP FUNCTION prompt_versions_immutable()")
    op.drop_table("prompt_versions")
    op.drop_table("prompts")
