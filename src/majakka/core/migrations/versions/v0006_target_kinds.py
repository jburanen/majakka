"""Targets get a kind with its own settings, and a ping choice.

The connection becomes an address and the settings of the Linux or Windows kind.
Groups become tags.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

NEW: dict[str, sa.types.TypeEngine[Any]] = {
    "address": sa.String(253),
    "ping": sa.Boolean(),
    "settings": sa.JSON(),
    "secret_refs": sa.JSON(),
}
OLD: dict[str, sa.types.TypeEngine[Any]] = {"connection": sa.JSON(), "groups": sa.JSON()}
TARGETS = sa.table(
    "targets",
    sa.column("id", sa.String),
    sa.column("kind", sa.String),
    sa.column("tags", sa.JSON),
    *(sa.column(n, t) for n, t in {**NEW, **OLD}.items()),
)


def _convert(row: Any) -> dict[str, Any]:
    c = row.connection
    windows = c.get("transport") == "winrm"
    ref = c.get("credential_ref")
    settings: dict[str, Any] = {"username": c.get("username") or ""}
    secret = "password"  # noqa: S105 - a field name
    if not windows:
        password = c.get("options", {}).get("auth") == "password"
        secret = "password" if password else "ssh_key"
        settings |= {
            "auth": "password" if password else "key",
            "port": c.get("port") or 22,
            "skip_host_key_check": not c.get("verify_host_key", True),
        }
    return {
        "kind": "windows" if windows else "linux",
        "address": c["address"],
        "ping": False,
        "settings": settings,
        "secret_refs": {secret: ref} if ref else {},
        "tags": sorted({*row.tags, *row.groups}),
    }


def upgrade() -> None:
    with op.batch_alter_table("targets") as batch:
        for name, type_ in NEW.items():
            batch.add_column(sa.Column(name, type_, nullable=True))
    conn = op.get_bind()
    for row in conn.execute(sa.select(TARGETS)).all():
        conn.execute(sa.update(TARGETS).where(TARGETS.c.id == row.id).values(**_convert(row)))
    with op.batch_alter_table("targets") as batch:
        for name, type_ in NEW.items():
            batch.alter_column(name, existing_type=type_, nullable=False)
        for name in OLD:
            batch.drop_column(name)


def downgrade() -> None:
    with op.batch_alter_table("targets") as batch:
        for name, type_ in OLD.items():
            batch.add_column(sa.Column(name, type_, nullable=True))
    conn = op.get_bind()
    for row in conn.execute(sa.select(TARGETS)).all():
        s = row.settings
        connection = {
            "transport": "winrm" if row.kind == "windows" else "ssh",
            "address": row.address,
            "port": s.get("port"),
            "username": s.get("username") or None,
            "credential_ref": next(iter(row.secret_refs.values()), None),
            "verify_host_key": not s.get("skip_host_key_check", False),
            "options": {"auth": s["auth"]} if "auth" in s else {},
        }
        values = {"kind": "host", "connection": connection, "groups": []}
        conn.execute(sa.update(TARGETS).where(TARGETS.c.id == row.id).values(**values))
    with op.batch_alter_table("targets") as batch:
        for name, type_ in OLD.items():
            batch.alter_column(name, existing_type=type_, nullable=False)
        for name in NEW:
            batch.drop_column(name)
