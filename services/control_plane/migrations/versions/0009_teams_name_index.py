"""Index for the paged team list.

`ix_teams_name (name, id)` serves `TeamRepository.page`: teams by name, starting behind the last
row of the previous page. One page then reads only its own rows, however many teams exist.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_teams_name", "teams", ["name", "id"])


def downgrade() -> None:
    op.drop_index("ix_teams_name", "teams")
