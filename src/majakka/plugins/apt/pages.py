"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from urllib.parse import quote

from majakka.core.models import HealthStatus, Host, PendingUpdate, UpdateSeverity
from majakka.core.plugins import (
    Block,
    Button,
    Buttons,
    Cell,
    Chart,
    FieldType,
    Filters,
    Form,
    InputField,
    PanelContent,
    Series,
    Table,
    Text,
)

from .state import Found, HostState, size

ALL = ""  # the choice "All hosts"
ON = " on "  # between the package and the host, in what a user selects
PAGE = 50  # rows
KINDS = {
    "all": "All packages",
    "updates": "With an update",
    "manual": "Installed on request",
    "auto": "Installed as a dependency",
    "unneeded": "No longer needed",
}
TYPES = {"security": "Security", "other": "Not security"}
SIZES = {"major": "Major", "minor": "Minor", "patch": "Patch", "other": "Other"}
Known = Sequence[tuple[Host, HostState | None]]
WARNING = HealthStatus.WARNING


def no_hosts(tags: str = "") -> PanelContent:
    if tags:
        return PanelContent(blocks=[Text(text=f"No host with this plugin has a tag of: {tags}.")])
    text = "No hosts to show. Choose this plugin on a host, or give the host the plugin's tag."
    return PanelContent(blocks=[Text(text=text)])


def _host_field(hosts: Iterable[Host], chosen: str, *, everyone: bool = True) -> InputField:
    choices = {ALL: "All hosts"} if everyone else {}
    choices |= {h.id: h.name for h in hosts}
    default = chosen if chosen in choices else next(iter(choices))
    return InputField(
        name="host", label="Host", type=FieldType.SELECT, choices=choices, default=default
    )


def _names(names: list[str]) -> str:
    if len(names) <= 3:
        return ", ".join(names)
    return f"{', '.join(names[:2])} and {len(names) - 2} more"


def _where(known: Known, chosen: str) -> str:
    return known[0][0].name if chosen else f"all hosts ({len(known)})"


def _unread(known: Known) -> list[Text]:
    names = [h.name for h, s in known if s is None]
    if not names:
        return []
    text = f"Not read yet: {_names(names)}. Check for updates to read them."
    return [Text(text=text, status=HealthStatus.UNKNOWN)]


def labels(hosts: Iterable[Host]) -> dict[str, Host]:
    """The hosts by name, or by id if another one has the same name."""
    hosts = list(hosts)
    names = Counter(h.name for h in hosts)
    return {h.name if names[h.name] == 1 and h.name.isprintable() else h.id: h for h in hosts}


def _link(host: Host, more: str = "") -> Cell:
    """To the page about the host."""
    return Cell(text=host.name + more, href=f"/plugins/apt/hosts/{quote(host.id, safe='')}")


def _kind(update: PendingUpdate) -> Cell | str:
    security = update.severity is UpdateSeverity.SECURITY
    return Cell(text="security", status=WARNING) if security else "other"


# ------------------------------------------------------------------ overview
def _security(update: PendingUpdate) -> str:
    return "security" if update.severity is UpdateSeverity.SECURITY else "other"


def ring(known: Known, by: str) -> PanelContent:
    """All pending updates of all hosts, divided by "type" or "size"."""
    read = [s for _, s in known if s]
    if not read:
        return PanelContent(blocks=[*_unread(known)])
    names, kind_of = (TYPES, _security) if by == "type" else (SIZES, size)
    counts = Counter(kind_of(u) for s in read for u in s.updates)
    chart = Chart(
        kind="ring",
        title="",
        unit="updates",
        labels=list(names.values()),
        keys=list(names),
        filter=by,
        series=[Series(name="Updates", values=[counts[k] for k in names])],
    )
    return PanelContent(blocks=[chart, *_unread(known)])


def _dot(status: HealthStatus, text: str) -> Cell:
    return Cell(text=text, status=status, dot=True)


def _host_row(host: Host, s: HostState | None) -> list[Cell | Button | str | int | None]:
    check = Button(
        action="check",
        label=f"Check {host.name} for updates",
        icon="refresh",
        params={"host": host.id},
        last=s.checked_at if s else None,
    )
    if s is None:
        return [_link(host), _dot(HealthStatus.UNKNOWN, "Not read yet"), *[None] * 8, check]
    sizes = Counter(size(u) for u in s.updates)
    if s.security:
        state = _dot(HealthStatus.CRITICAL, "Security updates are pending")
    elif s.updates:
        state = _dot(WARNING, "Updates are pending")
    else:
        state = _dot(HealthStatus.OK, "Up to date")
    pro = {
        "on": _dot(HealthStatus.OK, "Ubuntu Pro is enabled"),
        "off": _dot(HealthStatus.CRITICAL, "Ubuntu Pro is not enabled"),
    }
    return [
        _link(host, f" ({len(s.updates)} to upgrade)"),
        state,
        len(s.security),
        *(sizes[k] for k in SIZES),
        _dot(WARNING, "A restart is needed")
        if s.reboot_required
        else _dot(HealthStatus.OK, "No restart is needed"),
        pro.get(s.pro, Cell(text="")),
        len(s.packages),
        check,
    ]


def overview(known: Known, view: dict[str, str], working: list[Text]) -> PanelContent:
    """Every host, or those with an update that fits what was chosen in the rings."""
    chosen = {
        name: view.get(name, "") if view.get(name) in names else ""
        for name, names in (("type", TYPES), ("size", SIZES))
    }

    def fits(s: HostState | None) -> bool:
        return s is not None and any(
            chosen["type"] in ("", _security(u)) and chosen["size"] in ("", size(u))
            for u in s.updates
        )

    table = Table(
        columns=[
            *("Host", "Status", "Security"),
            *SIZES.values(),
            *("Restart", "Ubuntu Pro", "Installed", ""),
        ],
        rows=[_host_row(h, s) for h, s in known if not any(chosen.values()) or fits(s)],
        empty="No host has such updates.",
        search=True,
        page_size=PAGE,
    )
    return PanelContent(blocks=[*working, *_unread(known), table])


# ------------------------------------------------------------------ updates
def updates(hosts: list[Host], known: Known, chosen: str, working: list[Text]) -> PanelContent:
    read = [(h, s) for h, s in known if s]
    found = [(u, h) for h, s in read for u in s.updates]
    security = {u.package for u, _ in found if u.severity is UpdateSeverity.SECURITY}
    found.sort(key=lambda f: (f[0].package not in security, f[0].package, f[1].name.lower()))
    label = {h.id: name for name, h in labels(hosts).items()}
    where, here = _where(known, chosen), {"host": chosen}
    table = Table(
        columns=["Package", "Installed", "Available", "Type", "Host"],
        keys=[f"{u.package}{ON}{label[h.id]}" for u, h in found],
        rows=[
            [u.package, u.current_version, u.available_version, _kind(u), _link(h)]
            for u, h in found
        ],
        empty="No pending updates." if read else "Nothing read yet.",
        search=True,
        page_size=PAGE,
        select=[
            Button(
                action="apply",
                label="Update selected",
                params={**here, "mode": "upgrade"},
                confirm="Install these updates?",
            ),
            Button(
                action="apply",
                label="Simulate",
                params={**here, "mode": "upgrade", "dry_run": "true"},
            ),
        ],
    )
    return PanelContent(
        blocks=[
            Filters(fields=[_host_field(hosts, chosen)]),
            *working,
            Buttons(items=_update_buttons(read, where, here, bool(security))),
            *_unread(known),
            table,
        ]
    )


def _update_buttons(
    read: list[tuple[Host, HostState]], where: str, here: dict[str, str], security: bool
) -> list[Button]:
    buttons = [Button(action="check", label="Check for updates", icon="refresh", params=here)]
    if security:
        buttons.append(
            Button(
                action="apply",
                label="Install security updates",
                params={**here, "mode": "security"},
                confirm=f"Install all security updates on {where}?",
            )
        )
    if any(s.updates for _, s in read):
        buttons += [
            Button(
                action="apply",
                label="Upgrade",
                params={**here, "mode": "upgrade"},
                confirm=f"Install all updates on {where}? Updates that need to remove a "
                "package are kept back.",
            ),
            Button(
                action="apply",
                label="Full upgrade",
                params={**here, "mode": "full"},
                confirm=f"Install all updates on {where}, also if that removes packages?",
                danger=True,
            ),
        ]
    if unneeded := sum(len(s.unneeded) for _, s in read):
        buttons.append(
            Button(
                action="autoremove",
                label=f"Remove unneeded packages ({unneeded})",
                params=here,
                confirm=f"Remove the packages that nothing needs any more from {where}?",
            )
        )
    return buttons


# ------------------------------------------------------------------ one host
def packages(host: Host, state: HostState | None, kind: str, working: list[Text]) -> PanelContent:
    """Every package on a host, those with updates first."""
    kind = kind if kind in KINDS else "all"
    check = Button(
        action="check",
        label="Check for updates",
        icon="refresh",
        params={"host": host.id},
        last=state.checked_at if state else None,
    )
    if state is None:
        return PanelContent(
            blocks=[*working, Buttons(items=[check]), *_unread([(host, state)])],
        )
    updates = {u.package: u for u in state.updates}
    security = {u.package for u in state.security}
    unneeded = set(state.unneeded)
    shown = [
        p
        for p in state.packages
        if kind in ("all", "auto" if p.auto else "manual")
        or (kind == "updates" and p.name in updates)
        or (kind == "unneeded" and p.name in unneeded)
    ]
    shown.sort(key=lambda p: (p.name not in security, p.name not in updates, p.name))
    rows: list[list[Cell | Button | str | float | None]] = []
    for p in shown:
        u = updates.get(p.name)
        rows.append(
            [
                p.name,
                p.version,
                u.available_version if u else Cell(text=""),
                _kind(u) if u else Cell(text=""),
                "as a dependency" if p.auto else "on request",
                round(p.size / 1024, 1),
                p.summary,
                _upgrade(host, u) if u else Cell(text=""),
            ]
        )
    table = Table(
        columns=[
            *("Package", "Installed", "Available", "Type"),
            *("Reason", "Size (MB)", "Description", ""),
        ],
        keys=[p.name for p in shown],
        rows=rows,
        empty="No such packages.",
        search=True,
        page_size=PAGE,
        select=_remove_buttons(host),
    )
    field = InputField(
        name="kind", label="Show", type=FieldType.SELECT, choices=KINDS, default=kind
    )
    read_at = Table(columns=["Last read"], rows=[[state.read_at]])
    return PanelContent(
        blocks=[Filters(fields=[field]), *working, Buttons(items=[check]), table, read_at]
    )


def _upgrade(host: Host, update: PendingUpdate) -> Button:
    to = f"{update.package} to {update.available_version}"
    return Button(
        action="apply",
        label=f"Upgrade {to}",
        icon="download",
        params={"host": host.id, "mode": "upgrade", "packages": update.package},
        confirm=f"Upgrade {to} on {host.name}?",
    )


def _remove_buttons(host: Host) -> list[Button]:
    here = {"host": host.id}
    safe = "If other packages need them, nothing is removed."
    return [
        Button(action="remove", label="Simulate removal", params={**here, "dry_run": "true"}),
        Button(
            action="remove",
            label="Remove",
            params=here,
            confirm=f"Remove these packages from {host.name}? {safe}",
            danger=True,
        ),
        Button(
            action="remove",
            label="Remove with settings",
            params={**here, "purge": "true"},
            confirm=f"Remove these packages and their configuration files from {host.name}? {safe}",
            danger=True,
        ),
        Button(
            action="remove",
            label="Remove with dependents",
            params={**here, "dependents": "true"},
            confirm=f"Remove these packages from {host.name}, AND every package that needs them? "
            "Simulate the removal first to see which.",
            danger=True,
        ),
    ]


# ------------------------------------------------------------------ find
def find(
    hosts: list[Host],
    chosen: Host | None,
    have: dict[str, str],
    query: str,
    results: list[Found] | None,
    limit: int,
    working: list[Text],
) -> PanelContent:
    """``have``: the installed versions on the chosen host."""
    at = chosen.id if chosen else ALL
    search = Form(
        fields=[
            _host_field(hosts, at, everyone=False),
            InputField(
                name="query",
                label="Search for",
                placeholder="web server",
                default=query or None,
                required=True,
                max_length=200,
                help="Finds names and descriptions with all of these words.",
            ),
        ],
        button=Button(action="search", label="Search", icon="search"),
    )
    blocks: list[Block] = [*working, search]
    if chosen and results is not None:
        if len(results) > limit:
            note = f"The best {limit} of {len(results)} results. Add a word to find fewer."
            blocks.append(Text(text=note))
        blocks.append(_results(chosen, have, results[:limit]))
    elif query:
        blocks.append(Text(text="These results are gone. Search again."))
    by_name = Form(
        fields=[
            _host_field(hosts, at or hosts[0].id),  # all hosts only if asked for
            InputField(name="packages", label="Packages", placeholder="htop, jq", required=True),
            InputField(name="dry_run", label="Only simulate", type=FieldType.BOOL, default=False),
        ],
        button=Button(action="install", label="Install", confirm="Install these packages?"),
    )
    note = "Also installs the packages that they need."
    return PanelContent(blocks=[*blocks, Text(heading="Install by name", text=note), by_name])


def _results(host: Host, have: dict[str, str], results: list[Found]) -> Table:
    here = {"host": host.id}
    return Table(
        columns=["Package", "Installed", "Available", "Description"],
        keys=[f.name for f in results],
        rows=[[f.name, have.get(f.name), f.candidate or None, f.summary] for f in results],
        empty=f"{host.name} knows no such packages. Its package lists may be out of date: "
        "check for updates.",
        search=True,
        page_size=20,
        select=[
            Button(
                action="install",
                label="Install selected",
                params=here,
                confirm=f"Install these packages on {host.name}, with the packages they need?",
            ),
            Button(action="install", label="Simulate", params={**here, "dry_run": "true"}),
        ],
    )
