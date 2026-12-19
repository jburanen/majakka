"""Targets record which plugins were chosen to use them."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("targets") as batch:
        batch.add_column(sa.Column("plugins", sa.JSON(), nullable=True))
    targets = sa.table("targets", sa.column("plugins", sa.JSON))
    op.execute(sa.update(targets).values(plugins=[]))
    with op.batch_alter_table("targets") as batch:
        batch.alter_column("plugins", existing_type=sa.JSON(), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("targets") as batch:
        batch.drop_column("plugins")
