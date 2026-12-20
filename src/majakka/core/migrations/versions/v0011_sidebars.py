"""Each user's order of the sidebar."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sidebars",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("entries", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("sidebars")
