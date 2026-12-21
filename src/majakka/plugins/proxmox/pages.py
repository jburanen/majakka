"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from math import ceil

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Block,
    Button,
    Cell,
    Chart,
    FieldType,
    Filters,
    InputField,
    PanelContent,
    Series,
    Table,
    Text,
)

from .api import Guest, NodeState, Storage

OK, WARNING, CRITICAL = HealthStatus.OK, HealthStatus.WARNING, HealthStatus.CRITICAL
UNKNOWN = HealthStatus.UNKNOWN
KINDS = {"qemu": "VM", "lxc": "LXC"}
# The panels with a ring, which is also the name in their view -> the kind of guests it is about.
RINGS = {"vms": "qemu", "containers": "lxc"}
STATES = {"running": "Running", "stopped": "Stopped"}
ON = " on "  # between the id of a guest and its host, in what a user selects
PAGE = 50  # rows
GB = 1024**3
ALMOST_FULL, FULL = 80, 90  # percent
Known = Sequence[tuple[Host, NodeState | None]]
Doing = Mapping[tuple[str, int], str]  # (host id, guest id) -> such as "starting"


def no_hosts() -> PanelContent:
    text = "No hosts to show. Add one on the Hosts page, with the OS type Proxmox."
    return PanelContent(blocks=[Text(text=text)])


def labels(hosts: Iterable[Host]) -> dict[str, Host]:
    """The hosts by name, or by id if another one has the same name."""
    hosts = list(hosts)
    names = Counter(h.name for h in hosts)
    return {h.name if names[h.name] == 1 and h.name.isprintable() else h.id: h for h in hosts}


def _named(known: Known) -> list[tuple[str, Host, NodeState | None]]:
    names = {h.id: name for name, h in labels(h for h, _ in known).items()}
    return [(names[h.id], h, s) for h, s in known]


def _hidden(known: Known, *columns: str) -> list[str]:
    """The columns that are off by default. With a single host, all rows are about that one."""
    return [*columns, "Host"] if len(known) == 1 else list(columns)


def _uptime(seconds: int) -> str:
    minutes = seconds // 60
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def _gb(size: int) -> float:
    return round(size / GB, 1)


def _percent(part: float) -> str:
    return f"{round(100 * part)}%"


# ------------------------------------------------------------------ at a glance
def _state(g: Guest) -> str:
    return "running" if g.running else "stopped"


def _running(s: NodeState, kind: str) -> str:
    """Such as "17 (of 27)", without templates."""
    found = [g.running for g in s.guests if g.kind == kind and not g.template]
    return f"{sum(found)} (of {len(found)})"


def ring(known: Known, panel_id: str) -> PanelContent:
    """How many guests of one kind are running and stopped. A click filters the guests."""
    states = [s for _, s in known if s]
    if not states:
        return PanelContent(blocks=[Text(text="Nothing read yet.")])
    kind = RINGS[panel_id]
    found = Counter(
        _state(g) for s in states for g in s.guests if g.kind == kind and not g.template
    )
    chart = Chart(
        kind="ring",
        title="",
        labels=list(STATES.values()),
        keys=list(STATES),
        filter=panel_id,
        series=[Series(name="Guests", values=[found[key] for key in STATES])],
    )
    return PanelContent(blocks=[chart])


def nodes(known: Known, problems: Mapping[str, str], busy: bool) -> PanelContent:
    """``problems``: by host id, why its last reading failed. ``busy``: it changes soon."""
    blocks: list[Block] = []
    rows: list[list[Button | str | None]] = []
    for name, host, s in _named(known):
        if problem := problems.get(host.id):
            older = " What is shown here is older." if s else ""
            blocks.append(Text(text=f"{name}: {problem}{older}", status=CRITICAL))
        about = {"host": host.id}
        refresh = Button(
            action="list",
            label="Refresh",
            icon="refresh",
            params=about,
            last=s.read_at if s else None,
        )
        connect = Button(
            action="connect",
            label="Create a new API token",
            icon="key",
            confirm=f"Create a new API token on {name}? Majakka then uses that one. The one it "
            "created there before stops working.",
            params=about,
        )
        if s:
            system = str(host.facts.get("os", "")) or None  # core finds out, see READ_OS
            found = [system, _uptime(s.uptime), *(_running(s, k) for k in KINDS)]
        else:
            found = ["not read yet", "", "", ""]
        rows.append([name, *found, refresh, connect])
    columns = ["Host", "Version", "Uptime", "VMs", "LXCs", "", ""]
    blocks.append(Table(columns=columns, rows=rows))
    return PanelContent(blocks=blocks, reload_seconds=2 if busy else None)


# ------------------------------------------------------------------ guests
def _buttons(host: Host, g: Guest) -> list[Button | str]:
    """Those for its row, in three columns."""
    if g.template:
        return ["", "", ""]
    about = {"host": host.id, "guests": str(g.vmid)}
    what = f"{g.name} ({g.vmid})" if g.name else str(g.vmid)
    if not g.running:
        return [Button(action="start", label="Start", icon="run", params=about), "", ""]
    down, again = f"Shut down {what}?", f"Restart {what}?"
    now = f"Stop {what} at once, as if you pull the plug? It can lose data."
    return [
        Button(action="stop", label="Shut down", icon="power", confirm=down, params=about),
        Button(action="restart", label="Restart", icon="restart", confirm=again, params=about),
        Button(
            action="stop",
            label="Force stop",
            icon="stop_now",
            danger=True,
            confirm=now,
            params={**about, "force": "true"},
        ),
    ]


def _state_mark(g: Guest, doing: str | None) -> Cell | str:
    if doing:
        return Cell(text=doing, status=UNKNOWN, icon=True)  # a clock, as wide as the others
    if g.template:
        return "template"
    return Cell(text=g.status, status=OK if g.running else CRITICAL, icon=True)


def _bridges(state: NodeState, g: Guest) -> dict[str, str]:
    """What the network cards of a guest are on, with the VLANs, such as {"vmbr0": " (VLAN 10)"}."""
    setup = state.setups.get(g.vmid)
    found: dict[str, list[str]] = {}
    for nic in setup.nics if setup else []:
        found.setdefault(nic.bridge, []).append(nic.vlan)
    vlans = {bridge: ", ".join(dict.fromkeys(filter(None, v))) for bridge, v in found.items()}
    return {bridge: f" (VLAN {v})" if v else "" for bridge, v in vlans.items()}


def _iso(state: NodeState, g: Guest) -> Cell | None:
    """Containers have no CD drive."""
    setup = state.setups.get(g.vmid)
    if setup is None or g.kind != "qemu":
        return None
    if setup.iso:
        return Cell(text=setup.iso, symbol="disc", status=OK)
    return Cell(text="no ISO image", symbol="disc")


def guests(known: Known, view: Mapping[str, str], doing: Doing, busy: bool) -> PanelContent:
    """All guests, or those in the parts that were chosen in the rings. Each ring is about
    other guests, so with a part chosen in both, the guests of both are shown."""
    chosen = {(kind, view[by]) for by, kind in RINGS.items() if view.get(by) in STATES}
    rows: list[list[Cell | Button | str | int | float | None]] = []
    keys = []
    for name, host, state in _named(known):
        if not state:
            continue
        for g in state.guests:
            if chosen and (g.template or (g.kind, _state(g)) not in chosen):
                continue
            now = doing.get((host.id, g.vmid))
            buttons: list[Button | str] = ["", "", ""] if now else _buttons(host, g)
            keys.append(f"{g.vmid}{ON}{name}")
            rows.append(
                [
                    g.vmid,
                    _state_mark(g, now),
                    g.name or str(g.vmid),
                    KINDS[g.kind],
                    name,
                    _uptime(g.uptime) if g.running else None,
                    ceil(g.cpus) or None,
                    _gb(g.maxmem),
                    _iso(state, g),
                    ", ".join(f"{bridge}{vlans}" for bridge, vlans in _bridges(state, g).items()),
                    g.tags.replace(";", ", "),
                    *buttons,
                ]
            )
    pull_the_plug = "Stop the selected ones at once, as if you pull the plug? They can lose data."
    table = Table(
        columns=[
            *("ID", "State", "Name", "Type", "Host", "Uptime"),
            *("CPUs", "RAM (GB)", "ISO", "Network", "Tags", "", "", ""),
        ],
        hidden=_hidden(known, "CPUs", "Tags"),
        fixed=["ID", "State", "Type", "Uptime", "CPUs", "RAM (GB)", "ISO"],
        rows=rows,
        keys=keys,
        search=True,
        page_size=PAGE,
        empty="None of these now. Click the chosen part of the ring again to see all."
        if chosen
        else "No virtual machines or containers to show.",
        select=[
            Button(action="start", label="Start"),
            Button(action="stop", label="Shut down", confirm="Shut down the selected ones?"),
            Button(action="restart", label="Restart", confirm="Restart the selected ones?"),
            Button(
                action="stop",
                label="Force stop",
                danger=True,
                confirm=pull_the_plug,
                params={"force": "true"},
            ),
        ],
    )
    return PanelContent(blocks=[table], reload_seconds=2 if busy else None)


# ------------------------------------------------------------------ storage and networking
def _usage(s: Storage) -> Cell | None:
    if not s.active or not s.total:
        return None
    percent = 100 * s.used / s.total
    status = CRITICAL if percent >= FULL else WARNING if percent >= ALMOST_FULL else OK
    return Cell(text=_percent(percent / 100), status=status)


def _storage_status(s: Storage) -> Cell | str:
    if not s.enabled:
        return "disabled"
    return Cell(text="active", status=OK) if s.active else Cell(text="not active", status=CRITICAL)


def storage(known: Known) -> PanelContent:
    rows = [
        [
            s.storage,
            name,
            s.type,
            _storage_status(s),
            _usage(s),
            _gb(s.used) if s.active else None,
            _gb(s.total) if s.active else None,
            ", ".join(sorted(filter(None, s.content.split(",")))),
            "yes" if s.shared else "no",
        ]
        for name, _, state in _named(known)
        for s in (state.storages if state else [])
    ]
    columns = [
        *("Storage", "Host", "Type", "Status", "In use", "Used (GB)", "Size (GB)"),
        *("Content", "Shared"),
    ]
    empty = "No storage to show."
    hidden = _hidden(known, "Shared")
    return PanelContent(blocks=[Table(columns=columns, hidden=hidden, rows=rows, empty=empty)])


def _users(state: NodeState) -> dict[str, list[str]]:
    """By interface: the names of the guests with a network card on it. An interface for a VLAN of
    a bridge, such as vmbr0.10, has the guests in that VLAN."""
    found: dict[str, list[str]] = {}
    vlans = {i.vlan: i.iface for i in state.interfaces if i.vlan}
    for g in state.guests:
        if g.template:
            continue
        name = g.name or str(g.vmid)
        setup = state.setups.get(g.vmid)
        cards = {(nic.bridge, nic.vlan) for nic in setup.nics} if setup else set()
        for iface in {bridge for bridge, _ in cards} | {vlans[c] for c in cards if c in vlans}:
            found.setdefault(iface, []).append(name)
    return found


def networks(known: Known, view: Mapping[str, str]) -> PanelContent:
    """The interfaces that fit all buttons that are on. At first, that is only Active."""
    active, with_ip, assigned = (
        view.get(name, usual) == "true"
        for name, usual in (("active", "true"), ("ip", "false"), ("assigned", "false"))
    )
    rows = []
    blocks: list[Block] = []
    for name, _, state in _named(known):
        if state and state.hides_bridges:
            text = (
                f"{name}: Proxmox VE leaves out the bridges, because the API token lacks the "
                "privilege SDN.Audit. To fix it, create a new API token with the key in the panel "
                "Proxmox hosts."
            )
            blocks.append(Text(text=text, status=WARNING))
        users = _users(state) if state else {}
        for i in state.interfaces if state else []:
            addresses = ", ".join(filter(None, (i.cidr or i.address, i.cidr6)))
            used_by = ", ".join(users.get(i.iface, []))
            if (
                (active and not i.active)
                or (with_ip and not addresses)
                or (assigned and not used_by)
            ):
                continue
            rows.append(
                [
                    i.iface,
                    name,
                    i.type,
                    # Not every interface is in use, so this is no problem by itself.
                    Cell(text="active", status=OK) if i.active else "not active",
                    used_by,
                    addresses,
                    ", ".join(filter(None, (i.gateway, i.gateway6))),
                    i.bridge_ports or i.slaves,
                    "yes" if i.bridge_vlan_aware else "no",
                    "yes" if i.autostart else "no",
                    " ".join(i.comments.split()),
                ]
            )
    extra = ["Address", "Gateway", "Ports", "VLAN aware", "Starts at boot", "Comment"]
    table = Table(
        columns=["Interface", "Host", "Type", "Status", "VMs/LXCs", *extra],
        hidden=_hidden(known, *extra),
        rows=rows,
        empty="No such network interfaces.",
    )
    buttons = [
        InputField(name=name, label=label, type=FieldType.BOOL, default=on, help=text)
        for name, label, on, text in (
            ("active", "Active", active, "Only interfaces that are active"),
            ("ip", "With IP", with_ip, "Only interfaces with an IP address"),
            ("assigned", "Assigned to VM", assigned, "Only interfaces that a VM or LXC uses"),
        )
    ]
    return PanelContent(blocks=[*blocks, Filters(fields=buttons, buttons=True), table])
