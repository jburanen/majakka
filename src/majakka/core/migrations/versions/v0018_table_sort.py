"""How each user sorted the tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("table_columns") as t:
        t.add_column(sa.Column("sort", sa.String(201), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("table_columns") as t:
        t.drop_column("sort")
