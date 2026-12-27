"""What the panels of the Oxidized plugin show, from what was last read."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Buttons,
    Cell,
    Chart,
    Diff,
    Divider,
    FieldType,
    Filters,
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

from .api import Version
from .masking import mask
from .source import Column, Row, Source
from .state import Health, Node, State

HOME = "/plugins/oxidized"
_LOOK = {
    Health.OK: ("Backed up", "green", HealthStatus.OK),
    Health.LATE: ("Late", "orange", HealthStatus.WARNING),
    Health.FAILED: ("Failed", "red", HealthStatus.CRITICAL),
    Health.WAITING: ("Waiting", "grey", HealthStatus.UNKNOWN),
}


ADD = f"{HOME}/pages/add"


def node_href(full_name: str) -> str:
    return f"{HOME}/pages/node?{urlencode({'node': full_name})}"


NONE, PREVIOUS = "none", "previous"  # in place of a version to compare with
MAX_DIFF = 1_000_000  # characters, as a Diff can have


def version_href(full_name: str, version: str = "", compare: str = NONE) -> str:
    """Without a version, the newest."""
    query = {"node": full_name, "version": version, "compare": compare}
    return f"{HOME}/pages/version?{urlencode(query)}"


def _seconds(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f} s"


def _when(at: datetime | None, never: str) -> str:
    return utc_text(at) if at else never


def overview(state: State, error: str, read: Button) -> PanelContent:
    nodes = state.nodes
    health = Counter(state.health(n) for n in nodes)
    runs = sum(n.stats.runs for n in nodes if n.stats)
    failures = sum(n.stats.failures for n in nodes if n.stats)
    took = [n.seconds for n in nodes if n.seconds is not None and n.status == "success"]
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
    if error:
        blocks.append(Text(text=error, status=HealthStatus.CRITICAL))
    if state.note:
        blocks.append(Text(text=state.note, status=HealthStatus.WARNING))
    if state.source.problem:
        blocks.append(Text(text=state.source.problem, hint=True))
    if missing := state.not_loaded():
        more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
        blocks.append(
            Text(
                text=f"Oxidized did not load {', '.join(missing[:5])}{more}: check the model and "
                "the name, and its log.",
                status=HealthStatus.WARNING,
            )
        )
    return PanelContent(blocks=blocks)


def status_ring(state: State) -> PanelContent:
    health = Counter(state.health(n) for n in state.nodes)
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


def model_ring(state: State) -> PanelContent:
    models = Counter(n.model or "Unknown" for n in state.nodes).most_common()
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


def nodes(state: State, view: dict[str, str]) -> PanelContent:
    statuses = chosen_keys(view.get("status", ""), [h.value for h in Health])
    models = chosen_keys(view.get("model", ""), {n.model or "Unknown" for n in state.nodes})
    rows, keys = [], []
    for n in state.nodes:
        health = state.health(n)
        if statuses is not None and health.value not in statuses:
            continue
        if models is not None and (n.model or "Unknown") not in models:
            continue
        params = {"node": n.full_name}
        row: list[Any] = [
            Cell(text=state.says(n), status=_LOOK[health][2], icon=True),
            Cell(text=n.name, href=node_href(n.full_name)),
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
        row.append(Button(action="backup", label="Back up now", icon="run", params=params))
        rows.append(row)
        keys.append(n.full_name)
    tools = [
        Button(action="list", label="Read again", icon="refresh", last=state.read_at),
        Button(action="reload", label="Let Oxidized load its list of nodes again", icon="restart"),
    ]
    select = [Button(action="backup", label="Back up now", icon="run")]
    if state.source.editable:
        tools.append(Button(action="new", label="Add a node", icon="add"))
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
                columns=[*columns, ""],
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


def about(state: State, node: Node) -> PanelContent:
    health = state.health(node)
    s = node.stats
    last = Stat(
        label="Last backup", value=_when(node.last_success, "never"), status=_LOOK[health][2]
    )
    items = [
        last,
        Stat(label="First backup", value=_when(node.first, "not known")),
        Stat(
            label="Last change",
            value=_when(node.newest, "not known"),
            href=version_href(node.full_name, compare=PREVIOUS) if node.versions else None,
        ),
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
    params = {"node": node.full_name}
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


# ------------------------------------------------------------------ versions
def versions(node: Node, found: list[Version]) -> PanelContent:
    """``found``: newest first."""
    if not found:
        text = "Oxidized keeps no versions of this node: its output has none, or it was not "
        text += "backed up yet."
        last = Cell(text="Last configuration", href=version_href(node.full_name))
        return PanelContent(
            blocks=[Text(text=text), Table(columns=["Configuration"], rows=[[last]])]
        )
    rows: list[list[Any]] = []
    for i, v in enumerate(found):
        number = len(found) - i
        changes = version_href(node.full_name, v.oid, PREVIOUS)
        rows.append(
            [
                Cell(text=f"Version {number}", href=version_href(node.full_name, v.oid)),
                v.at or "-",
                Cell(text="Show changes", href=changes) if number > 1 else "First version",
                v.author,
                v.message,
            ]
        )
    return PanelContent(
        blocks=[
            Table(
                columns=["Version", "Saved", "Changes", "By", "Message"],
                hidden=["Message"],
                fixed=["Version", "Saved", "Changes"],
                rows=rows,
                search=True,
                page_size=25,
            )
        ]
    )


def pick(found: list[Version], version: str, compare: str) -> tuple[Version, Version | None]:
    """What the address asks for. It comes from the browser: only versions that are there."""
    by_id = {v.oid: v for v in found}
    chosen = by_id.get(version, found[0])
    if compare == PREVIOUS:
        after = found[found.index(chosen) + 1 :]
        return chosen, after[0] if after else None
    return chosen, by_id.get(compare)


def _choices(found: list[Version]) -> dict[str, str]:
    return {
        v.oid: f"Version {len(found) - i}" + (f", {utc_text(v.at)}" if v.at else "")
        for i, v in enumerate(found)
    }


_MASKED = "What looks like a secret is hidden. Majakka does not know the secrets of every device."


def configuration(
    found: list[Version], chosen: Version, other: Version | None, texts: list[str], whole: bool
) -> PanelContent:
    """``texts``: of the chosen version, and of the other one if there is one."""
    names = _choices(found)
    fields = [
        InputField(
            name="version",
            label="Version",
            type=FieldType.SELECT,
            choices=names,
            default=chosen.oid,
            narrow=True,
        ),
        InputField(
            name="compare",
            label="Compare with",
            type=FieldType.SELECT,
            choices={NONE: "Nothing"} | names,
            default=other.oid if other else NONE,
            narrow=True,
        ),
    ]
    if other:
        fields.append(
            InputField(name="whole", label="Whole file", type=FieldType.BOOL, default=whole)
        )
    blocks: list[Any] = [Filters(fields=fields)]
    if other is None:
        return PanelContent(blocks=[*blocks, *_text(texts[0])])
    # The older one is on the left, whichever was chosen first.
    pair = [(chosen, texts[0]), (other, texts[1])]
    pair.sort(key=lambda p: found.index(p[0]), reverse=True)
    (old, old_text), (new, new_text) = pair
    before, secrets = mask(old_text)
    after, _ = mask(new_text, secrets)
    if old_text == new_text:
        blocks.append(Text(text="The configuration is the same in both."))
    elif before == after:
        blocks.append(Text(text="Only the ends of lines differ."))
    elif max(len(before), len(after)) > MAX_DIFF:
        blocks.append(Text(text="The configuration is too long to compare here."))
    else:
        blocks.append(
            Diff(
                before=before,
                after=after,
                before_title=names[old.oid],
                after_title=names[new.oid],
                context=None if whole else 3,
            )
        )
        blocks.append(Text(text=_MASKED, hint=True))
    return PanelContent(blocks=blocks)


def last_configuration(text: str) -> PanelContent:
    """For an output without versions."""
    hint = Text(text="Oxidized keeps no versions of this node, only this one.", hint=True)
    return PanelContent(blocks=[hint, *_text(text)])


def _text(text: str) -> list[Any]:
    if not text.strip():
        return [Text(text="The configuration is empty.")]
    return [Text(text=mask(text)[0], code=True), Text(text=_MASKED, hint=True)]


# ------------------------------------------------------------------ forms
def field_name(column: Column) -> str:
    return f"c{column.index}"


def clear_name(column: Column) -> str:
    return f"x{column.index}"


def _field(column: Column, source: Source, state: State, row: Row | None) -> InputField:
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


def node_form(state: State, row: Row | None, full_name: str = "") -> PanelContent:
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
    blocks: list[Any] = []
    if row:
        params = {"node": full_name, "was": row.mark}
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
                        params={"node": full_name},
                        confirm=f"Remove {full_name} from the list of Oxidized? It stops backing "
                        "it up. It keeps the backups it has, unless its setting "
                        "clean_obsolete_nodes is on.",
                    )
                ]
            ),
        ]
    else:
        button = Button(action="add", label="Add node", primary=True)
        blocks.append(Form(fields=fields, button=button))
    return PanelContent(blocks=blocks, subtitle=f"{source.file} on {state.server}")
