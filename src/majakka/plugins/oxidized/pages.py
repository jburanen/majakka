"""What the panels of the Oxidized plugin show, from what was last read."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Button,
    Buttons,
    Cell,
    Chart,
    Divider,
    FieldType,
    Form,
    InputField,
    PanelContent,
    Series,
    Stat,
    Stats,
    Table,
    Text,
    chosen_keys,
    utc_text,
)

from .source import Column, Row, Source
from .state import Health, HostState, Node

HOME = "/plugins/oxidized"
Known = list[tuple[Host, HostState]]
_LOOK = {
    Health.OK: ("Backed up", "green", HealthStatus.OK),
    Health.LATE: ("Late", "orange", HealthStatus.WARNING),
    Health.FAILED: ("Failed", "red", HealthStatus.CRITICAL),
    Health.WAITING: ("Waiting", "grey", HealthStatus.UNKNOWN),
}


def node_href(host: Host, full_name: str) -> str:
    return f"{HOME}/pages/node?{urlencode({'node': full_name, 'host': host.id})}"


def add_href(host: Host) -> str:
    return f"{HOME}/pages/add?{urlencode({'host': host.id})}"


def _seconds(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f} s"


def _when(at: datetime | None, never: str) -> str:
    return utc_text(at) if at else never


def overview(known: Known, errors: list[str], read: Button) -> PanelContent:
    nodes = [(s, n) for _, s in known for n in s.nodes]
    health = Counter(s.health(n) for s, n in nodes)
    runs = sum(n.stats.runs for _, n in nodes if n.stats)
    failures = sum(n.stats.failures for _, n in nodes if n.stats)
    took = [n.seconds for _, n in nodes if n.seconds is not None and n.status == "success"]
    items = [
        Stat(label="Nodes", value=len(nodes)),
        Stat(
            label="Backed up",
            value=health[Health.OK],
            status=HealthStatus.OK if health[Health.OK] else None,
        ),
        Stat(
            label="Failed",
            value=health[Health.FAILED],
            status=HealthStatus.CRITICAL if health[Health.FAILED] else None,
        ),
    ]
    if late := health[Health.LATE]:
        items.append(Stat(label="Late", value=late, status=HealthStatus.WARNING))
    if waiting := health[Health.WAITING]:
        items.append(Stat(label="Waiting", value=waiting))
    if runs:
        rate = f"{100 * (runs - failures) / runs:.1f}%"
        items.append(Stat(label="Runs that worked", value=rate, note=f"of {runs}"))
    if took:
        items.append(Stat(label="Average time", value=_seconds(sum(took) / len(took))))
    blocks: list[Any] = [Stats(items=items, buttons=[read])]
    blocks += [Text(text=e, status=HealthStatus.CRITICAL) for e in errors]
    for host, state in known:
        name = f"{host.name}: " if len(known) > 1 else ""
        if state.note:
            blocks.append(Text(text=f"{name}{state.note}", status=HealthStatus.WARNING))
        if state.source.problem:
            blocks.append(Text(text=f"{name}{state.source.problem}", hint=True))
        if missing := state.not_loaded():
            more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
            blocks.append(
                Text(
                    text=f"{name}Oxidized did not load {', '.join(missing[:5])}{more}: check the "
                    "model and the name, and its log.",
                    status=HealthStatus.WARNING,
                )
            )
    return PanelContent(blocks=blocks)


def status_ring(known: Known) -> PanelContent:
    health = Counter(s.health(n) for _, s in known for n in s.nodes)
    there = [h for h in _LOOK if health[h]]
    if not there:
        return PanelContent(blocks=[Text(text="No nodes yet.")])
    return PanelContent(
        blocks=[
            Chart(
                kind="ring",
                title="",
                labels=[_LOOK[h][0] for h in there],
                series=[Series(name="Nodes", values=[health[h] for h in there])],
                colors=[_LOOK[h][1] for h in there],  # type: ignore[misc]
                filter="status",
                keys=[h.value for h in there],
            )
        ]
    )


def model_ring(known: Known) -> PanelContent:
    models = Counter(n.model or "Unknown" for _, s in known for n in s.nodes).most_common()
    if not models:
        return PanelContent(blocks=[Text(text="No nodes yet.")])
    return PanelContent(
        blocks=[
            Chart(
                kind="ring",
                title="",
                labels=[m for m, _ in models],
                series=[Series(name="Nodes", values=[n for _, n in models])],
                filter="model",
                keys=[m for m, _ in models],
            )
        ]
    )


def nodes(known: Known, view: dict[str, str], servers: bool) -> PanelContent:
    statuses = chosen_keys(view.get("status", ""), [h.value for h in Health])
    models = chosen_keys(
        view.get("model", ""), {n.model or "Unknown" for _, s in known for n in s.nodes}
    )
    rows, keys = [], []
    for host, state in known:
        for n in state.nodes:
            health = state.health(n)
            if statuses is not None and health.value not in statuses:
                continue
            if models is not None and (n.model or "Unknown") not in models:
                continue
            params = {"host": host.id, "node": n.full_name}
            row: list[Any] = [
                Cell(text=state.says(n), status=_LOOK[health][2], icon=True),
                Cell(text=n.name, href=node_href(host, n.full_name)),
                n.address,
                n.group,
                n.model,
                Cell(text=n.host, href=f"/hosts/named/{quote(n.host, safe='')}") if n.host else "",
                n.last_success or "never",
                n.first or "-",
                n.newest or "-",
                "-" if n.versions is None else n.versions,
                n.stats.runs if n.stats else "-",
                n.stats.failures if n.stats else "-",
                _seconds(n.stats.average if n.stats else n.seconds),
            ]
            if servers:
                row.append(host.name)
            row.append(Button(action="backup", label="Back up now", icon="run", params=params))
            rows.append(row)
            keys.append(f"{host.id} {n.full_name}")
    tools = [
        Button(
            action="list",
            label="Read again",
            icon="refresh",
            last=min((s.read_at for _, s in known), default=None),
        ),
        Button(action="reload", label="Let Oxidized load its list of nodes again", icon="restart"),
    ]
    select = [Button(action="backup", label="Back up now", icon="run")]
    if editable := [(h, s) for h, s in known if s.source.editable]:
        for host, _ in editable:
            on = f" on {host.name}" if len(editable) > 1 else ""
            tools.append(
                Button(action="new", label=f"Add a node{on}", icon="add", params={"host": host.id})
            )
        select.append(
            Button(
                action="remove",
                label="Remove from the list",
                icon="delete",
                danger=True,
                confirm="Remove these nodes from the list of Oxidized? It stops backing them up. "
                "It keeps the backups it has, unless its setting clean_obsolete_nodes is on.",
            )
        )
    columns = ["Status", "Node", "Address", "Group", "Model", "Host", "Last backup"]
    columns += ["First backup", "Last change", "Versions", "Runs", "Failed", "Average time"]
    fixed = ["Status", "Last backup", "First backup", "Last change", "Versions", "Runs", "Failed"]
    return PanelContent(
        blocks=[
            Table(
                columns=[*columns, *(["Server"] if servers else []), ""],
                hidden=["Address"],
                fixed=[*fixed, "Average time"],
                rows=rows,
                keys=keys,
                search=True,
                page_size=50,
                tools=tools,
                select=select,
                favorites=True,
                empty="No nodes to show.",
            )
        ]
    )


def about(host: Host, state: HostState, node: Node) -> PanelContent:
    health = state.health(node)
    s = node.stats
    last = Stat(
        label="Last backup", value=_when(node.last_success, "never"), status=_LOOK[health][2]
    )
    items = [
        last,
        Stat(label="First backup", value=_when(node.first, "not known")),
        Stat(label="Last change", value=_when(node.newest, "not known")),
        Stat(label="Versions", value="-" if node.versions is None else node.versions),
    ]
    more = [
        Stat(label="Runs", value=s.runs if s else "-", note="since Oxidized started"),
        Stat(label="Failed", value=s.failures if s else "-"),
        Stat(label="Average time", value=_seconds(s.average if s else node.seconds)),
        Stat(label="Last failure", value=_when(s.last_failure if s else None, "none known")),
    ]
    lines = [f"{state.says(node)}."]
    if node.last_run and node.status != "success":
        lines.append(f"It last tried at {utc_text(node.last_run)}.")
    if not node.versions:
        lines.append("Oxidized has no versions of it, so the first backup is not known.")
    if node.host:
        lines.append(f"It is the host {node.host} in Majakka.")
    params = {"host": host.id, "node": node.full_name}
    return PanelContent(
        blocks=[
            Stats(items=items),
            Divider(),
            Stats(items=more),
            Text(text=" ".join(lines)),
            Buttons(
                items=[
                    Button(
                        action="backup",
                        label="Back up now",
                        icon="run",
                        with_label=True,
                        params=params,
                    )
                ]
            ),
        ]
    )


# ------------------------------------------------------------------ forms
def field_name(column: Column) -> str:
    return f"c{column.index}"


def clear_name(column: Column) -> str:
    return f"x{column.index}"


def _field(column: Column, source: Source, state: HostState, row: Row | None) -> InputField:
    now = row.get(column) if row else ""
    text = {
        "name": "Oxidized keeps the backups under this name"
        + (": with another one, or another group, it starts anew." if row else "."),
        "ip": "Leave it empty if the name is in DNS.",
        "group": "Optional. It can have a login of its own in the configuration of Oxidized.",
    }.get(column.key, "")
    if column.key == "model":
        index = source.column("model")
        used = sorted({r.get(index) for r in state.rows} - {""})[:8]
        text = "As Oxidized calls it" + (f". In use: {', '.join(used)}." if used else ", as ios.")
    if column.secret:
        text = "It is set. Leave this empty to keep it." if now else "Optional."
    return InputField(
        name=field_name(column),
        label=column.label,
        type=FieldType.SECRET if column.secret else FieldType.TEXT,
        required=not column.variable and column.key in ("name", "model"),
        default=None if column.secret else now or None,
        max_length=255,
        help=text,
    )


def node_form(host: Host, state: HostState, row: Row | None, full_name: str = "") -> PanelContent:
    """To change a node, or to add one without ``row``."""
    source = state.source
    if not source.editable:
        return PanelContent(blocks=[Text(text=source.problem or "The list was not read yet.")])
    if full_name and row is None:
        text = "This node is not in the file that Majakka found. Read the nodes again."
        return PanelContent(blocks=[Text(text=text)])
    fields = [_field(c, source, state, row) for c in source.columns]
    fields += [
        InputField(name=clear_name(c), label=f"Clear: {c.label}", type=FieldType.BOOL)
        for c in source.columns
        if c.secret and row and row.get(c)
    ]
    params = {"host": host.id}
    blocks: list[Any] = []
    if row:
        params |= {"node": full_name, "was": row.mark}
        blocks.append(
            Form(
                fields=fields,
                button=Button(action="change", label="Save", primary=True, params=params),
            )
        )
        blocks += [
            Divider(),
            Buttons(
                items=[
                    Button(
                        action="remove",
                        label="Remove from the list",
                        icon="delete",
                        with_label=True,
                        danger=True,
                        params={"host": host.id, "node": full_name},
                        confirm=f"Remove {full_name} from the list of Oxidized? It stops backing "
                        "it up. It keeps the backups it has, unless its setting "
                        "clean_obsolete_nodes is on.",
                    )
                ]
            ),
        ]
    else:
        button = Button(action="add", label="Add node", primary=True, params=params)
        blocks.append(Form(fields=fields, button=button))
    return PanelContent(blocks=blocks, subtitle=f"{source.file} on {host.name}")
