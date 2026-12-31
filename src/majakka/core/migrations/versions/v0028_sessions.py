"""Sessions that ended before they expired, and from when those of a user or login method count."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

TABLES = ("local_users", "auth_providers")


def upgrade() -> None:
    op.create_table(
        "ended_sessions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("until", sa.Float(), nullable=False),
    )
    for table in TABLES:
        with op.batch_alter_table(table) as t:
            t.add_column(
                sa.Column("sessions_since", sa.Float(), nullable=False, server_default="0")
            )


def downgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as t:
            t.drop_column("sessions_since")
    op.drop_table("ended_sessions")
