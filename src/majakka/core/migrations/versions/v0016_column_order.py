"""The order of the columns that each user chose for the tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("table_columns") as t:
        t.add_column(sa.Column("sequence", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    with op.batch_alter_table("table_columns") as t:
        t.drop_column("sequence")
