"""Variables and triggers of workflows. Steps from before stay as they are: see StepSpec."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("workflows") as t:
        t.add_column(sa.Column("variables", sa.JSON(), nullable=False, server_default="[]"))
        t.add_column(sa.Column("triggers", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    with op.batch_alter_table("workflows") as t:
        t.drop_column("triggers")
        t.drop_column("variables")
