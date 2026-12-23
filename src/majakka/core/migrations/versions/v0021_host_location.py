"""Where each host is, as free text."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("hosts") as t:
        t.add_column(sa.Column("location", sa.String(200), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("hosts") as t:
        t.drop_column("location")
