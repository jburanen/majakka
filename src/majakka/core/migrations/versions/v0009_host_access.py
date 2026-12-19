"""The last known result of testing Majakka's account on each host."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "host_access",
        sa.Column("host_id", sa.String(128), primary_key=True),
        sa.Column("known", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("host_access")
