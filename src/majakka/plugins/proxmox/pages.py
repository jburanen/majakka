"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby, pairwise
from math import ceil
from urllib.parse import quote

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Block,
    Button,
    Cell,
    Chart,
    ChartColor,
    Choice,
    Diagram,
    DrawerContent,
    DrawerGroup,
    Edge,
    Fields,
    FieldType,
    Filters,
    InputField,
    LinkedHost,
    Node,
    NodeLine,
    PanelContent,
    Question,
    Series,
    Table,
    Text,
    host_href,
)

from .api import Boot, Guest, HostSettings, Image, NodeState, Setup, Storage

OK, WARNING, CRITICAL = HealthStatus.OK, HealthStatus.WARNING, HealthStatus.CRITICAL
UNKNOWN = HealthStatus.UNKNOWN
KINDS = {"qemu": "VM", "lxc": "LXC"}
# The panels with a ring, which is also the name in their view -> the kind of guests it is about.
RINGS = {"vms": "qemu", "containers": "lxc"}
STATES = {"running": "Running", "stopped": "Stopped"}
ON = " on "  # between the id of a guest and its host, in what a user selects
PAGE = 50  # rows
MAX_IMAGES = 1000  # as many as a question can have
MAX_BOOT = 99  # guests in the boot sequence: a diagram has 100 boxes, and one is the host
MAX_BOOT = 10**9 - 1  # of the order and the delays
GB = 1024**3
ALMOST_FULL, FULL = 75, 95  # percent of a storage in use: yellow, and red
# From how many percent of the RAM and CPUs of a host, configured for guests, the text is yellow and
# red. The names are those of the settings.
LIMITS = {"ram_yellow": 80, "ram_red": 95, "cpu_yellow": 150, "cpu_red": 175}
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


def _named(known: Known, chosen: Host | None = None) -> list[tuple[str, Host, NodeState | None]]:
    """With ``chosen``, only that one, by the name it has among all of them."""
    names = {h.id: name for name, h in labels(h for h, _ in known).items()}
    return [(names[h.id], h, s) for h, s in known if chosen is None or h.id == chosen.id]


def _hidden(*columns: str) -> list[str]:
    """The columns that are off by default. All rows are about the chosen host, so Host too."""
    return [*columns, "Host"]


def _uptime(seconds: int) -> str:
    minutes = seconds // 60
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def _percent(part: float) -> str:
    return f"{round(100 * part)}%"


# ------------------------------------------------------------------ at a glance
def _state(g: Guest) -> str:
    return "running" if g.running else "stopped"


def _running(s: NodeState, kind: str) -> Cell:
    """Such as "17 (of 27)", without templates."""
    found = [g.running for g in s.guests if g.kind == kind and not g.template]
    return Cell(text=str(sum(found)), hint=f"(of {len(found)})")


def ring(known: Known, panel_id: str, chosen: Host) -> PanelContent:
    """How many guests of one kind are running and stopped on ``chosen``. A click filters the
    guests."""
    states = [s for h, s in known if s and h.id == chosen.id]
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
        colors=["green", "red"],  # running is good, stopped not: as in every such chart
    )
    return PanelContent(blocks=[chart])


def _given(part: float, yellow: int, red: int, tooltip: str) -> Cell:
    """How much of something the host gives to its guests. The colour goes by what is shown."""
    percent = round(100 * part)
    color: ChartColor | None = "red" if percent >= red else "yellow" if percent >= yellow else None
    return Cell(text=f"{percent}%", color=color, tooltip=tooltip)


def _given_ram(s: NodeState, limits: Mapping[str, int]) -> Cell | None:
    if not s.memory:
        return None
    guests = [g for g in s.guests if not g.template]
    given = sum(g.maxmem for g in guests)
    running = sum(g.maxmem for g in guests if g.running)
    text = (
        f"{_whole_gb(given)} of {_whole_gb(s.memory)}, of which {_whole_gb(running)} for guests "
        "that are running"
    )
    return _given(given / s.memory, limits["ram_yellow"], limits["ram_red"], text)


def _given_cpus(s: NodeState, limits: Mapping[str, int]) -> Cell | None:
    if not s.cpus:
        return None
    given = running = 0.0
    unlimited = 0
    for g in s.guests:
        if g.template:
            continue
        setup = s.setups.get(g.vmid)
        # Of a container without a limit, Proxmox VE says that it has all CPUs of the host.
        if g.kind == "lxc" and g.cpus >= s.cpus and not (setup and setup.cores):
            unlimited += 1
            continue
        given += g.cpus
        running += g.cpus if g.running else 0
    text = f"{given:g} of {s.cpus} CPUs, of which {running:g} for guests that are running"
    if unlimited:
        text += f". Not counted: {unlimited} container(s) without a limit"
    return _given(given / s.cpus, limits["cpu_yellow"], limits["cpu_red"], text)


def nodes(
    known: Known,
    problems: Mapping[str, str],
    busy: bool,
    chosen: Host,
    limits: Mapping[str, int],
) -> PanelContent:
    """``problems``: by host id, why its last reading failed. ``busy``: it changes soon. A click
    on a host chooses it for the other panels on the page: ``chosen`` is the one now. ``limits``: as
    LIMITS."""
    blocks: list[Block] = []
    rows: list[list[Cell | Button | str | None]] = []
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
        found: list[Cell | Button | str | None]
        if s:
            system = str(host.facts.get("os", "")) or None  # core finds out, see READ_OS
            found = [
                *(system, _uptime(s.uptime), *(_running(s, k) for k in KINDS)),
                *(_given_ram(s, limits), _given_cpus(s, limits)),
            ]
        else:
            found = ["not read yet", "", "", "", "", ""]
        choice = Cell(text=name, filter="host", value=host.id, chosen=host.id == chosen.id)
        details = Cell(
            text="Host details: boot sequence, storage and networking",
            symbol="info",
            href=host_href("proxmox", host.id),
        )
        rows.append([choice, *found, details, refresh, connect])
    columns = ["Host", "Version", "Uptime", "VMs", "LXCs", "RAM", "CPU cores", "", "", ""]
    # Not what they use: Majakka does not monitor that.
    groups = {"Configured for guests": ["RAM", "CPU cores"]}
    blocks.append(Table(columns=columns, groups=groups, rows=rows))
    return PanelContent(blocks=blocks, reload_seconds=2 if busy else None)


# ------------------------------------------------------------------ guests
def _buttons(host: Host, g: Guest, itself: LinkedHost | None) -> list[Button | str]:
    """Those for its row, in three columns. ``itself``: the host in Majakka that the guest is. Core
    restarts that one, and shows first what else stops."""
    if g.template:
        return ["", "", ""]
    about = {"host": host.id, "guests": str(g.vmid)}
    what = _what(g)
    if not g.running:
        start = Button(
            action="start", label="Start", icon="run", confirm=f"Start {what}?", params=about
        )
        return [start, "", ""]
    down, again = f"Shut down {what}?", f"Restart {what}?"
    now = f"Stop {what} at once, as if you pull the plug? It can lose data."
    return [
        Button(action="stop", label="Shut down", icon="power", confirm=down, params=about),
        Button(reboot=itself.id, label="Restart", icon="restart")
        if itself
        else Button(action="restart", label="Restart", icon="restart", confirm=again, params=about),
        Button(
            action="stop",
            label="Force stop",
            icon="stop_now",
            danger=True,
            confirm=now,
            params={**about, "force": "true"},
        ),
    ]


def _add_host(host: Host, g: Guest) -> Button:
    return Button(
        action="add_host",
        label="Add as host in Majakka",
        icon="add",
        params={"host": host.id, "guest": str(g.vmid)},
    )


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


def _what(g: Guest) -> str:
    return f"{g.name} ({g.vmid})" if g.name else str(g.vmid)


def _iso(host: Host, state: NodeState, g: Guest) -> Cell | Button | None:
    """A click ejects the ISO image, or asks which one to put in. Containers have no CD
    drive."""
    setup = state.setups.get(g.vmid)
    if setup is None or g.kind != "qemu":
        return None
    if not setup.cd_drives:
        return Cell(text="no CD drive", symbol="disc")
    if g.template:
        return Cell(
            text=setup.iso or "no ISO image", symbol="disc", status=OK if setup.iso else None
        )
    about = {"host": host.id, "guest": str(g.vmid)}
    if setup.iso:
        return Button(
            action="iso",
            label="Eject",
            icon="disc",
            on=True,
            note=setup.iso,
            confirm=f"Eject {setup.iso} from {_what(g)}?",
            params={**about, "image": ""},
        )
    note = "No ISO image"
    return Button(
        action="images", label="Choose one", icon="disc", on=False, note=note, params=about
    )


def _console(host: Host, g: Guest) -> Button | None:
    if g.template or not g.running:
        return None
    about = {"host": host.id, "guest": str(g.vmid)}
    return Button(console=True, label="Open the console", icon="console", params=about)


def _cpus(setup: Setup | None, g: Guest) -> str | int | None:
    """Such as 12(2,6): 12 in all, in 2 sockets with 6 cores each."""
    if g.kind == "qemu" and setup and setup.sockets and setup.cores:
        return f"{setup.sockets * setup.cores}({setup.sockets},{setup.cores})"
    return ceil(g.cpus) or None


def _ram(size: int) -> str | None:
    """In whole GB, but never 0 GB for a guest that has some."""
    if not size:
        return None
    whole = Decimal(size) / GB
    return f"{max(1, int(whole.quantize(Decimal(1), ROUND_HALF_UP)))} GB"


def _agent(setup: Setup | None, g: Guest) -> str | None:
    """Whether the QEMU guest agent is turned on. Containers need none."""
    if g.kind != "qemu" or setup is None:
        return None
    return "yes" if setup.agent else "no"


def _boot(setup: Setup | None, g: Guest) -> Cell | str | None:
    """Whether it starts with its host, such as "yes, order 1"."""
    if setup is None or g.template:
        return None
    boot = setup.boot
    if not boot.on:
        return "no"
    text = "yes" if boot.order is None else f"yes, order {boot.order}"
    waits = [
        f"{label}: {value} s"
        for label, value in (("Startup delay", boot.up), ("Shutdown timeout", boot.down))
        if value is not None
    ]
    return Cell(text=text, tooltip=", ".join(waits))


def _edit_boot(host: Host, setup: Setup | None, g: Guest) -> Button | None:
    if setup is None or g.template:
        return None
    about = {"host": host.id, "guest": str(g.vmid)}
    return Button(
        drawer="boot",
        label="Edit the start at boot and clipboard"
        if g.kind == "qemu"
        else "Edit the start at boot",
        icon="pencil",
        params=about,
    )


def _details(itself: LinkedHost) -> Cell:
    """Opens its Host details. Not host_href(): this plugin does not use most guests itself."""
    return Cell(text=itself.name, href=f"/hosts/{quote(itself.id, safe='')}/details")


def guests(
    known: Known,
    view: Mapping[str, str],
    doing: Doing,
    busy: bool,
    here: Host,
    hosts_too: Mapping[int, LinkedHost] | None = None,
) -> PanelContent:
    """The guests of ``here``: all, or those in the parts that were chosen in the rings. Each
    ring is about other guests, so with a part chosen in both, the guests of both are shown.
    ``hosts_too``: by id, those that are hosts in Majakka."""
    chosen = {(kind, view[by]) for by, kind in RINGS.items() if view.get(by) in STATES}
    rows: list[list[Cell | Button | str | int | float | None]] = []
    keys = []
    blocks: list[Block] = []
    for name, host, state in _named(known, here):
        if not state:
            continue
        if state.hides_addresses:
            text = (
                f"{name}: The API token may not ask guest agents for the addresses of virtual "
                "machines. To fix it, create a new API token with the key in the panel Proxmox "
                "hosts."
            )
            blocks.append(Text(text=text, status=WARNING))
        for g in state.guests:
            if chosen and (g.template or (g.kind, _state(g)) not in chosen):
                continue
            now = doing.get((host.id, g.vmid))
            itself = (hosts_too or {}).get(g.vmid)
            buttons: list[Button | str] = ["", "", ""] if now else _buttons(host, g, itself)
            setup = state.setups.get(g.vmid)
            keys.append(f"{g.vmid}{ON}{name}")
            rows.append(
                [
                    g.vmid,
                    _state_mark(g, now),
                    g.name or str(g.vmid),
                    KINDS[g.kind],
                    name,
                    _uptime(g.uptime) if g.running else None,
                    _cpus(setup, g),
                    _ram(g.maxmem),
                    _iso(host, state, g),
                    _agent(setup, g),
                    _boot(setup, g),
                    ", ".join(setup.addresses) if setup else None,
                    None if g.template else _details(itself) if itself else _add_host(host, g),
                    ", ".join(f"{bridge}{vlans}" for bridge, vlans in _bridges(state, g).items()),
                    g.tags.replace(";", ", "),
                    _edit_boot(host, setup, g),
                    _console(host, g),
                    *buttons,
                ]
            )
    pull_the_plug = "Stop the selected ones at once, as if you pull the plug? They can lose data."
    table = Table(
        columns=[
            *("ID", "State", "Name", "Type", "Host", "Uptime", "CPUs", "RAM", "ISO", "Agent"),
            *("Start at boot", "IP address", "Majakka host", "Network", "Tags"),
            *("", "", "", "", ""),
        ],
        hidden=_hidden("CPUs", "Network", "Tags"),
        fixed=[
            *("ID", "State", "Name", "Type", "Uptime", "CPUs", "RAM", "ISO", "Agent"),
            "Start at boot",
        ],
        rows=rows,
        keys=keys,
        search=True,
        page_size=PAGE,
        empty="None of these now. Click the chosen part of the ring again to see all."
        if chosen
        else "No virtual machines or containers to show.",
        select=[
            Button(action="start", label="Start", confirm="Start the selected ones?"),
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
    return PanelContent(blocks=[*blocks, table], reload_seconds=2 if busy else None)


def choose_image(g: Guest, found: Sequence[Image]) -> Question:
    """Which ISO image to put in the CD drive of a virtual machine."""
    choices = [
        Choice(
            value=i.volid,
            label=i.name,
            hint=" · ".join([i.storage, *([_whole_gb(i.size, least=1)] if i.size else [])]),
        )
        for i in found[:MAX_IMAGES]
    ]
    return Question(text=f"Put an ISO image in the CD drive of {_what(g)}?", choices=choices)


# ------------------------------------------------------------------ start at boot
def host_settings(host: Host, now: HostSettings, web: str) -> DrawerContent:
    """What is set for one host, in its Host details. ``web``: the usual address."""
    native = {"consoles": "native"}
    fields = [
        InputField(
            name="consoles",
            label="Open consoles",
            type=FieldType.SELECT,
            choices={
                "majakka": "In Majakka, with its API token",
                "native": "In Proxmox VE, with the user's own account",
            },
            default="native" if now.native else "majakka",
            help="In Proxmox VE, users sign in with single sign-on, and what they may do and the "
            "log there are about their own account. Their browser has to reach Proxmox VE.",
        ),
        InputField(
            name="realm",
            label="Realm with OpenID Connect",
            default=now.realm,
            max_length=32,
            when=native,
            help="As it is called in Proxmox VE, under Datacenter, Permissions, Realms. Empty: "
            "the only one there is.",
        ),
        InputField(
            name="web",
            label="Address of the web interface",
            default=now.web,
            placeholder=web,
            max_length=200,
            when=native,
            help="Of this host itself, and exactly as the identity provider has it as the "
            f"redirect URI for Proxmox VE. Empty: {web}.",
        ),
    ]
    return DrawerContent(
        name=host.name,
        columns=[[DrawerGroup(title="Consoles", parts=[Fields(fields=fields)])]],
        save=Button(action="host_settings", label="Save", params={"host": host.id}),
    )


def edit_guest(host: Host, g: Guest, setup: Setup) -> DrawerContent:
    """The drawer for one guest."""
    boot = setup.boot

    def number(name: str, label: str, value: int | None, help: str) -> InputField:
        return InputField(
            name=name,
            label=label,
            type=FieldType.NUMBER,
            default=value if value is None or value <= MAX_BOOT else None,
            min=0,
            max=MAX_BOOT,
            help=help,
        )

    fields = [
        InputField(
            name="on",
            label="Start at boot",
            type=FieldType.BOOL,
            default=boot.on,
            help=f"Start it when {host.name} starts.",
        ),
        number(
            "order",
            "Order",
            boot.order,
            "The lowest starts first, and shuts down last. Empty: after all that have one.",
        ),
        number(
            "up",
            "Startup delay in seconds",
            boot.up,
            "How long to wait after starting it, before the next one starts. Empty: 3 for a "
            "virtual machine, and none for a container.",
        ),
        number(
            "down",
            "Shutdown timeout in seconds",
            boot.down,
            "How long it gets to shut down when the host does. Empty: what Proxmox VE uses.",
        ),
    ]
    groups = [DrawerGroup(title="Start at boot", parts=[Fields(fields=fields)])]
    if g.kind == "qemu" and (setup.can_share or setup.clipboard):
        clipboard = InputField(
            name="clipboard",
            label="Share the clipboard with the console",
            type=FieldType.BOOL,
            default=setup.clipboard,
            help="To copy and paste both ways. The virtual machine needs the SPICE guest tools, "
            "such as the package spice-vdagent, and a restart by Proxmox VE after a change here. "
            "It replaces the clipboard of SPICE viewers.",
        )
        groups.append(DrawerGroup(title="Console", parts=[Fields(fields=[clipboard])]))
    return DrawerContent(
        name=_what(g),
        columns=[groups],
        save=Button(
            action="boot",
            label="Save",
            primary=True,
            params={"host": host.id, "guest": str(g.vmid)},
        ),
    )


def boot_order(state: NodeState) -> list[tuple[Guest, Boot]]:
    """The guests that start with the host, in the order in which Proxmox VE starts them."""
    found = [
        (g, setup.boot)
        for g in state.guests
        if not g.template and (setup := state.setups.get(g.vmid)) and setup.boot.on
    ]
    return sorted(found, key=lambda x: (x[1].order is None, x[1].order or 0, x[0].vmid))


def boot_sequence(host: Host, state: NodeState | None) -> PanelContent:
    """What starts after what when the host boots, from top to bottom."""
    if state is None:
        return PanelContent(blocks=[Text(text="Nothing read yet.")])
    blocks: list[Block] = []
    unknown = [
        _what(g) for g in state.guests if not g.template and state.setups.get(g.vmid) is None
    ]
    if unknown:
        text = f"Not known, as their configuration could not be read: {', '.join(unknown)}."
        blocks.append(Text(text=text, status=WARNING))
    order = boot_order(state)
    if not order:
        text = "No virtual machine or container is set to start at boot."
        return PanelContent(blocks=[*blocks, Text(text=text)])
    nodes = [Node(id="host", label=f"{host.name} boots")]
    for number, guests in groupby(order[:MAX_BOOT], key=lambda x: x[1].order):
        lines = [
            NodeLine(
                label=_what(g) + (f" · then wait {boot.up} s" if boot.up else ""),
                status=OK if g.running else CRITICAL,
            )
            for g, boot in guests
        ]
        label = "No order" if number is None else f"Order {number}"
        nodes.append(Node(id=label, label=label, lines=lines))
    edges = [Edge(source=a.id, target=b.id) for a, b in pairwise(nodes)]
    title = (
        "Proxmox VE starts everything in one box together, apart from the waits shown, and goes on "
        "to the next box once all of it has started. The marks show what is running now."
    )
    blocks.append(Diagram(title=title, vertical=True, nodes=nodes, edges=edges))
    if (more := len(order) - MAX_BOOT) > 0:
        blocks.append(Text(text=f"And {more} more after these."))
    return PanelContent(blocks=blocks)


# ------------------------------------------------------------------ storage and networking
def _usage(s: Storage) -> Cell | None:
    if not s.active or not s.total:
        return None
    full = min(s.used / s.total, 1)
    status = CRITICAL if 100 * full >= FULL else WARNING if 100 * full >= ALMOST_FULL else OK
    return Cell(text=_percent(full), status=status, meter=full)


def _whole_gb(size: int, least: int = 0) -> str:
    """Such as "732 GB". ``least``: 1 for something that is never 0 GB, such as a file."""
    return f"{max(least, int((Decimal(size) / GB).quantize(Decimal(1), ROUND_HALF_UP)))} GB"


def _storage_status(s: Storage) -> Cell | str:
    if not s.enabled:
        return "disabled"
    return Cell(text="active", status=OK) if s.active else Cell(text="not active", status=CRITICAL)


def storage(state: NodeState | None) -> PanelContent:
    rows = [
        [
            s.storage,
            s.type,
            _storage_status(s),
            _usage(s),
            _whole_gb(s.used) if s.active else None,
            _whole_gb(s.total) if s.active else None,
            ", ".join(sorted(filter(None, s.content.split(",")))),
            "yes" if s.shared else "no",
        ]
        for s in (state.storages if state else [])
    ]
    columns = [
        *("Storage", "Type", "Status", "In use", "Used", "Size"),
        *("Content", "Shared"),
    ]
    empty = "No storage to show."
    hidden = ["Type", "Status", "Shared"]
    fixed = ["Storage", "Type", "Status", "In use", "Used", "Size", "Shared"]
    table = Table(columns=columns, hidden=hidden, fixed=fixed, rows=rows, empty=empty)
    return PanelContent(blocks=[table])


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


def networks(state: NodeState | None, view: Mapping[str, str]) -> PanelContent:
    """The interfaces that fit all buttons that are on. At first, that is only Active."""
    active, with_ip, assigned = (
        view.get(name, usual) == "true"
        for name, usual in (("active", "true"), ("ip", "false"), ("assigned", "false"))
    )
    rows = []
    blocks: list[Block] = []
    if state and state.hides_bridges:
        text = (
            "Proxmox VE leaves out the bridges, because the API token lacks the privilege "
            "SDN.Audit. To fix it, create a new API token with the key in the panel Proxmox hosts."
        )
        blocks.append(Text(text=text, status=WARNING))
    users = _users(state) if state else {}
    for i in state.interfaces if state else []:
        addresses = ", ".join(filter(None, (i.cidr or i.address, i.cidr6)))
        used_by = ", ".join(users.get(i.iface, []))
        if (active and not i.active) or (with_ip and not addresses) or (assigned and not used_by):
            continue
        rows.append(
            [
                i.iface,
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
        columns=["Interface", "Type", "Status", "VMs/LXCs", *extra],
        hidden=extra,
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
