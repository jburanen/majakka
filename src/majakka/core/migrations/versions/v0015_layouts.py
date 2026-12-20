"""One table for the panels on the dashboard and on the pages of plugins."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

DASHBOARD = "_dashboard"
# The order of the panels of the only bundled plugin with a page, for users who had chosen
# sizes but no order.
APT = ["apt/types", "apt/sizes", "apt/pending", "apt/updates", "apt/find"]

LAYOUTS = sa.table(
    "layouts",
    sa.column("owner", sa.String),
    sa.column("page", sa.String),
    sa.column("panels", sa.JSON),
    sa.column("removed", sa.JSON),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)
DASHBOARDS = sa.table(
    "dashboards",
    sa.column("owner", sa.String),
    sa.column("panels", sa.JSON),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)
ORDERS = sa.table(
    "panel_orders",
    sa.column("owner", sa.String),
    sa.column("page", sa.String),
    sa.column("panels", sa.JSON),
)
SIZES = sa.table(
    "panel_sizes",
    sa.column("owner", sa.String),
    sa.column("panel", sa.String),
    sa.column("width", sa.Integer),
    sa.column("height", sa.Integer),
)


def _page_of(panel: str) -> str:
    return "apt/hosts" if panel == "apt/host" else panel.split("/")[0]


def upgrade() -> None:
    op.create_table(
        "layouts",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("page", sa.String(140), primary_key=True),
        sa.Column("panels", sa.JSON(), nullable=False),
        sa.Column("removed", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    conn = op.get_bind()
    now = datetime.now(UTC)
    rows: list[dict[str, Any]] = [
        {"owner": r.owner, "page": DASHBOARD, "panels": r.panels, "updated_at": r.updated_at}
        for r in conn.execute(sa.select(DASHBOARDS)).all()
    ]
    sizes = {
        (r.owner, r.panel): {"width": r.width, "height": r.height}
        for r in conn.execute(sa.select(SIZES)).all()
    }
    pages = {(r.owner, r.page): list(r.panels) for r in conn.execute(sa.select(ORDERS)).all()}
    ordered = set(pages)
    for owner, panel in sorted(sizes, key=lambda k: APT.index(k[1]) if k[1] in APT else len(APT)):
        if (owner, _page_of(panel)) not in ordered:
            pages.setdefault((owner, _page_of(panel)), []).append(panel)
    for (owner, page), keys in pages.items():
        # Without a size, it has the usual one.
        panels = [{"panel": k} | sizes.get((owner, k), {}) for k in keys]
        rows.append({"owner": owner, "page": page, "panels": panels, "updated_at": now})
    if rows:
        conn.execute(sa.insert(LAYOUTS), [{**r, "removed": []} for r in rows])
    for table in ("dashboards", "panel_orders", "panel_sizes"):
        op.drop_table(table)


def downgrade() -> None:
    op.create_table(
        "dashboards",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("panels", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "panel_sizes",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("panel", sa.String(140), primary_key=True),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
    )
    op.create_table(
        "panel_orders",
        sa.Column("owner", sa.String(320), primary_key=True),
        sa.Column("page", sa.String(140), primary_key=True),
        sa.Column("panels", sa.JSON(), nullable=False),
    )
    conn = op.get_bind()
    for r in conn.execute(sa.select(LAYOUTS)).all():
        panels = []
        for p in r.panels:  # sizes were whole numbers
            whole = {k: max(1, int(p[k])) for k in ("width", "height") if k in p}
            panels.append({k: v for k, v in p.items() if k != "new_row"} | whole)
        if r.page == DASHBOARD:
            values = {"owner": r.owner, "panels": panels, "updated_at": r.updated_at}
            conn.execute(sa.insert(DASHBOARDS).values(**values))
            continue
        by_key = {p["panel"]: p for p in panels}  # each was there once
        conn.execute(sa.insert(ORDERS).values(owner=r.owner, page=r.page, panels=list(by_key)))
        for key, p in by_key.items():
            if "width" in p and "height" in p:
                size = {"width": p["width"], "height": p["height"]}
                conn.execute(sa.insert(SIZES).values(owner=r.owner, panel=key, **size))
    op.drop_table("layouts")
