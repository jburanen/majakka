"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence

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
    Stat,
    Stats,
    Table,
    Text,
)

from .state import Found, HostState, Package

ALL = ""  # the choice "All hosts"
PAGE = 50  # rows
KINDS = {
    "all": "All packages",
    "manual": "Installed on request",
    "auto": "Installed as a dependency",
    "unneeded": "No longer needed",
}
Known = Sequence[tuple[Host, HostState | None]]
WARNING = HealthStatus.WARNING


def no_hosts() -> PanelContent:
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


def _versions(versions: Iterable[str | None]) -> str:
    found = sorted({v for v in versions if v})
    return found[0] if len(found) == 1 else f"{len(found)} versions"


def _where(known: Known, chosen: str) -> str:
    return known[0][0].name if chosen else f"all hosts ({len(known)})"


def _unread(known: Known) -> list[Text]:
    names = [h.name for h, s in known if s is None]
    if not names:
        return []
    text = f"Not read yet: {_names(names)}. Check for updates to read them."
    return [Text(text=text, status=HealthStatus.UNKNOWN)]


# ------------------------------------------------------------------ pending
def pending(known: Known, working: list[Text]) -> PanelContent:
    read = [(h, s) for h, s in known if s]
    button = Button(action="check", label="Check for updates", params={"host": ALL})
    head: list[Block] = [*working, Buttons(items=[button]), *_unread(known)]
    if not read:
        return PanelContent(blocks=head)
    security = [len(s.security) for _, s in read]
    other = [len(s.updates) - len(s.security) for _, s in read]
    return PanelContent(
        blocks=[
            *head,
            Stats(
                items=[
                    Stat(label="Pending updates", value=sum(security) + sum(other)),
                    Stat(label="Security updates", value=sum(security)),
                    Stat(label="Hosts to restart", value=sum(s.reboot_required for _, s in read)),
                ]
            ),
            Chart(
                kind="bar",
                title="Pending updates by host",
                labels=[h.name for h, _ in read],
                series=[
                    Series(name="Security", values=security),
                    Series(name="Other", values=other),
                ],
                stacked=True,
            ),
            Table(
                columns=["Host", "Updates", "Security", "Packages", "Restart", "Checked"],
                rows=[
                    [
                        h.name,
                        len(s.updates),
                        len(s.security),
                        len(s.packages),
                        Cell(text="needed", status=WARNING) if s.reboot_required else "no",
                        s.checked_at,
                    ]
                    for h, s in read
                ],
            ),
        ]
    )


# ------------------------------------------------------------------ updates
def updates(hosts: list[Host], known: Known, chosen: str, working: list[Text]) -> PanelContent:
    read = [(h, s) for h, s in known if s]
    found: defaultdict[str, list[tuple[Host, PendingUpdate]]] = defaultdict(list)
    for h, s in read:
        for u in s.updates:
            found[u.package].append((h, u))
    security = {
        p
        for p, places in found.items()
        if any(u.severity is UpdateSeverity.SECURITY for _, u in places)
    }
    names = sorted(found, key=lambda p: (p not in security, p))
    where, here = _where(known, chosen), {"host": chosen}
    table = Table(
        columns=["Package", "Installed", "Available", "Type", "Hosts"],
        keys=names,
        rows=[
            [
                p,
                _versions(u.current_version for _, u in found[p]),
                _versions(u.available_version for _, u in found[p]),
                Cell(text="security", status=WARNING) if p in security else "other",
                _names([h.name for h, _ in found[p]]),
            ]
            for p in names
        ],
        empty="No pending updates." if read else "Nothing read yet.",
        search=True,
        page_size=PAGE,
        select=[
            Button(
                action="apply",
                label="Update selected",
                params={**here, "mode": "upgrade"},
                confirm=f"Update these packages on {where}?",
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
    buttons = [Button(action="check", label="Check for updates", params=here)]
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


# ------------------------------------------------------------------ installed
def installed(
    hosts: list[Host], known: Known, chosen: str, kind: str, working: list[Text]
) -> PanelContent:
    kind = kind if kind in KINDS else "all"
    read = [(h, s) for h, s in known if s]
    found: defaultdict[str, list[tuple[Host, Package]]] = defaultdict(list)
    for h, s in read:
        unneeded = set(s.unneeded)
        for p in s.packages:
            kinds = {"all", "auto" if p.auto else "manual"}
            if kind in kinds or (kind == "unneeded" and p.name in unneeded):
                found[p.name].append((h, p))
    names = sorted(found)
    shown = InputField(
        name="kind", label="Show", type=FieldType.SELECT, choices=KINDS, default=kind
    )
    again = Button(action="list", label="Read again", params={"host": chosen})
    head: list[Block] = [
        Filters(fields=[_host_field(hosts, chosen), shown]),
        *working,
        Buttons(items=[again]),
        *_unread(known),
    ]
    empty = "No such packages." if read else "Nothing read yet."
    if not chosen:
        table = Table(
            columns=["Package", "Version", "Hosts", "Description"],
            rows=[
                [
                    n,
                    _versions(p.version for _, p in found[n]),
                    _names([h.name for h, _ in found[n]]),
                    found[n][0][1].summary,
                ]
                for n in names
            ],
            empty=empty,
            search=True,
            page_size=PAGE,
        )
        return PanelContent(blocks=[*head, Text(text="Choose one host to remove packages."), table])
    packages = [found[n][0][1] for n in names]
    table = Table(
        columns=["Package", "Version", "Installed", "Size (MB)", "Description"],
        keys=names,
        rows=[
            [
                p.name,
                p.version,
                "as a dependency" if p.auto else "on request",
                round(p.size / 1024, 1),
                p.summary,
            ]
            for p in packages
        ],
        empty=empty,
        search=True,
        page_size=PAGE,
        select=_remove_buttons(known[0][0]),
    )
    read_at = [Table(columns=["Last read"], rows=[[s.read_at]]) for _, s in read]
    return PanelContent(blocks=[*head, table, *read_at])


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
        button=Button(action="search", label="Search"),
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
