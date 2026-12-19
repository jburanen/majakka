"""Targets become hosts, actions get a log of their own, and workflows are added.

- Hosts have an OS type instead of a kind. The prefix of their vault entries changes
  with them (the files themselves: ``secrets.move_old_vault``).
- A plugin claims hosts with one tag instead of several. Hosts that were the plugin's
  because of another tag get it ticked, so nothing changes for them.
- Entries about jobs and other actions move from the audit log to the activity log,
  and all entries get the names that new ones have.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

RENAMED = {
    "auth.login_failed": "auth.login",  # the outcome says that it failed
    "target.created": "host.add",
    "target.updated": "host.edit",
    "target.deleted": "host.delete",
    "host_key.trusted": "hostkey.trust",
    "host_key.imported": "hostkey.import",
    "host_key.deleted": "hostkey.delete",
    "dashboard.changed": "dashboard.edit",
    "user.created": "user.add",
    "user.updated": "user.edit",
    "user.deleted": "user.delete",
    "login_method.created": "provider.add",
    "login_method.updated": "provider.edit",
    "login_method.deleted": "provider.delete",
    "settings.changed": "settings.edit",
    "setup.completed": "setup.finish",
}
MOVED = {
    "job.submitted": "job.start",
    "job.finished": "job.finish",
    "inventory.refreshed": "inventory.refresh",
    "target.bootstrapped": "host.create_account",
    "panel.action": "",  # named after the plugin and the button
}

SETTINGS = sa.table("settings", sa.column("key", sa.String), sa.column("value", sa.JSON))
JOBS = sa.table(
    "jobs",
    sa.column("id", sa.String),
    sa.column("params", sa.JSON),
    sa.column("results", sa.JSON),
)
DASHBOARDS = sa.table("dashboards", sa.column("owner", sa.String), sa.column("panels", sa.JSON))
LOG_COLUMNS = ("at", "actor", "action", "subject", "client", "outcome")


def _hosts(table: str) -> sa.TableClause:
    return sa.table(
        table,
        sa.column("id", sa.String),
        sa.column("tags", sa.JSON),
        sa.column("plugins", sa.JSON),
        sa.column("secret_refs", sa.JSON),
    )


def _log(table: str, *extra: str) -> sa.TableClause:
    return sa.table(
        table,
        sa.column("id", sa.Integer),
        sa.column("at", sa.DateTime(timezone=True)),
        sa.column("detail", sa.JSON),
        *(sa.column(c, sa.String) for c in (*LOG_COLUMNS[1:], *extra)),
    )


AUDIT = _log("audit")
ACTIVITY = _log("activity", "host_id", "job_id")


def _setting(conn: sa.Connection, key: str) -> Any:
    return conn.execute(sa.select(SETTINGS.c.value).where(SETTINGS.c.key == key)).scalar()


def _rekey(data: dict[str, Any], old: str, new: str) -> dict[str, Any]:
    return {new if k == old else k: v for k, v in data.items()}


def _convert_jobs(conn: sa.Connection, old: str, new: str) -> None:
    """The word in the parameters, and the id in the results of applying updates."""
    for job in conn.execute(sa.select(JOBS)).all():
        params = _rekey(job.params, f"{old}s", f"{new}s")
        results = {
            k: {**r, "result": _rekey(r["result"], f"{old}_id", f"{new}_id")}
            if isinstance(r, dict) and isinstance(r.get("result"), dict)
            else r
            for k, r in job.results.items()
        }
        if (params, results) != (job.params, job.results):
            conn.execute(
                sa.update(JOBS).where(JOBS.c.id == job.id).values(params=params, results=results)
            )


def _convert_dashboards(conn: sa.Connection, old: str, new: str) -> None:
    for d in conn.execute(sa.select(DASHBOARDS)).all():
        panels = [{**p, "panel": new} if p.get("panel") == old else p for p in d.panels]
        if panels != d.panels:
            conn.execute(
                sa.update(DASHBOARDS).where(DASHBOARDS.c.owner == d.owner).values(panels=panels)
            )


def _convert_refs(conn: sa.Connection, table: str, old: str, new: str) -> None:
    hosts = _hosts(table)
    for h in conn.execute(sa.select(hosts)).all():
        # Others are the names of Docker secrets.
        refs = {
            f: f"{new}.{ref.removeprefix(f'{old}.')}" if ref.startswith(f"{old}.{h.id}.") else ref
            for f, ref in h.secret_refs.items()
        }
        if refs != h.secret_refs:
            conn.execute(sa.update(hosts).where(hosts.c.id == h.id).values(secret_refs=refs))


def _one_tag(conn: sa.Connection) -> None:
    """Keep the first tag of each plugin, and tick it on the hosts of the others."""
    saved: dict[str, list[str]] = _setting(conn, "plugin_tags") or {}
    hosts = _hosts("hosts")
    for plugin_id, tags in saved.items():
        others = {t.casefold() for t in tags[1:]} - {t.casefold() for t in tags[:1]}
        if not others:
            continue
        for h in conn.execute(sa.select(hosts)).all():
            if others & {t.casefold() for t in h.tags} and plugin_id not in h.plugins:
                plugins = sorted([*h.plugins, plugin_id])
                conn.execute(sa.update(hosts).where(hosts.c.id == h.id).values(plugins=plugins))
    if saved:
        value = {plugin_id: tags[0] if tags else "" for plugin_id, tags in saved.items()}
        conn.execute(sa.insert(SETTINGS).values(key="plugin_tag", value=value))
    conn.execute(sa.delete(SETTINGS).where(SETTINGS.c.key == "plugin_tags"))


def _moved(row: Any) -> dict[str, Any]:
    entry = {c: getattr(row, c) for c in LOG_COLUMNS}
    detail = _rekey(row.detail, "targets", "hosts")
    entry |= {"host_id": None, "job_id": detail.pop("job", None), "detail": detail}
    entry["action"] = MOVED[row.action]
    if row.action == "target.bootstrapped":
        entry["host_id"] = row.subject
    elif row.action == "panel.action":
        # The subject was <plugin>/<panel>/<button>.
        plugin, _, rest = (row.subject or "").partition("/")
        button = rest.rpartition("/")[2] or "press"
        core = plugin == "_core"
        entry["action"] = "inventory.refresh" if core else f"{plugin or 'panel'}.{button}"
        entry["subject"] = None
    return entry


def _split_logs(conn: sa.Connection) -> None:
    moved = AUDIT.c.action.in_(MOVED)
    rows = conn.execute(sa.select(AUDIT).where(moved).order_by(AUDIT.c.id)).all()
    if rows:
        conn.execute(sa.insert(ACTIVITY), [_moved(r) for r in rows])
        conn.execute(sa.delete(AUDIT).where(moved))
    for old, new in RENAMED.items():
        conn.execute(sa.update(AUDIT).where(AUDIT.c.action == old).values(action=new))
    # Entries that moved are kept as long as before.
    days = _setting(conn, "audit_retention_days")
    if days is not None:
        conn.execute(sa.insert(SETTINGS).values(key="activity_retention_days", value=days))


def upgrade() -> None:
    op.rename_table("targets", "hosts")
    with op.batch_alter_table("hosts") as batch:
        batch.alter_column(
            "kind", new_column_name="os_type", existing_type=sa.String(32), existing_nullable=False
        )
    op.create_table(
        "activity",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("action", sa.String(128), nullable=False),
        sa.Column("subject", sa.String(128)),
        sa.Column("host_id", sa.String(128)),
        sa.Column("job_id", sa.String(36)),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("client", sa.String(64)),
        sa.Column("outcome", sa.String(16), nullable=False, server_default="success"),
    )
    op.create_index("ix_activity_at", "activity", ["at"])
    op.create_index("ix_activity_host_id", "activity", ["host_id"])
    op.create_table(
        "workflows",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    conn = op.get_bind()
    _convert_refs(conn, "hosts", "target", "host")
    _convert_jobs(conn, "target", "host")
    _convert_dashboards(conn, "_core/targets", "_core/hosts")
    _one_tag(conn)
    _split_logs(conn)


def downgrade() -> None:
    """Keeps the hosts and the entries. Workflows are lost, and log names stay new."""
    conn = op.get_bind()
    for row in conn.execute(sa.select(ACTIVITY).order_by(ACTIVITY.c.id)).all():
        detail = {**row.detail, "job": row.job_id} if row.job_id else row.detail
        entry = {c: getattr(row, c) for c in LOG_COLUMNS}
        conn.execute(sa.insert(AUDIT).values(**entry, detail=detail))
    conn.execute(sa.delete(SETTINGS).where(SETTINGS.c.key == "activity_retention_days"))
    tags = _setting(conn, "plugin_tag")
    if tags:
        value = {plugin_id: [tag] if tag else [] for plugin_id, tag in tags.items()}
        conn.execute(sa.insert(SETTINGS).values(key="plugin_tags", value=value))
    conn.execute(sa.delete(SETTINGS).where(SETTINGS.c.key == "plugin_tag"))
    _convert_dashboards(conn, "_core/hosts", "_core/targets")
    _convert_jobs(conn, "host", "target")
    _convert_refs(conn, "hosts", "host", "target")
    op.drop_table("workflows")
    op.drop_table("activity")
    with op.batch_alter_table("hosts") as batch:
        batch.alter_column(
            "os_type", new_column_name="kind", existing_type=sa.String(32), existing_nullable=False
        )
    op.rename_table("hosts", "targets")
