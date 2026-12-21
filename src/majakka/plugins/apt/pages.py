"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

import re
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

from .install import Group, Installation
from .state import HostState, size

ALL = ""  # the choice "All hosts"
ON = " on "  # between the package and the host, in what a user selects
PAGE = 50  # rows
_RELEASE = re.compile(r"\d+(?:\.\d+)?")  # such as 8.2, from 8.2.4
KINDS = {
    "all": "All packages",
    "updates": "With an update",
    "manual": "Installed on request",
    "auto": "Installed as a dependency",
    "unneeded": "No longer needed",
}
TYPES = {"security": "Security", "other": "Not security"}
TOP = 5  # a ring shows this many, and one part for the rest
OTHERS = "*"  # the key of the part for the rest
SIZES = {"major": "Major", "minor": "Minor", "patch": "Patch", "other": "Other"}
Known = Sequence[tuple[Host, HostState | None]]
WARNING = HealthStatus.WARNING


def no_hosts(tags: str = "") -> PanelContent:
    if tags:
        return PanelContent(blocks=[Text(text=f"No host with this plugin has a tag of: {tags}.")])
    text = "No hosts to show. Choose this plugin on a host, or give the host the plugin's tag."
    return PanelContent(blocks=[Text(text=text)])


def _names(names: list[str]) -> str:
    if len(names) <= 3:
        return ", ".join(names)
    return f"{', '.join(names[:2])} and {len(names) - 2} more"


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


def _link(host: Host, note: str = "") -> Cell:
    """To the page about the host."""
    href = f"/plugins/apt/hosts/{quote(host.id, safe='')}"
    return Cell(text=host.name, note=note, href=href)


def _kind(update: PendingUpdate) -> Cell | str:
    security = update.severity is UpdateSeverity.SECURITY
    return Cell(text="security", status=WARNING) if security else "other"


# ------------------------------------------------------------------ overview
def _security(update: PendingUpdate) -> str:
    return "security" if update.severity is UpdateSeverity.SECURITY else "other"


def _system(host: Host, s: HostState) -> str:
    """Such as "Debian 12", with the version. Empty if Majakka has not read it yet."""
    pve = next((p for p in s.packages if p.name == "pve-manager"), None)
    if pve:  # it says that it is Debian
        release = _RELEASE.match(pve.version)
        return f"Proxmox VE {release[0]}" if release else "Proxmox VE"
    return str(host.facts.get("os", ""))


def _group(host: Host, s: HostState, by: str) -> str:
    return host.id if by == "on" else _system(host, s) or "unknown"


def _largest(known: Known, by: str) -> tuple[dict[str, str], Counter[str]]:
    """Names and numbers of updates by host ("on") or by "os", those with the most first:
    the top five, and the rest as one."""
    read = [(h, s) for h, s in known if s]
    counts: Counter[str] = Counter()
    for h, s in read:
        counts[_group(h, s, by)] += len(s.updates)
    if by == "on":
        names = {h.id: name for name, h in labels(h for h, _ in known).items()}
    else:
        names = {key: key for key in counts} | {"unknown": "Not known"}
    keys = sorted(counts, key=lambda k: (-counts[k], names[k].lower()))
    shown = {k: names[k] for k in keys[:TOP]}
    if rest := keys[len(shown) :]:
        shown[OTHERS] = f"{len(rest)} other{'s' if len(rest) > 1 else ''}"
        counts[OTHERS] = sum(counts[k] for k in rest)
    return shown, counts


def ring(known: Known, by: str) -> PanelContent:
    """All pending updates of all hosts, divided by "type", "size", host ("on") or "os"."""
    read = [s for _, s in known if s]
    if not read:
        return PanelContent(blocks=[Text(text="Nothing read yet.")])
    if by in ("on", "os"):
        names, counts = _largest(known, by)
    else:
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
    return PanelContent(blocks=[chart])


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
        _link(host, f"({len(s.updates)} to upgrade)"),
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


def _chosen(known: Known, view: dict[str, str]) -> list[tuple[Host, list[PendingUpdate]]] | None:
    """The updates that fit the parts chosen in all rings, for each host that has some.
    ``None`` if no part is chosen."""
    parts = {"type": TYPES, "size": SIZES} | {by: _largest(known, by)[0] for by in ("on", "os")}
    chosen = {by: view[by] for by, names in parts.items() if view.get(by) in names}
    if not chosen:
        return None

    def part(host: Host, s: HostState, update: PendingUpdate, by: str) -> str:
        if by in ("type", "size"):
            return _security(update) if by == "type" else size(update)
        group = _group(host, s, by)
        return group if group in parts[by] else OTHERS

    found = []
    for h, s in known:
        if s is None:
            continue
        fits = [u for u in s.updates if all(part(h, s, u, k) == v for k, v in chosen.items())]
        if fits:
            found.append((h, fits))
    return found


def overview(
    known: Known, view: dict[str, str], working: list[Text], names: dict[str, Host]
) -> PanelContent:
    """Every host, or those with an update that fits what was chosen in the rings.
    ``names``: the labels() of all hosts of the plugin."""
    chosen = _chosen(known, view)
    shown = None if chosen is None else {h.id for h, _ in chosen}
    label = {h.id: name for name, h in names.items()}
    rows = [(h, s) for h, s in known if shown is None or h.id in shown]
    table = Table(
        columns=[
            *("Host", "Status", "Security"),
            *SIZES.values(),
            *("Restart", "Ubuntu Pro", "Installed", ""),
        ],
        keys=[label[h.id] for h, _ in rows],
        rows=[_host_row(h, s) for h, s in rows],
        empty="No host has such updates.",
        search=True,
        page_size=PAGE,
        fields=[
            InputField(
                name="query",
                label="Install packages",
                placeholder="nginx, web server",
                required=True,
                max_length=200,
            )
        ],
        select=[Button(action="search", label="Find on selected hosts")],
    )
    return PanelContent(blocks=[*working, table])


# ------------------------------------------------------------------ updates
def updates(known: Known, view: dict[str, str], working: list[Text]) -> PanelContent:
    """A row for each update of each host, or those that fit what was chosen in the rings."""
    read = [(h, s) for h, s in known if s]
    security = {u.package for _, s in read for u in s.security}
    chosen = _chosen(known, view)
    fits = [(h, s.updates) for h, s in read] if chosen is None else chosen
    found = [(u, h) for h, some in fits for u in some]
    found.sort(key=lambda f: (f[0].package not in security, f[0].package, f[1].name.lower()))
    label = {h.id: name for name, h in labels(h for h, _ in known).items()}
    empty = "No pending updates." if chosen is None else "No such updates."
    selected = {"host": ALL, "mode": "upgrade"}  # the keys say which hosts
    table = Table(
        columns=["Package", "Installed", "Available", "Type", "Host", ""],
        keys=[f"{u.package}{ON}{label[h.id]}" for u, h in found],
        rows=[
            [
                u.package,
                u.current_version,
                u.available_version,
                _kind(u),
                _link(h),
                _upgrade(h, u),
            ]
            for u, h in found
        ],
        empty=empty if read else "Nothing read yet.",
        search=True,
        page_size=PAGE,
        select=[
            Button(
                action="apply",
                label="Upgrade selected",
                params=selected,
                confirm="Upgrade these packages?",
            ),
            Button(action="apply", label="Simulate", params={**selected, "dry_run": "true"}),
        ],
    )
    buttons = _all_hosts_buttons(read, bool(security))
    return PanelContent(
        blocks=[
            *working,
            *([Buttons(items=buttons)] if buttons else []),
            table,
        ]
    )


def _all_hosts_buttons(read: list[tuple[Host, HostState]], security: bool) -> list[Button]:
    buttons = []
    if security:
        buttons.append(
            Button(
                action="apply",
                label="Install security updates",
                params={"host": ALL, "mode": "security"},
                confirm="Install all security updates on all hosts?",
            )
        )
    if unneeded := sum(len(s.unneeded) for _, s in read):
        buttons.append(
            Button(
                action="autoremove",
                label=f"Remove unneeded packages ({unneeded})",
                params={"host": ALL},
                confirm="Remove the packages that nothing needs any more from all hosts?",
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
        icon="upgrade",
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


# ------------------------------------------------------------------ installing
def gone() -> PanelContent:
    text = "This installation is gone: it is too long ago, or Majakka has restarted. "
    return PanelContent(blocks=[Text(text=f"{text}Choose the hosts in By Host again.")])


def _same(values: dict[str, str]) -> str:
    """Values by host: the one that all have, or else which hosts have which."""
    by: dict[str, list[str]] = {}
    for name, value in values.items():
        by.setdefault(value, []).append(name)
    if len(by) == 1:
        return next(iter(by))
    return ", ".join(f"{value or 'none'} ({_names(names)})" for value, names in by.items())


def _count(number: int, what: str) -> str:
    return f"{number} {what}{'' if number == 1 else 's'}"


def installation(of: Installation) -> PanelContent:
    """Every group of hosts, and what can be done with it."""
    blocks = [b for g in of.groups for b in _group_blocks(of, g)]
    return PanelContent(blocks=blocks, reload_seconds=2 if of.working else None)


def _group_blocks(of: Installation, g: Group) -> list[Block]:
    names = {h.id: name for name, h in labels(g.hosts).items()}
    heading = ", ".join(names.values())
    here = {"id": of.id, "group": str(g.id)}
    hosts = _count(len(g.hosts), "host")
    if g.step == "started":
        job = Cell(text="Show the job", href=f"/jobs/{g.job}")
        started = Text(heading=heading, text="The installation has started.")
        return [started, Table(columns=["Job"], rows=[[job]])]
    cancel = Button(
        action="cancel",
        label="Cancel" if len(of.groups) == 1 else f"Cancel for {hosts}",
        params=here,
    )
    if g.step in ("searching", "planning"):
        search = g.step == "searching"
        doing = f"Searching for {g.query}..." if search else "Finding out what is needed..."
        return [Text(heading=heading, text=doing), Buttons(items=[cancel])]
    buttons = [cancel]
    blocks: list[Block]
    if g.step == "choose":
        blocks = _choose(g, heading, names, here)
    elif g.step == "ready":
        blocks = _outcome(g, heading, names)
        if g.plan.changes:
            buttons.insert(0, Button(action="install", label=f"Install on {hosts}", params=here))
    elif g.step == "nothing":
        text = f"Nothing found for {g.query}. Check for updates first if the lists may be old."
        blocks = [Text(heading=heading, text=text, status=WARNING)]
    else:
        blocks = [_problems(heading, {names[h.id]: g.problems[h.id] for h in g.hosts})]
    again = Form(
        fields=[
            InputField(
                name=f"query{g.id}",  # each group has its own
                label="Search again",
                default=g.query,
                required=True,
                max_length=200,
            )
        ],
        button=Button(action="search", label="Search", icon="search", params=here),
    )
    return [*blocks, Buttons(items=buttons), again]


def _problems(heading: str, problems: dict[str, str]) -> Text:
    different = len(set(problems.values())) > 1
    lines = [f"{name}: {p}" for name, p in problems.items()] if different else problems.values()
    text = "\n".join(dict.fromkeys(lines))
    return Text(heading=heading, text=text, status=HealthStatus.CRITICAL)


def _choose(g: Group, heading: str, names: dict[str, str], here: dict[str, str]) -> list[Block]:
    rows: list[list[str | None]] = []
    for f in g.results:
        offers = {names[h.id]: o for h in g.hosts if (o := g.offers[h.id].get(f.name))}
        have = {name: o.installed for name, o in offers.items()}
        everywhere = len(offers) == len(g.hosts)
        rows.append(
            [
                f.name,
                "All hosts" if everywhere and len(names) > 1 else _names(list(offers)),
                _same({name: o.candidate for name, o in offers.items()}),
                _same(have) or None,
                f.summary,
            ]
        )
    text = "Choose what to install. The next step shows what that means for each host."
    if g.total > len(g.results):
        text += f" These are the best {len(g.results)} of {g.total} results."
    table = Table(
        columns=["Package", "Found on", "Available", "Installed", "Description"],
        keys=[f.name for f in g.results],
        rows=rows,
        search=True,
        page_size=20,
        select=[Button(action="plan", label="Continue with selected", params=here)],
    )
    return [Text(heading=heading, text=text), table]


def _outcome(g: Group, heading: str, names: dict[str, str]) -> list[Block]:
    plan = g.plan
    blocks: list[Block] = []
    if plan.problem:
        blocks.append(_problems(heading, {names[h.id]: g.plans[h.id].problem for h in g.hosts}))
    elif plan.changes:
        wanted = [c.name for c in plan.changes if c.name in g.chosen]
        needed = len(plan.changes) - len(wanted)
        text = f"Installs {', '.join(wanted) or 'only what is needed'}"
        if needed:
            text += f", with {_count(needed, 'other package')} for its dependencies"
        blocks.append(Text(heading=heading, text=f"{text}."))
    else:
        blocks.append(Text(heading=heading, text="There is nothing to install.", status=WARNING))
    if plan.missing:
        text = f"Not available here: {', '.join(plan.missing)}."
        blocks.append(Text(text=text, status=WARNING))
    if plan.current:
        text = f"Already installed in the newest version: {', '.join(plan.current)}."
        blocks.append(Text(text=text, status=HealthStatus.OK))
    if plan.changes:
        # The versions that are there now can differ within a group.
        old = {names[h.id]: {c.name: c.old for c in g.plans[h.id].changes} for h in g.hosts}
        rows = [
            [
                c.name,
                _same({name: versions[c.name] for name, versions in old.items()}) or None,
                c.new,
                "chosen" if c.name in g.chosen else "dependency",
            ]
            for c in sorted(plan.changes, key=lambda c: (c.name not in g.chosen, c.name))
        ]
        columns = ["Package", "Installed now", "Will be installed", "Reason"]
        blocks.append(Table(columns=columns, rows=rows))
    return blocks
