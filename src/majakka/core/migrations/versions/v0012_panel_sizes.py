"""The sizes that each user gave the panels on the pages of plugins."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "panel_sizes",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("panel", sa.String(140), primary_key=True),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("panel_sizes")
