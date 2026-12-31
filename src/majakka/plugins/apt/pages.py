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
    ChartColor,
    DataPoint,
    FieldType,
    Form,
    InputField,
    Link,
    Links,
    PanelContent,
    Pick,
    Question,
    Series,
    Table,
    Text,
    chosen_keys,
    utc_text,
)
from majakka.core.plugins import Change as Changed

from .cves import Cves
from .install import Change, Group, Installation
from .state import HostState, size
from .upgrade import MODES, Preview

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
# How severe the worst CVE is that an update resolves, by its CVSS score.
SEVERITIES = {
    "critical": "Critical",
    "high": "High",
    "medium": "Medium",
    "low": "Low",
    "unknown": "Unknown",
}
# Their colours in the Security ring: the more severe, the warmer.
SEVERITY_COLORS: dict[str, ChartColor] = {
    "critical": "red",
    "high": "orange",
    "medium": "yellow",
    "low": "green",
    "unknown": "grey",
}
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


def _link(host: Host, logo: bool = False) -> Cell:
    """To the page about the host."""
    href = f"/plugins/apt/hosts/{quote(host.id, safe='')}"
    return Cell(text=host.name, href=href, os_logo=host.id if logo else "")


def is_proxmox(host: Host) -> bool:
    """Proxmox VE must always be upgraded with full-upgrade."""
    family = str(host.facts.get("os_family", "")).lower()
    return family == "proxmox" or _system(host).startswith("Proxmox")


def _megabytes(kib: int) -> str | None:
    """dpkg's Installed-Size, in KiB, such as "22 MB": whole MB, but never 0 MB for a package
    with a size."""
    return f"{max(1, int(kib / 1024 + 0.5))} MB" if kib else None


def _version(installed: str | None, update: PendingUpdate | None) -> Cell | str:
    """The installed version, and below it the new one, linked to its changelog if apt knows where
    that is."""
    new = update.available_version if update else ""
    if not new:
        return installed or ""
    href = str(update.metadata.get("changelog", "")) if update else ""
    return Cell(text=installed or "-", to=new, to_href=href or None)


def _kind(update: PendingUpdate) -> Cell | str:
    security = update.severity is UpdateSeverity.SECURITY
    return Cell(text="security", status=WARNING) if security else "other"


# ------------------------------------------------------------------ overview
def _word(score: float) -> str:
    """One of SEVERITIES."""
    limits = {"critical": 9, "high": 7, "medium": 4}
    return next((word for word, least in limits.items() if score >= least), "low")


def _severity(u: PendingUpdate, cves: Cves | None) -> str:
    """One of SEVERITIES, or empty for an update that is not about security: it has no such label,
    and resolves no CVE that is known."""
    found = (cves.of(u) if cves else None) or []
    if not found and u.severity is not UpdateSeverity.SECURITY:
        return ""
    known = [cves.score(cve) for cve in found] if cves else []
    scores = [s.score for s in known if s and s.score is not None]
    return _word(max(scores)) if scores else "unknown"


def data_points(state: HostState, cves: Cves | None) -> dict[DataPoint, int]:
    """What the plugin reports about a host, see DataPoint."""
    found = Counter(_severity(u, cves) for u in state.updates)
    found_too = {
        DataPoint.UPDATES: len(state.updates),
        DataPoint.REBOOT: int(state.reboot_required),
    }
    return found_too | {DataPoint(f"security.{word}"): found[word] for word in SEVERITIES}


def _system(host: Host) -> str:
    """Such as "Debian 12", with the version. Empty if Majakka has not read it yet."""
    return str(host.facts.get("os", ""))


def _group(host: Host, by: str) -> str:
    return host.id if by == "on" else _system(host) or "unknown"


def _largest(known: Known, by: str) -> tuple[dict[str, str], Counter[str]]:
    """Names and numbers of updates by host ("on") or by "os", those with the most first."""
    read = [(h, s) for h, s in known if s]
    counts: Counter[str] = Counter()
    for h, s in read:
        counts[_group(h, by)] += len(s.updates)
    if by == "on":
        names = {h.id: name for name, h in labels(h for h, _ in known).items()}
    else:
        names = {key: key for key in counts} | {"unknown": "Not known"}
    keys = sorted(counts, key=lambda k: (-counts[k], names[k].lower()))
    return {k: names[k] for k in keys}, counts


def ring(known: Known, by: str, cves: Cves | None) -> PanelContent:
    """All pending updates of all hosts, divided by "size", host ("on") or "os". Or those that are
    about security, by "severity"."""
    read = [s for _, s in known if s]
    if not read:
        return PanelContent(blocks=[Text(text="Nothing read yet.")])
    if by in ("on", "os"):
        names, counts = _largest(known, by)
    else:
        names = SEVERITIES if by == "severity" else SIZES
        counts = Counter(
            _severity(u, cves) if by == "severity" else size(u) for s in read for u in s.updates
        )
    chart = Chart(
        kind="ring",
        title="",
        unit="updates",
        labels=list(names.values()),
        keys=list(names),
        filter=by,
        series=[Series(name="Updates", values=[counts[k] for k in names])],
        colors=list(SEVERITY_COLORS.values()) if by == "severity" else [],
    )
    return PanelContent(blocks=[chart])


def _fixed(u: PendingUpdate, cves: Cves) -> dict[str, str]:
    """The CVEs that an update resolves, each with its own one of SEVERITIES."""
    found = {}
    for cve in cves.of(u) or []:
        known = cves.score(cve)
        score = known.score if known else None
        found[cve] = "unknown" if score is None else _word(score)
    return found


def fixable(state: HostState | None, cves: Cves | None) -> PanelContent:
    """The CVEs that the pending updates of one host resolve, each once, by severity."""
    if cves is None:
        return PanelContent(blocks=[Text(text="Looking up CVEs is off in the plugin settings.")])
    if state is None:
        return PanelContent(blocks=[Text(text="Nothing read yet.")])
    found: dict[str, str] = {}
    for u in state.updates:
        found |= _fixed(u, cves)
    if not found:
        return PanelContent(blocks=[Text(text="No known CVEs that an update fixes.")])
    counts = Counter(found.values())
    chart = Chart(
        kind="ring",
        title="",
        unit="CVEs",
        labels=list(SEVERITIES.values()),
        keys=list(SEVERITIES),
        filter=FIXES,
        series=[Series(name="CVEs", values=[counts[k] for k in SEVERITIES])],
        colors=list(SEVERITY_COLORS.values()),
    )
    return PanelContent(blocks=[chart])


def _ring_choice(state: HostState, view: dict[str, str], cves: Cves | None) -> set[str] | None:
    """The packages with an update that fits what is chosen in the rings of a host, or None if
    nothing is."""
    sizes = chosen_keys(view.get("size", ""), SIZES)
    fixes = chosen_keys(view.get(FIXES, ""), SEVERITIES) if cves else None
    if sizes is None and fixes is None:
        return None
    return {
        u.package
        for u in state.updates
        if (sizes is None or size(u) in sizes)
        and (fixes is None or (cves and fixes & set(_fixed(u, cves).values())))
    }


# The CVE columns of the hosts: a severity each. A click puts "<severity> <host id>" in view[CVES],
# and filters the updates by it.
CVES = "cves"
CVE_LEVELS = {"critical": "Crit", "high": "High", "lower": "≤ Med"}
# The severities that each column counts: "lower", those below High, without a CVSS score too.
LEVEL_SEVERITIES = {
    "critical": {"critical"},
    "high": {"high"},
    "lower": {"medium", "low", "unknown"},
}
NOT_CHOSEN = "none"
FIXES = "fixes"  # what the ring of fixable CVEs of one host puts in the view


def _cve_choice(view: dict[str, str]) -> tuple[str, str] | None:
    """The severity and the host id that a user chose in a CVE column."""
    word, _, host_id = view.get(CVES, "").partition(" ")
    return (word, host_id) if word in CVE_LEVELS and host_id else None


def _cve_cell(host: Host, s: HostState, word: str, cves: Cves, now: tuple[str, str] | None) -> Cell:
    n = sum(_severity(u, cves) in LEVEL_SEVERITIES[word] for u in s.updates)
    if not n:
        return Cell(text="0")
    chosen = now == (word, host.id)
    return Cell(
        text=str(n),
        status=WARNING,
        filter=CVES,
        value=NOT_CHOSEN if chosen else f"{word} {host.id}",
        chosen=chosen,
    )


def _dot(status: HealthStatus, text: str) -> Cell:
    return Cell(text=text, status=status, dot=True)


def _state(s: HostState, cves: Cves | None) -> Cell:
    """A dot in the colour of the most severe pending update, as in the Security ring."""
    found = {_severity(u, cves) for u in s.updates} - {""}
    worst = next((word for word in SEVERITIES if word in found), None)
    if worst:
        status = HealthStatus.CRITICAL if worst in ("critical", "high") else WARNING
        text = "Security updates are pending: " + (
            "of unknown severity"
            if worst == "unknown"
            else f"the most severe is {SEVERITIES[worst]}"
        )
        return Cell(text=text, status=status, dot=True, color=SEVERITY_COLORS[worst])
    if s.updates:
        return Cell(text="Updates are pending", status=WARNING, dot=True, color="blue")
    return _dot(HealthStatus.OK, "Up to date")


def _restart(host: Host, s: HostState, stops: str) -> Cell | Button:
    """If one is needed, a button for Majakka's own drawer, which shows what else that stops."""
    if not s.reboot_required:
        return _dot(HealthStatus.OK, "No restart is needed")
    note = "A restart is needed" + (f". It also stops {stops}" if stops else "")
    return Button(
        reboot=host.id, label=f"Reboot {host.name}", icon="restart", note=note, primary=True
    )


def _host_row(
    host: Host,
    s: HostState | None,
    cves: Cves | None,
    now: tuple[str, str] | None,
    stops: str,
) -> list[Cell | Button | str | int | None]:
    check = Button(
        action="check",
        label=f"Check {host.name} for updates",
        icon="refresh",
        params={"host": host.id},
        last=s.checked_at if s else None,
    )
    if s is None:
        return [
            _link(host, logo=True),
            _dot(HealthStatus.UNKNOWN, "Not read yet"),
            *[None] * (12 if cves else 10),  # three CVE columns, or Security
            check,
        ]
    sizes = Counter(size(u) for u in s.updates)
    state = _state(s, cves)
    pro = {
        "on": _dot(HealthStatus.OK, "Ubuntu Pro is enabled"),
        "off": _dot(HealthStatus.CRITICAL, "Ubuntu Pro is not enabled"),
    }
    return [
        _link(host, logo=True),
        state,
        # By CVSS score, the worst CVE that each resolves. Without CVEs: those labeled as security.
        *(
            [_cve_cell(host, s, word, cves, now) for word in CVE_LEVELS]
            if cves
            else [sum(bool(_severity(u, cves)) for u in s.updates)]
        ),
        *(sizes[k] for k in SIZES),
        _restart(host, s, stops),
        pro.get(s.pro if _system(host).startswith("Ubuntu ") else "", Cell(text="")),
        len(s.packages),
        *_upgrade_buttons(host, s),
        check,
    ]


def _upgrade_buttons(host: Host, s: HostState) -> list[Button]:
    """To see what apt upgrade or full-upgrade would do, and then to do it."""
    found = []
    for mode, name in MODES.items():
        label = f"{name} on {host.name}: see what it would do first"
        note = ""
        if not s.updates:
            note = "There are no updates"
        elif mode == "upgrade" and is_proxmox(host):
            note = "Proxmox VE hosts always use full-upgrade"
        found.append(
            Button(
                action="preview",
                label=label,
                icon="upgrade" if mode == "upgrade" else "upgrade_full",
                params={"host": host.id, "mode": mode},
                disabled=bool(note),
                note=note,
            )
        )
    return found


def _chosen(
    known: Known, view: dict[str, str], cves: Cves | None, columns: bool = True
) -> list[tuple[Host, list[PendingUpdate]]] | None:
    """The updates that fit the parts chosen in all rings, and with ``columns`` in a CVE column
    of the hosts, for each host that has some. ``None`` if nothing is chosen."""
    parts = {"severity": SEVERITIES, "size": SIZES}
    parts |= {by: _largest(known, by)[0] for by in ("on", "os")}
    found_in = {by: chosen_keys(view.get(by, ""), names) for by, names in parts.items()}
    chosen = {by: keys for by, keys in found_in.items() if keys is not None}
    if columns and cves and (column := _cve_choice(view)):
        chosen["on"] = chosen.get("on", {column[1]}) & {column[1]}
        levels = LEVEL_SEVERITIES[column[0]]
        chosen["severity"] = chosen.get("severity", levels) & levels
    if not chosen:
        return None

    def part(host: Host, update: PendingUpdate, by: str) -> str:
        if by == "severity":
            return _severity(update, cves)
        if by == "size":
            return size(update)
        return _group(host, by)

    found = []
    for h, s in known:
        if s is None:
            continue
        fits = [u for u in s.updates if all(part(h, u, k) in v for k, v in chosen.items())]
        if fits:
            found.append((h, fits))
    return found


def busy_cell(what: str) -> Cell:
    """In the Status column of a host that something runs on: a spinner, and what as its tooltip."""
    return Cell(text=what[:1].upper() + what[1:], symbol="spinner")


def overview(
    known: Known,
    view: dict[str, str],
    busy: dict[str, str],
    names: dict[str, Host],
    cves: Cves | None,
    stops: dict[str, str],
) -> PanelContent:
    """Every host, or those with an update that fits what was chosen in the rings.
    ``busy``: what runs on hosts now, by id, a spinner in their Status.
    ``stops``: what else a restart stops, by the id of the host, for those that need one.
    ``names``: the labels() of all hosts of the plugin."""
    chosen = _chosen(known, view, cves, columns=False)  # all of them stay, to choose another
    shown = None if chosen is None else {h.id for h, _ in chosen}
    label = {h.id: name for name, h in names.items()}
    rows = [(h, s) for h, s in known if shown is None or h.id in shown]
    now = _cve_choice(view)
    table = Table(
        columns=[
            *("Host", "Status"),
            *(CVE_LEVELS.values() if cves else ["Security"]),
            *SIZES.values(),
            *("Restart", "Ubuntu Pro", "Installed", "", "", ""),
        ],
        # What is about security, apart from how far the versions go.
        groups={
            "Security updates": list(CVE_LEVELS.values()) if cves else ["Security"],
            "Version change": list(SIZES.values()),
        },
        keys=[label[h.id] for h, _ in rows],
        rows=[
            _busy(_host_row(h, s, cves, now, stops.get(h.id, "")), busy.get(h.id)) for h, s in rows
        ],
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
    return PanelContent(blocks=[table])


def _busy(
    row: list[Cell | Button | str | int | None], what: str | None
) -> list[Cell | Button | str | int | None]:
    """The row of a host, with a spinner in its Status if something runs on it."""
    if what:
        row[1] = busy_cell(what)
    return row


# ------------------------------------------------------------------ updates
def _cve_link(cve: str, cves: Cves) -> Link:
    known = cves.score(cve)
    score = known.score if known else None
    href = f"https://app.opencve.io/cve/{cve}"
    if known is None:
        return Link(text=cve, href=href, pill="...", note="The score is being looked up")
    if score is None:
        return Link(text=cve, href=href, pill="?", note="It has no CVSS score yet")
    word = _word(score)
    status = {"critical": HealthStatus.CRITICAL, "high": WARNING}.get(word)
    note = f"CVSS {known.version if known else ''}: {word}"
    return Link(text=cve, href=href, pill=f"{score:.1f}", status=status, note=note)


def _fixes(u: PendingUpdate, cves: Cves) -> Cell | Links:
    """The CVEs that an update resolves, the most severe first."""
    found = cves.of(u)
    if found is None:
        return Cell(text="", note="not known")

    def score(cve: str) -> float:
        known = cves.score(cve)
        return known.score or 0 if known else 0

    found = sorted(sorted(found, reverse=True), key=score, reverse=True)
    top = score(found[0]) if found else None
    return Links(links=[_cve_link(cve, cves) for cve in found], sort=top)


def updates(
    known: Known, view: dict[str, str], working: list[Text], cves: Cves | None
) -> PanelContent:
    """A row for each update of each host, or those that fit what was chosen in the rings.
    ``cves``: None if they are not looked up."""
    read = [(h, s) for h, s in known if s]
    security = {u.package for _, s in read for u in s.security}
    chosen = _chosen(known, view, cves)
    fits = [(h, s.updates) for h, s in read] if chosen is None else chosen
    found = [(u, h) for h, some in fits for u in some]
    found.sort(key=lambda f: (f[0].package not in security, f[0].package, f[1].name.lower()))
    label = {h.id: name for name, h in labels(h for h, _ in known).items()}
    empty = "No pending updates." if chosen is None else "No such updates."
    selected = {"host": ALL, "mode": "upgrade"}  # the keys say which hosts
    urgent = [
        f"{u.package}{ON}{label[h.id]}" for u, h in found if u.severity is UpdateSeverity.SECURITY
    ]
    table = Table(
        columns=[
            *("Package", "Version", "Type"),
            *(["CVEs"] if cves else []),
            *("Host", ""),
        ],
        fixed=["Package", "Version", "Type", "Host"] if cves else [],
        lines=2,
        keys=[f"{u.package}{ON}{label[h.id]}" for u, h in found],
        rows=[
            [
                u.package,
                _version(u.current_version, u),
                _kind(u),
                *([_fixes(u, cves)] if cves else []),
                _link(h),
                _upgrade(h, u),
            ]
            for u, h in found
        ],
        empty=empty if read else "Nothing read yet.",
        search=True,
        tools=_all_hosts_buttons(read, label),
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
        picks=[
            Pick(name="security", label="Select all security updates", keys=urgent, status=WARNING)
        ]
        if urgent
        else [],
    )
    return PanelContent(blocks=[*working, table])


PREVIEW_HOSTS, PREVIEW_PACKAGES = 15, 8  # at most, in the question of autoremove


def _all_hosts_buttons(read: list[tuple[Host, HostState]], label: dict[str, str]) -> list[Button]:
    """Autoremove on all hosts, if any has packages that nothing needs any more. Its question
    names them, by host."""
    some = [(h, s.unneeded) for h, s in read if s.unneeded]
    if not some:
        return []
    some.sort(key=lambda found: label[found[0].id].lower())
    lines = []
    for h, names in some[:PREVIEW_HOSTS]:
        more = f" and {len(names) - PREVIEW_PACKAGES} more" if len(names) > PREVIEW_PACKAGES else ""
        lines.append(f"{label[h.id]}: {', '.join(names[:PREVIEW_PACKAGES])}{more}")
    if len(some) > PREVIEW_HOSTS:
        lines.append(f"and {len(some) - PREVIEW_HOSTS} more hosts")
    total = sum(len(names) for _, names in some)
    hosts = _count(len(some), "host")
    question = f"Remove {_count(total, 'package')} that nothing needs any more from {hosts}?"
    return [
        Button(
            action="autoremove",
            label=f"Remove unneeded packages ({total})",
            params={"host": ALL},
            confirm=question + "\n\n" + "\n".join(lines),
        )
    ]


# ------------------------------------------------------------------ one host
def packages(
    host: Host,
    state: HostState | None,
    view: dict[str, str],
    working: list[Text],
    cves: Cves | None,
) -> PanelContent:
    """Every package on a host, those with updates first. Or those with an update that fits what
    was chosen in the rings."""
    kind = view.get("kind", "")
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
    chosen = _ring_choice(state, view, cves)
    shown = [
        p
        for p in state.packages
        if (chosen is None or p.name in chosen)
        and (
            kind in ("all", "auto" if p.auto else "manual")
            or (kind == "updates" and p.name in updates)
            or (kind == "unneeded" and p.name in unneeded)
        )
    ]
    shown.sort(key=lambda p: (p.name not in security, p.name not in updates, p.name))
    rows: list[list[Cell | Links | Button | str | float | None]] = []
    for p in shown:
        u = updates.get(p.name)
        rows.append(
            [
                p.name,
                _version(p.version, u),
                _kind(u) if u else Cell(text=""),
                *([_fixes(u, cves) if u else Links(links=[])] if cves else []),
                "as a dependency" if p.auto else "on request",
                _megabytes(p.size),
                p.summary,
                _upgrade(host, u) if u else Cell(text=""),
                *_remove_buttons(host, p.name),
            ]
        )
    table = Table(
        columns=[
            *("Package", "Version", "Type"),
            *(["CVEs"] if cves else []),
            *("Reason", "Size", "Description", "", "", "", ""),
        ],
        hidden=["Type"],
        fixed=["Size"],
        lines=2,
        rows=rows,
        empty="No such packages.",
        search=True,
        page_size=PAGE,
        tools=[check],
        refresh_in_tools=True,
        filters=[
            InputField(
                name="kind", label="Show", type=FieldType.SELECT, choices=KINDS, default=kind
            )
        ],
    )
    read_at = Table(columns=["Last read"], rows=[[state.read_at]])
    return PanelContent(blocks=[*working, table, read_at])


def _upgrade(host: Host, update: PendingUpdate) -> Button:
    to = f"{update.package} to {update.available_version}"
    return Button(
        action="apply",
        label=f"Upgrade {to}",
        icon="upgrade",
        params={"host": host.id, "mode": "upgrade", "packages": update.package},
        confirm=f"Upgrade {to} on {host.name}?",
    )


def _remove_buttons(host: Host, package: str) -> list[Button]:
    """Three ways to remove one package. Each is simulated first, and then asks: see removal()."""
    here = {"host": host.id, "packages": package}
    return [
        Button(action="remove", label=f"Remove {package}", icon="delete", params=here, danger=True),
        Button(
            action="remove",
            label=f"Remove {package} with its settings",
            icon="delete_settings",
            params={**here, "purge": "true"},
            danger=True,
        ),
        Button(
            action="remove",
            label=f"Remove {package} with its dependents",
            icon="delete_linked",
            params={**here, "dependents": "true"},
            danger=True,
        ),
    ]


def removal(
    host: Host,
    state: HostState | None,
    names: list[str],
    others: list[str],
    changes: Sequence[Change],
    purge: bool,
) -> Question:
    """What a simulation says that removing ``names`` does: ``others`` go too, and ``changes`` are
    installed or upgraded in their place."""
    versions = state.versions() if state else {}
    what = names[0] if len(names) == 1 else _count(len(names), "package")
    text = f"Remove {what}" + (" with its settings" if purge else "")
    if others:
        text += f", and {_count(len(others), 'package')} that would go too,"
    rows = [Changed(name=n, before=versions.get(n) or "installed", after="removed") for n in names]
    rows += [
        Changed(name=n, detail="Goes too", before=versions.get(n) or "installed", after="removed")
        for n in others
    ]
    rows += [Changed(name=c.name, before=c.old or "not installed", after=c.new) for c in changes]
    note = "Simulated on the host just now. Nothing has changed yet."
    return Question(
        text=f"{text} from {host.name}?",
        columns=("Package", "Version"),
        changes=rows,
        note=note if others else f"No other package would be removed. {note}",
    )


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


# ------------------------------------------------------------------ upgrade with a preview
def upgrade_gone() -> PanelContent:
    text = "There is no such preview: Majakka may have restarted. Start again in By Host."
    return PanelContent(blocks=[Text(text=text)])


def _changes(found: list[Change], *, new: bool = False) -> Table:
    columns = ["Package", "Version"] if new else ["Package", "Installed now", "Will be installed"]
    rows = [[c.name, c.new] if new else [c.name, c.old, c.new] for c in found]
    return Table(columns=columns, rows=rows, search=len(rows) > 20, page_size=PAGE)


def upgrade_preview(preview: Preview, working: list[Text]) -> PanelContent:
    """What apt upgrade or full-upgrade would do on a host, to confirm or cancel."""
    host, name = preview.host, MODES[preview.mode]
    here = {"host": host.id, "mode": preview.mode}
    cancel = Button(action="cancel", label="Cancel", params=here)
    again = Button(action="preview", label="Simulate again", params=here)
    if preview.step == "simulating":
        text = f"Finding out what {name} would do on {host.name}..."
        return PanelContent(blocks=[Text(text=text), Buttons(items=[cancel])], reload_seconds=2)
    if preview.step == "failed":
        problem = Text(
            heading=f"{name} on {host.name}", text=preview.problem, status=HealthStatus.CRITICAL
        )
        return PanelContent(blocks=[problem, Buttons(items=[again, cancel])])
    if preview.step == "started":
        job = Cell(text="Show the job", href=f"/jobs/{preview.job}")
        started = Text(heading=f"{name} on {host.name}", text="It has started.")
        return PanelContent(blocks=[started, Table(columns=["Job"], rows=[[job]])])
    blocks: list[Block] = [*working]
    upgraded, new = preview.upgraded, preview.new
    if preview.nothing:
        blocks.append(
            Text(
                heading=f"{name} on {host.name}",
                text="There is nothing to do.",
                status=HealthStatus.OK,
            )
        )
    else:
        parts = [_count(len(upgraded), "package") + " upgraded"]
        if new:
            parts.append(_count(len(new), "new package") + " installed")
        if preview.removed:
            parts.append(_count(len(preview.removed), "package") + " removed")
        text = f"This is a simulation: nothing has changed yet. It would have {', '.join(parts)}."
        blocks.append(Text(heading=f"{name} on {host.name}", text=text))
    if preview.removed:
        text = f"These packages would be removed: {', '.join(preview.removed)}."
        blocks.append(Text(text=text, status=WARNING))
    if preview.kept:
        text = f"Kept back, as they need more than an upgrade: {', '.join(preview.kept)}."
        if not is_proxmox(host):
            text += " apt full-upgrade would install them."
        blocks.append(Text(text=text, status=HealthStatus.UNKNOWN))
    if upgraded:
        blocks += [Text(heading="Upgraded", text=""), _changes(upgraded)]
    if new:
        blocks += [Text(heading="Newly installed", text=""), _changes(new, new=True)]
    if preview.removed:
        blocks += [
            Text(heading="Removed", text=""),
            Table(columns=["Package"], rows=[[n] for n in preview.removed]),
        ]
    buttons = [again, cancel]
    if not preview.nothing:
        confirm = Button(
            action="apply",
            label=f"Run {name} on {host.name}",
            params=here,
            confirm=f"Run {name} on {host.name} now?"
            + (f" It removes {len(preview.removed)} package(s)." if preview.removed else ""),
            danger=bool(preview.removed),
        )
        buttons.insert(0, confirm)
    taken = utc_text(preview.at)
    blocks += [Buttons(items=buttons), Text(text=f"Simulated at {taken}.", hint=True)]
    return PanelContent(blocks=blocks)
