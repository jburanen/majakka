"""What each user chose for themselves only, such as dark or light."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preferences",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("values", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("preferences")
