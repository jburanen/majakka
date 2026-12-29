"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from majakka.core.models import HealthStatus, Host, PendingUpdate, UpdateSeverity
from majakka.core.plugins import (
    Button,
    Buttons,
    Cell,
    Chart,
    ChartColor,
    DataPoint,
    FieldType,
    Filters,
    InputField,
    Link,
    Links,
    PanelContent,
    Pick,
    Series,
    Table,
    Text,
    chosen_keys,
    utc_text,
)

from .cves import Cves, cves_of
from .state import AUTO_LEVELS, CLASSES, HostState, kind, msrc, title

ALL = ""  # the choice "All hosts"
ON = " on "  # between the update and the host, in what a user selects
PAGE = 50  # rows
KINDS = {"pending": "Pending updates", "installed": "Installed updates"}
# How Microsoft rates a security update (MSRC), and "unknown" for one that it did not rate.
SEVERITIES = {
    "critical": "Critical",
    "important": "Important",
    "moderate": "Moderate",
    "low": "Low",
    "unknown": "Unrated",
}
# Their colours in the Security ring: the more severe, the warmer.
SEVERITY_COLORS: dict[str, ChartColor] = {
    "critical": "red",
    "important": "orange",
    "moderate": "yellow",
    "low": "green",
    "unknown": "grey",
}
# What each counts for in the data points of core, which are named after CVSS.
DATA_POINT = {
    "critical": DataPoint.SECURITY_CRITICAL,
    "important": DataPoint.SECURITY_HIGH,
    "moderate": DataPoint.SECURITY_MEDIUM,
    "low": DataPoint.SECURITY_LOW,
    "unknown": DataPoint.SECURITY_UNKNOWN,
}
TYPES = {name.lower().replace(" ", "-"): name for name in [*CLASSES.values(), "Other"]}
Known = Sequence[tuple[Host, HostState | None]]
WARNING = HealthStatus.WARNING


def no_hosts(tags: str = "") -> PanelContent:
    if tags:
        return PanelContent(blocks=[Text(text=f"No host with this plugin has a tag of: {tags}.")])
    text = "No hosts to show. Choose this plugin on a host, or give the host the plugin's tag."
    return PanelContent(blocks=[Text(text=text)])


def labels(hosts: Iterable[Host]) -> dict[str, Host]:
    """The hosts by name, or by id if another one has the same name."""
    hosts = list(hosts)
    names = Counter(h.name for h in hosts)
    return {h.name if names[h.name] == 1 and h.name.isprintable() else h.id: h for h in hosts}


def _link(host: Host, note: str = "", logo: bool = False) -> Cell:
    """To the page about the host."""
    href = f"/plugins/msft_wu/hosts/{quote(host.id, safe='')}"
    return Cell(text=host.name, note=note, href=href, os_logo=host.id if logo else "")


def _type_key(update: PendingUpdate) -> str:
    return kind(update).lower().replace(" ", "-")


# ------------------------------------------------------------------ overview
def severity(u: PendingUpdate) -> str:
    """One of SEVERITIES, or empty for an update that is not about security."""
    if u.severity is not UpdateSeverity.SECURITY:
        return ""
    return msrc(u).lower() or "unknown"


def data_points(state: HostState) -> dict[DataPoint, int]:
    """What the plugin reports about a host, see DataPoint."""
    found = Counter(severity(u) for u in state.updates)
    found_too = {
        DataPoint.UPDATES: len(state.updates),
        DataPoint.REBOOT: int(state.reboot_required),
    }
    return found_too | {point: found[word] for word, point in DATA_POINT.items()}


def _system(host: Host) -> str:
    """Such as "Server 2025 24H2". Empty if Majakka has not read it yet."""
    return str(host.facts.get("os", ""))


def _group(host: Host, by: str) -> str:
    return host.id if by == "on" else _system(host) or "unknown"


def _largest(known: Known, by: str) -> tuple[dict[str, str], Counter[str]]:
    """Names and numbers of updates by host ("on") or by "os", those with the most first."""
    counts: Counter[str] = Counter()
    for h, s in known:
        if s:
            counts[_group(h, by)] += len(s.updates)
    if by == "on":
        names = {h.id: name for name, h in labels(h for h, _ in known).items()}
    else:
        names = {key: key for key in counts} | {"unknown": "Not known"}
    keys = sorted(counts, key=lambda k: (-counts[k], names[k].lower()))
    return {k: names[k] for k in keys}, counts


def ring(known: Known, by: str) -> PanelContent:
    """All pending updates of all hosts, divided by "type", host ("on") or "os". Or those that are
    about security, by "severity"."""
    read = [s for _, s in known if s]
    if not read:
        return PanelContent(blocks=[Text(text="Nothing read yet.")])
    if by in ("on", "os"):
        names, counts = _largest(known, by)
    else:
        names = SEVERITIES if by == "severity" else TYPES
        counts = Counter(
            severity(u) if by == "severity" else _type_key(u) for s in read for u in s.updates
        )
        if by == "type":  # the types that no host has are left out: there are many
            names = {k: v for k, v in names.items() if counts[k]} or {"other": "Other"}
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


# The columns Critical and Important of the hosts. A click puts "<severity> <host id>" in
# view[LEVELS], and filters the updates by it.
LEVELS = "level"
LEVEL_COLUMNS = {"critical": "Crit", "important": "High"}
NOT_CHOSEN = "none"


def _level_choice(view: dict[str, str]) -> tuple[str, str] | None:
    word, _, host_id = view.get(LEVELS, "").partition(" ")
    return (word, host_id) if word in LEVEL_COLUMNS and host_id else None


def _level_cell(host: Host, s: HostState, word: str, now: tuple[str, str] | None) -> Cell:
    n = sum(severity(u) == word for u in s.updates)
    if not n:
        return Cell(text="0")
    chosen = now == (word, host.id)
    return Cell(
        text=str(n),
        status=WARNING,
        filter=LEVELS,
        value=NOT_CHOSEN if chosen else f"{word} {host.id}",
        chosen=chosen,
    )


def _dot(status: HealthStatus, text: str) -> Cell:
    return Cell(text=text, status=status, dot=True)


def _state(s: HostState) -> Cell:
    """A dot in the colour of the most severe pending update, as in the Security ring."""
    found = {severity(u) for u in s.updates} - {""}
    worst = next((word for word in SEVERITIES if word in found), None)
    if worst:
        status = HealthStatus.CRITICAL if worst in ("critical", "important") else WARNING
        text = "Security updates are pending: " + (
            "not rated" if worst == "unknown" else f"the most severe is {SEVERITIES[worst]}"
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


def ahead(when: datetime, now: datetime) -> str:
    """Such as "in 2d 5h", "in 5h 10m" or "in 4m"."""
    minutes = max(0, int((when - now).total_seconds() // 60))
    days, hours, rest = minutes // 1440, minutes % 1440 // 60, minutes % 60
    if days:
        return f"in {days}d {hours}h" if hours else f"in {days}d"
    return f"in {hours}h {rest}m" if hours else f"in {rest}m"


def _auto(s: HostState, now: datetime) -> Cell:
    """When Windows installs updates by itself, with the next time as its tooltip, or why it
    does not."""
    plan = s.schedule
    if when := plan.next_install(now):
        note = "(by GPO)" if plan.source == "policy" else ""
        return Cell(text=plan.plan(), note=note, tooltip=f"Next: {ahead(when, now)}")
    if not plan.source:
        return Cell(text="not set")
    return Cell(text=AUTO_LEVELS.get(plan.level, "").lower() or "not scheduled")


def _host_row(
    host: Host,
    s: HostState | None,
    now: tuple[str, str] | None,
    now_utc: datetime,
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
            *[None] * 8,
            check,
        ]
    return [
        _link(host, f"({len(s.updates)} to install)", logo=True),
        _state(s),
        len(s.security),
        *(_level_cell(host, s, word, now) for word in LEVEL_COLUMNS),
        _restart(host, s, stops),
        _auto(s, now_utc),
        s.source or None,
        Cell(text=utc_text(s.installed_at)) if s.installed_at else None,  # in local time
        len(s.hotfixes),
        check,
    ]


def _chosen(
    known: Known, view: dict[str, str], columns: bool = True
) -> list[tuple[Host, list[PendingUpdate]]] | None:
    """The updates that fit the parts chosen in all rings, and with ``columns`` in a column
    Critical or Important of the hosts, for each host that has some. ``None`` if nothing is
    chosen."""
    parts: dict[str, Iterable[str]] = {"severity": SEVERITIES, "type": TYPES}
    parts |= {by: _largest(known, by)[0] for by in ("on", "os")}
    found_in = {by: chosen_keys(view.get(by, ""), names) for by, names in parts.items()}
    chosen = {by: keys for by, keys in found_in.items() if keys is not None}
    if columns and (column := _level_choice(view)):
        chosen["on"] = chosen.get("on", {column[1]}) & {column[1]}
        chosen["severity"] = chosen.get("severity", {column[0]}) & {column[0]}
    if not chosen:
        return None

    def part(host: Host, update: PendingUpdate, by: str) -> str:
        if by == "severity":
            return severity(update)
        if by == "type":
            return _type_key(update)
        return _group(host, by)

    found = []
    for h, s in known:
        if s is None:
            continue
        fits = [u for u in s.updates if all(part(h, u, k) in v for k, v in chosen.items())]
        if fits:
            found.append((h, fits))
    return found


def overview(
    known: Known,
    view: dict[str, str],
    busy: dict[str, str],
    names: dict[str, Host],
    stops: dict[str, str],
) -> PanelContent:
    """Every host, or those with an update that fits what was chosen in the rings.
    ``busy``: what runs on hosts now, by id, a spinner in their Status.
    ``stops``: what else a restart stops, by the id of the host, for those that need one.
    ``names``: the labels() of all hosts of the plugin."""
    chosen = _chosen(known, view, columns=False)  # all of them stay, to choose another
    shown = None if chosen is None else {h.id for h, _ in chosen}
    label = {h.id: name for name, h in names.items()}
    rows = [(h, s) for h, s in known if shown is None or h.id in shown]
    now = _level_choice(view)
    table = Table(
        columns=[
            *("Host", "Status", "Security", *LEVEL_COLUMNS.values()),
            *("Restart", "Auto install", "Source", "Last installed", "Installed", ""),
        ],
        keys=[label[h.id] for h, _ in rows],
        rows=[
            _busy(_host_row(h, s, now, datetime.now(UTC), stops.get(h.id, "")), busy.get(h.id))
            for h, s in rows
        ],
        hidden=["Source", "Installed"],
        empty="No host has such updates.",
        search=True,
        page_size=PAGE,
    )
    return PanelContent(blocks=[table])


def _busy(row: list[Any], what: str | None) -> list[Any]:
    """The row of a host, with a spinner in its Status if something runs on it."""
    if what:
        row[1] = Cell(text=what[:1].upper() + what[1:], symbol="spinner")
    return row


# ------------------------------------------------------------------ updates
def _severity_cell(u: PendingUpdate) -> Cell | str:
    word = msrc(u)
    status = {"Critical": HealthStatus.CRITICAL, "Important": WARNING}.get(word)
    if status:
        return Cell(text=word, status=status)
    return word or ("unrated" if u.severity is UpdateSeverity.SECURITY else "")


GUIDE = "https://msrc.microsoft.com/update-guide/vulnerability/"  # Microsoft's page of a CVE


def _word(score: float) -> str:
    """How severe a CVSS score is: critical, high, medium or low."""
    limits = {"critical": 9, "high": 7, "medium": 4}
    return next((word for word, least in limits.items() if score >= least), "low")


def _cve_link(cve: str, cves: Cves | None) -> Link:
    """With its CVSS score before it, as in the apt plugin."""
    href = f"{GUIDE}{quote(cve)}"
    if cves is None:
        return Link(text=cve, href=href)
    known = cves.score(cve)
    if known is None:
        return Link(text=cve, href=href, pill="...", note="The score is being looked up")
    if known.score is None:
        return Link(text=cve, href=href, pill="?", note="It has no CVSS score yet")
    word = _word(known.score)
    status = {"critical": HealthStatus.CRITICAL, "high": WARNING}.get(word)
    note = f"CVSS {known.version}: {word}"
    return Link(text=cve, href=href, pill=f"{known.score:.1f}", status=status, note=note)


def _cves(u: PendingUpdate, cves: Cves | None) -> Links:
    """The CVEs that an update resolves, the most severe first. ``cves``: None if their scores
    are not looked up."""

    def score(cve: str) -> float:
        known = cves.score(cve) if cves else None
        return known.score or 0 if known else 0

    found = sorted(sorted(cves_of(u), reverse=True), key=score, reverse=True)
    top = score(found[0]) if found and cves else None
    return Links(links=[_cve_link(cve, cves) for cve in found], sort=top)


def _article(kb: str) -> str:
    """Microsoft's page about a KB article."""
    return f"https://support.microsoft.com/help/{quote(kb.removeprefix('KB'))}"


def _title(u: PendingUpdate) -> Cell:
    """The title, linked to what Microsoft says about the update."""
    kbs = u.metadata.get("kb") or []
    href = str(u.metadata.get("info", "")) or (_article(kbs[0]) if kbs else "")
    return Cell(text=title(u), href=href or None)


def _megabytes(u: PendingUpdate) -> str | None:
    """Such as "22 MB": whole MB, but never 0 MB for an update with a size."""
    size = int(u.metadata.get("size") or 0)
    return f"{max(1, int(size / 1024**2 + 0.5))} MB" if size else None


def _kb(u: PendingUpdate) -> Cell | str:
    kbs = u.metadata.get("kb") or []
    if not kbs:
        return ""
    return Cell(text=kbs[0], href=_article(kbs[0]))


def updates(
    known: Known, view: dict[str, str], working: list[Text], cves: Cves | None
) -> PanelContent:
    """A row for each update of each host, or those that fit what was chosen in the rings."""
    read = [(h, s) for h, s in known if s]
    chosen = _chosen(known, view)
    fits = [(h, s.updates) for h, s in read] if chosen is None else chosen
    found = [(u, h) for h, some in fits for u in some]
    order = list(SEVERITIES)
    found.sort(
        key=lambda f: (
            order.index(severity(f[0])) if severity(f[0]) else len(order),
            title(f[0]),
            f[1].name.lower(),
        )
    )
    label = {h.id: name for name, h in labels(h for h, _ in known).items()}
    empty = "No pending updates." if chosen is None else "No such updates."
    selected = {"host": ALL, "mode": "all"}  # the keys say which hosts
    urgent = [
        f"{u.package}{ON}{label[h.id]}" for u, h in found if u.severity is UpdateSeverity.SECURITY
    ]
    table = Table(
        columns=["Update", "KB", "Type", "Severity", "CVEs", "Size", "Restart", "Host", ""],
        fixed=["KB", "Type", "Severity", "Host"],
        hidden=["KB", "Type"],
        keys=[f"{u.package}{ON}{label[h.id]}" for u, h in found],
        rows=[
            [
                _title(u),
                _kb(u),
                kind(u),
                _severity_cell(u),
                _cves(u, cves),
                _megabytes(u),
                "may be needed" if u.requires_reboot else "",
                _link(h),
                _install(h, u),
            ]
            for u, h in found
        ],
        empty=empty if read else "Nothing read yet.",
        search=True,
        page_size=PAGE,
        select=[
            Button(
                action="apply",
                label="Install selected",
                params=selected,
                confirm="Install these updates?",
            ),
        ],
        picks=[
            Pick(name="security", label="Select all security updates", keys=urgent, status=WARNING)
        ]
        if urgent
        else [],
    )
    return PanelContent(blocks=[*working, table])


def _install(host: Host, update: PendingUpdate) -> Button:
    name = title(update)
    return Button(
        action="apply",
        label=f"Install {name}",
        icon="upgrade",
        params={"host": host.id, "mode": "all", "packages": update.package},
        confirm=f"Install {name} on {host.name}?",
    )


# ------------------------------------------------------------------ one host
def host_updates(
    host: Host, state: HostState | None, shown: str, working: list[Text], cves: Cves | None
) -> PanelContent:
    """The pending updates of a host, or those that are installed."""
    shown = shown if shown in KINDS else "pending"
    check = Button(
        action="check",
        label="Check for updates",
        icon="refresh",
        params={"host": host.id},
        last=state.checked_at if state else None,
    )
    if state is None:
        text = f"Not read yet: {host.name}. Check for updates to read it."
        return PanelContent(
            blocks=[*working, Buttons(items=[check]), Text(text=text, status=HealthStatus.UNKNOWN)]
        )
    field = InputField(
        name="kind", label="Show", type=FieldType.SELECT, choices=KINDS, default=shown
    )
    if shown == "installed":
        table = Table(
            columns=["KB", "Type", "Installed on"],
            rows=[
                [
                    Cell(text=h.id, href=_article(h.id)) if h.id.startswith("KB") else h.id,
                    h.kind,
                    h.installed or None,
                ]
                for h in state.hotfixes
            ],
            empty="Windows lists no installed updates.",
            search=True,
            page_size=PAGE,
        )
    else:
        table = Table(
            columns=["Update", "KB", "Type", "Severity", "CVEs", "Size", "Restart", ""],
            fixed=["KB", "Type", "Severity"],
            keys=[u.package for u in state.updates],
            rows=[
                [
                    _title(u),
                    _kb(u),
                    kind(u),
                    _severity_cell(u),
                    _cves(u, cves),
                    _megabytes(u),
                    "may be needed" if u.requires_reboot else "",
                    _install(host, u),
                ]
                for u in state.updates
            ],
            empty="Up to date.",
            search=True,
            page_size=PAGE,
            select=[
                Button(
                    action="apply",
                    label="Install selected",
                    params={"host": host.id, "mode": "all"},
                    confirm=f"Install these updates on {host.name}?",
                )
            ],
        )
    plan = state.schedule
    when = plan.next_install(datetime.now(UTC))
    auto = plan.describe() + (" (it always restarts then)" if plan.reboot and when else "")
    about = Table(
        columns=["Last read", "Source", "Restart", "Automatic installs", "Next"],
        rows=[[state.read_at, state.source or None, _restart(host, state, ""), auto, when]],
    )
    return PanelContent(
        blocks=[Filters(fields=[field]), *working, Buttons(items=[check]), table, about]
    )
