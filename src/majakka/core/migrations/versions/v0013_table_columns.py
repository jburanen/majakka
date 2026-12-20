"""The columns that each user chose for the tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "table_columns",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("table_id", sa.String(200), primary_key=True),
        sa.Column("columns", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("table_columns")
