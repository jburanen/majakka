"""The rows that each user marked as favorites in the tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("table_columns") as t:
        t.add_column(sa.Column("favorites", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    with op.batch_alter_table("table_columns") as t:
        t.drop_column("favorites")
