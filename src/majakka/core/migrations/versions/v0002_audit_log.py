"""Audit log: what was acted on, from where, and whether it worked."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("audit") as batch:
        batch.alter_column(
            "target_id",
            new_column_name="subject",
            existing_type=sa.String(128),
            existing_nullable=True,
        )
        batch.add_column(sa.Column("client", sa.String(64)))
        batch.add_column(
            sa.Column("outcome", sa.String(16), nullable=False, server_default="success")
        )


def downgrade() -> None:
    with op.batch_alter_table("audit") as batch:
        batch.drop_column("outcome")
        batch.drop_column("client")
        batch.alter_column(
            "subject",
            new_column_name="target_id",
            existing_type=sa.String(128),
            existing_nullable=True,
        )
