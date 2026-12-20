"""The order that each user chose for the panels on the pages of plugins."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "panel_orders",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("page", sa.String(140), primary_key=True),
        sa.Column("panels", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("panel_orders")
