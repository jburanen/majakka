"""The widgets that each user has in the title bar of a page."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("layouts") as t:
        t.add_column(sa.Column("widgets", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("layouts") as t:
        t.drop_column("widgets")
