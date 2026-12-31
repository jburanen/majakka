"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import urlencode

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Block,
    Button,
    Cell,
    Chart,
    ChartColor,
    DrawerContent,
    DrawerGroup,
    DrawerPart,
    Fields,
    FieldType,
    Filters,
    InputField,
    PanelContent,
    Series,
    Table,
    Text,
    utc_text,
)

from .checks import Check
from .server import (
    MAX_TTL,
    MAX_VALUE,
    TYPES,
    Entry,
    ServerState,
    Zone,
    entry_id,
    identity,
    is_system_entry,
    is_system_zone,
)

OK, WARNING, CRITICAL = HealthStatus.OK, HealthStatus.WARNING, HealthStatus.CRITICAL
UNKNOWN = HealthStatus.UNKNOWN
LONG = 80  # characters: a longer value, such as a key in a TXT entry, takes more than one line
PAGE = 50  # rows
REPLICATION = {
    "domain": "All DNS servers of the domain",
    "forest": "All DNS servers of the forest",
}
# By the scope that Windows gives: for the table, and in a sentence.
REPLICATED = {
    "Domain": ("Domain", "the domain"),
    "Forest": ("Forest", "the forest"),
    "Legacy": ("Domain controllers", "the domain controllers"),
    "Custom": ("Custom partition", "a custom partition"),
}
KINDS = {"forward": "Forward", "reverse": "Reverse", "forwarder": "Forwarder"}
# As Windows calls the choices of REPLICATION and UPDATES.
SCOPES = {"domain": "Domain", "forest": "Forest"}
ALLOWED = {"none": "None", "secure": "Secure", "any": "NonsecureAndSecure"}
UPDATES = {
    "none": "None",
    "secure": "Only secure ones",
    "any": "Nonsecure and Secure",
}
VALUE_HELP = (
    "A, AAAA: an address. CNAME, NS, PTR: a name. MX: 10 mail.example.lan. "
    "SRV: priority, weight, port and server, such as 0 100 389 dc1.example.lan."
)
PING_LABEL = "Ping it (only A)"
# What a value looks like, for the box where it is entered.
EXAMPLES = {
    "A": "192.0.2.10",
    "AAAA": "2001:db8::10",
    "CNAME": "web.example.lan.",
    "MX": "10 mail.example.lan.",
    "NS": "ns1.example.lan.",
    "PTR": "web.example.lan.",
    "SRV": "priority weight port server",
    "TXT": "Any text",
}
NAME_HELP = "Empty or @ is the zone itself."
HIDDEN = "You can show them in the settings of the plugin."
Row = list[Cell | Button | str | int | None]


@dataclass(frozen=True)
class Server:
    """A host, and what is known about it."""

    host: Host
    name: str  # unique
    state: ServerState | None
    problem: str  # why it could not be read
    failed: str  # why the last change did not work
    hide_system: bool  # a setting of the plugin

    @property
    def zones(self) -> list[Zone]:
        """Those to show."""
        found = self.state.zones if self.state else []
        return [z for z in found if not (self.hide_system and is_system_zone(z))]

    def entries(self, z: Zone) -> list[Entry]:
        """Those to show."""
        return [e for e in z.entries if not (self.hide_system and is_system_entry(e))]


@dataclass(frozen=True)
class Pings:
    """What the settings and the last pings say."""

    enabled: bool  # for the whole plugin
    zone_on: Callable[[Host, Zone], bool]
    entry_on: Callable[[Host, Zone, Entry], bool]  # its own choice, whatever that of the zone
    address: Callable[[Host, Zone, Entry], str | None]  # None: there is nothing to ping
    check: Callable[[str], Check]


def labels(hosts: Iterable[Host]) -> dict[str, Host]:
    """The hosts by name, or by id if another one has the same name."""
    hosts = list(hosts)
    names = Counter(h.name for h in hosts)
    return {h.name if names[h.name] == 1 and h.name.isprintable() else h.id: h for h in hosts}


def identity_of(zone: Zone, e: Entry) -> tuple[str, str, str, str]:
    return identity(zone.name, e.name, e.type, e.value)


def id_of(zone: Zone, e: Entry) -> str:
    return entry_id(identity_of(zone, e))


def zone_link(host: Host, zone: str) -> str:
    return "/plugins/msft_dns/pages/zone?" + urlencode({"host": host.id, "zone": zone})


def count(number: int, one: str, more: str) -> str:
    return f"{number} {one if number == 1 else more}"


def message(text: str, status: HealthStatus | None = None) -> PanelContent:
    return PanelContent(blocks=[Text(text=text, status=status)])


NO_HOSTS = (
    "No DNS servers yet. On the Hosts page, add a Windows host that is a DNS server, and choose "
    "this plugin on it or give it the plugin's tag."
)


def no_hosts() -> PanelContent:
    return message(NO_HOSTS)


def _problems(servers: Sequence[Server]) -> list[Block]:
    blocks: list[Block] = []
    for s in servers:
        if s.problem:
            older = " What is shown here is older." if s.state else ""
            blocks.append(Text(text=f"{s.name}: {s.problem}{older}", status=CRITICAL))
        if s.failed:
            blocks.append(Text(text=f"{s.name}: {s.failed}", status=CRITICAL))
    return blocks


# ------------------------------------------------------------------ the main page
def _choice(s: Server, chosen: Server | None) -> Cell:
    """Its name, which makes the other panels of the page about it."""
    note = "" if s.state else "(not read yet)"
    here = chosen is not None and s.host.id == chosen.host.id
    return Cell(text=s.name, note=note, filter="host", value=s.host.id, chosen=here)


def _refresh(s: Server) -> Button:
    return Button(
        action="list",
        label="Refresh",
        icon="refresh",
        params={"host": s.host.id},
        last=s.state.read_at if s.state else None,
    )


def servers(found: Sequence[Server], chosen: Server, busy: bool) -> PanelContent:
    rows: list[Row] = []
    for s in found:
        known: Row = [None, None]
        if s.state:
            known = [len(s.zones), sum(len(s.entries(z)) for z in s.zones)]
        rows.append([_choice(s, chosen), *known, _refresh(s)])
    table = Table(columns=["Server", "Zones", "Entries", ""], fixed=["Zones", "Entries"], rows=rows)
    return PanelContent(blocks=[*_problems(found), table], reload_seconds=2 if busy else None)


def zone_servers(
    found: Sequence[tuple[Server, Zone]], chosen: Server | None, busy: bool
) -> PanelContent:
    """Those that have the zone of the page."""
    rows: list[Row] = [
        [_choice(s, chosen), z.kind, len(s.entries(z)), _refresh(s)] for s, z in found
    ]
    table = Table(
        columns=["Server", "Type", "Entries", ""],
        fixed=["Type", "Entries"],
        rows=rows,
        empty="No server has this zone.",
    )
    blocks = [*_problems([s for s, _ in found]), table]
    return PanelContent(blocks=blocks, reload_seconds=2 if busy else None)


def _replicated(z: Zone) -> tuple[str, str] | None:
    """Where to, for the table and in a sentence. None: it is only on this server."""
    if not z.integrated:
        return None
    return REPLICATED.get(z.scope, ("Active Directory", "Active Directory"))


def _kind(z: Zone) -> str:
    """One of KINDS."""
    return "forwarder" if z.kind == "Forwarder" else "reverse" if z.reverse else "forward"


# ------------------------------------------------------------------ rings of the chosen server
def _ring(
    s: Server, counts: Iterable[tuple[str, int, ChartColor | None]], what: str, busy: bool
) -> PanelContent:
    title = f"{what} on {s.name}"
    parts = [c for c in counts if c[1]]
    if not parts:
        text = "Nothing to show." if s.state else "This server was not read yet."
        return PanelContent(title=title, blocks=[Text(text=text, hint=True)])
    chart = Chart(
        kind="ring",
        title="",
        labels=[label for label, _, _ in parts],
        series=[Series(name=what, values=[n for _, n, _ in parts])],
        colors=[c for _, _, c in parts if c],
    )
    return PanelContent(title=title, blocks=[chart], reload_seconds=2 if busy else None)


def _largest(counts: Counter[str]) -> list[tuple[str, int, ChartColor | None]]:
    ordered = sorted(counts.items(), key=lambda c: (-c[1], c[0].casefold()))
    return [(label, n, None) for label, n in ordered]


def ping_ring(s: Server, pings: Pings, busy: bool) -> PanelContent:
    """Of the A entries that are pinged."""
    if not pings.enabled:
        text = "Pings are off in the settings of the plugin."
        return PanelContent(title=f"Ping results on {s.name}", blocks=[Text(text=text, hint=True)])
    states = Counter(state for z in s.zones for state in _replies(s, z, pings))
    parts: list[tuple[str, int, ChartColor | None]] = [
        ("Answers", states[True], "green"),
        ("No answer", states[False], "red"),
        ("Unknown", states[None], "grey"),
    ]
    return _ring(s, parts, "Ping results", busy)


def types_ring(s: Server, busy: bool) -> PanelContent:
    found = Counter(e.type for z in s.zones for e in s.entries(z))
    return _ring(s, _largest(found), "Entries by type", busy)


def zones_ring(s: Server, kind: str, busy: bool) -> PanelContent:
    """``kind``: "forward" or "reverse", which zones it is about."""
    found = Counter({z.name: len(s.entries(z)) for z in s.zones if _kind(z) == kind})
    return _ring(s, _largest(found), f"Entries per {kind} zone", busy)


def _power(on: bool, what: str, params: dict[str, str], unavailable: str = "") -> Button:
    """Turns pings on or off. ``unavailable``: why that is not possible."""
    if unavailable:
        return Button(action="ping_on", label=unavailable, icon="power", on=False, disabled=True)
    return Button(
        action="ping_off" if on else "ping_on",
        label=f"Don't ping {what}" if on else f"Ping {what}",
        icon="power",
        on=on,
        params=params,
    )


def _replies(s: Server, z: Zone, pings: Pings) -> list[bool | None]:
    """Whether each of its entries that are pinged answers. None: not known."""
    if not z.pingable or not pings.zone_on(s.host, z):
        return []
    replies = [
        pings.check(address).reply
        for e in s.entries(z)
        if pings.entry_on(s.host, z, e) and (address := pings.address(s.host, z, e))
    ]
    return [r.ok if r else None for r in replies]


def _answers(s: Server, z: Zone, pings: Pings) -> Cell | str | None:
    """How many of the entries that are pinged answer."""
    if not z.pingable:
        return None
    if not pings.zone_on(s.host, z):
        return "off"
    states = _replies(s, z, pings)
    if not states:
        return None
    status = WARNING if False in states else UNKNOWN if None in states else OK
    return Cell(text=f"{states.count(True)} of {len(states)}", status=status)


# What deleting a zone in Active Directory leads to.
SYNCED = "Active Directory will sync the deletion to the other DNS servers that have this zone."


def _zone_warning(z: Zone, server: str) -> str:
    text = f"Delete the zone {z.name} from {server}"
    if z.entries:
        text += f", with {count(len(z.entries), 'entry', 'entries')}"
    text += "?"
    if z.integrated:
        text += f" {SYNCED}"
    if z.integrated and z.kind == "Primary":
        text += " If a domain uses this zone, its computers can no longer find that domain."
    return f"{text} Majakka cannot undo this."


def _zone_type(z: Zone) -> str:
    return f"{z.kind}, reverse" if z.reverse else z.kind


def zones(s: Server, pings: Pings, busy: bool, kinds: set[str]) -> PanelContent:
    """``kinds``: the ones of KINDS to show, or none for all."""
    rows: list[Row] = []
    keys: list[str] = []  # the names of the zones, for the favorites of users
    for z in sorted(s.zones, key=lambda z: (_zone_type(z), z.name.casefold())):
        if kinds and _kind(z) not in kinds:
            continue
        keys.append(z.name)
        here = {"host": s.host.id, "zone": z.name}
        replicated = _replicated(z)
        row: Row = [len(s.entries(z)), Cell(text=z.name, href=zone_link(s.host, z.name))]
        if pings.enabled:
            reason = "" if z.pingable else "It has no A entries to ping"
            on = pings.zone_on(s.host, z)
            row += [_power(on, z.name, here, reason), _answers(s, z, pings)]
        row += [
            _zone_type(z),
            replicated[0] if replicated else None,
            z.updates.replace("And", " and "),  # NonsecureAndSecure
            Button(drawer="zone", label=f"Edit {z.name}", icon="pencil", params=here),
        ]
        rows.append(row)
    ping = ["Ping", "Status"] if pings.enabled else []
    empty = "No zones to show." if s.state else "This server was not read yet."
    table = Table(
        columns=["Entries", "Zone", *ping, "Type", "Replicated to", "Dynamic updates", ""],
        fixed=["Entries", "Zone", *ping, "Type"],
        rows=rows,
        keys=keys,
        favorites=True,
        search=True,
        page_size=PAGE,
        empty="No zones of this kind." if kinds and s.zones else empty,
    )
    buttons = [
        InputField(name=k, label=label, type=FieldType.BOOL, default=k in kinds)
        for k, label in KINDS.items()
    ]
    blocks = [*_problems([s]), Filters(fields=buttons, buttons=True), table]
    if s.state and (hidden := len(s.state.zones) - len(s.zones)):
        text = f"{count(hidden, 'system zone is', 'system zones are')} hidden. {HIDDEN}"
        blocks.append(Text(text=text))
    title = f"Zones on {s.name}"
    return PanelContent(title=title, blocks=blocks, reload_seconds=2 if busy else None)


def _select(name: str, label: str, choices: dict[str, str], default: str, help: str = "") -> Fields:
    field = InputField(
        name=name, label=label, type=FieldType.SELECT, choices=choices, default=default, help=help
    )
    return Fields(fields=[field])


UPDATES_HELP = "Whether machines may register their own entries."


def add_zone(s: Server, servers: Sequence[Server]) -> DrawerContent:
    """``s``: the server that is chosen on the page."""
    name = InputField(
        name="domain",
        label="Zone",
        required=True,
        placeholder="example.lan",
        help="For a reverse zone, enter the network, such as 192.0.2.0/24.",
        max_length=253,
    )
    choices = {x.host.id: x.name for x in servers}
    return DrawerContent(
        columns=[
            [
                DrawerGroup(
                    title="Zone",
                    parts=[Fields(fields=[name]), _select("host", "Server", choices, s.host.id)],
                ),
                DrawerGroup(
                    title="Active Directory",
                    parts=[
                        _select("storage", "Replicated to", REPLICATION, "domain"),
                        _select("updates", "Dynamic updates", UPDATES, "none", help=UPDATES_HELP),
                    ],
                ),
            ]
        ],
        save=Button(action="add_zone", label="Add zone"),
    )


def zone(s: Server, z: Zone, pings: Pings) -> DrawerContent:
    """The drawer to change a zone."""
    here = {"host": s.host.id, "zone": z.name}
    replicated = _replicated(z)
    facts: list[DrawerPart] = [
        Text(label="Server", text=s.name),
        Text(label="Type", text=_zone_type(z)),
        Text(label="Entries", text=str(len(s.entries(z)))),
    ]
    first = [DrawerGroup(title="Zone", parts=facts)]
    changes = z.editable
    if pings.enabled and z.pingable:
        ping = InputField(
            name="ping",
            label="Ping its A entries",
            type=FieldType.SELECT,
            choices={"yes": "Ping", "no": "Don't ping"},
            default="yes" if pings.zone_on(s.host, z) else "no",
            buttons=True,
            help="Single entries can still be left out.",
        )
        first.append(DrawerGroup(title="Ping", parts=[Fields(fields=[ping])]))
        changes = True
    where = replicated[0] if replicated else "Only on this server"
    parts: list[DrawerPart] = []
    if z.editable:
        if z.integrated:
            scope = next((k for k, v in SCOPES.items() if v == z.scope), "")
            choices = REPLICATION if scope else {"": where} | REPLICATION
            parts.append(_select("storage", "Replicated to", choices, scope))
        else:
            parts.append(Text(label="Replicated to", text=where))
        update = next((k for k, v in ALLOWED.items() if v == z.updates), "")
        allowed = {k: v for k, v in UPDATES.items() if z.integrated or k != "secure"}
        choices = allowed if update in allowed else {"": z.updates or "Unknown"} | allowed
        now = update if update in allowed else ""
        parts.append(_select("updates", "Dynamic updates", choices, now, help=UPDATES_HELP))
    else:
        parts += [
            Text(label="Replicated to", text=where),
            Text(text="Change the rest of this zone on its primary server.", hint=True),
        ]
    return DrawerContent(
        name=z.name,
        subtitle=f"{z.kind} zone on {s.name}",
        columns=[first, [DrawerGroup(title="Active Directory", parts=parts)]],
        save=Button(action="edit_zone", label="Save", params=here) if changes else None,
        delete=Button(
            action="remove_zone",
            label="Delete zone",
            danger=True,
            confirm=_zone_warning(z, s.name),
            params=here,
        ),
    )


# ------------------------------------------------------------------ the page of a zone
def _entry_power(
    what: str, params: dict[str, str], address: str, check: Check
) -> tuple[Button, str]:
    """For an entry that is pinged: the button in the colour of the last ping, and when it last
    answered if it does not now."""
    reply, last = check.reply, ""
    if reply is None:
        status, note = UNKNOWN, "waiting for the first ping"
    elif reply.ok is None:
        status, note = UNKNOWN, reply.message
    elif reply.ok:
        status, note = OK, f"answers in {reply.latency_ms} ms"
    else:
        status, note = WARNING, f"does not answer ({reply.message})"
        last = utc_text(check.last) if check.last else "never"
    look = {"status": status, "note": f"{address}: {note}".removesuffix(".")}
    return _power(True, what, params).model_copy(update=look), last


def entry_key(zone: Zone, e: Entry) -> str:
    """What a user sees when asked about the ones they selected."""
    text = f"{e.name} {e.type} {e.value}"
    return text if text.isprintable() else id_of(zone, e)


def _heading(s: Server, z: Zone, pings: Pings) -> list[Block]:
    replicated = _replicated(z)
    text = f"{z.kind} zone on {s.name}{f', replicated to {replicated[1]}' if replicated else ''}."
    if not z.has_entries:
        text += " Its entries are on another server."
    elif not z.editable:
        text += " It is read-only here: change its entries on the primary server."
    if pings.enabled and z.pingable and not pings.zone_on(s.host, z):
        text += " Its entries are not pinged."
    if hidden := len(z.entries) - len(s.entries(z)):
        text += f" {count(hidden, 'system entry is', 'system entries are')} hidden. {HIDDEN}"
    blocks: list[Block] = [Text(text=text)]
    if z.problem:
        blocks.append(Text(text=f"Its entries could not be read: {z.problem}", status=CRITICAL))
    return blocks


def _entry_buttons(here: dict[str, str], z: Zone, e: Entry) -> Row:
    """Those for its row, in two columns."""
    params = {**here, "entry": id_of(z, e)}
    what = f"{e.name} {e.type}"
    edit = Button(drawer="entry", label=f"Edit {what}", icon="pencil", params=params)
    remove = Button(
        action="remove_entries",
        label=f"Remove {what}",
        icon="delete",
        danger=True,
        confirm=f"Remove {what} {e.value[:200]} from {z.name}?",
        params=params,
    )
    return [
        edit if z.editable and e.editable else "",
        remove if z.editable and e.removable else "",
    ]


def entries(s: Server, z: Zone, pings: Pings, busy: bool) -> PanelContent:
    here = {"host": s.host.id, "zone": z.name}
    zone_on = pings.zone_on(s.host, z)
    can_ping = pings.enabled and z.pingable
    shown = sorted(s.entries(z), key=lambda e: e.name.casefold())
    rows: list[Row] = []
    for e in shown:
        row: Row = [e.type, e.name, e.value]
        address = pings.address(s.host, z, e)
        on = zone_on and pings.entry_on(s.host, z, e)
        if pings.enabled:
            reason = "" if zone_on else "Pings are off for this zone"
            if e.type != "A":
                reason = "Only A entries can be pinged"
            elif address is None:
                reason = "This address cannot be pinged"
            params = {**here, "entry": id_of(z, e)}
            what, last = f"{e.name} {e.type}", ""
            if on and address and not reason:
                power, last = _entry_power(what, params, address, pings.check(address))
            else:
                power = _power(on, what, params, reason)
            row += [power, last] if can_ping else [power]
        rows.append([*row, e.ttl, "yes" if e.dynamic else "no", *_entry_buttons(here, z, e)])
    ping_columns = ["Ping"] if pings.enabled else []
    if can_ping:
        ping_columns.append("Last reply")
    select = []
    if can_ping and zone_on:
        select += [
            Button(action="ping_on", label="Ping the selected", icon="power", on=True, params=here),
            Button(
                action="ping_off",
                label="Don't ping the selected",
                icon="power",
                on=False,
                params=here,
            ),
        ]
    if z.editable:
        select.append(
            Button(
                action="remove_entries",
                label="Remove",
                danger=True,
                confirm=f"Remove these entries from {z.name}?",
                params=here,
            )
        )
    # One column has to take the rest of the panel: Last reply, or TTL without it.
    fixed = ["Type", "Name", *ping_columns[:1], *(["TTL", "Dynamic"] if can_ping else [])]
    if all(len(e.value) <= LONG for e in shown):
        fixed.append("Value")
    table = Table(
        columns=["Type", "Name", "Value", *ping_columns, "TTL", "Dynamic", "", ""],
        hidden=["Dynamic"],
        fixed=fixed,
        rows=rows,
        keys=[entry_key(z, e) for e in shown],
        search=True,
        page_size=PAGE,
        select=select,
        empty="No entries to show.",
    )
    blocks: list[Block] = [*_problems([s]), *_heading(s, z, pings)]
    return PanelContent(
        title=f"Entries on {s.name}",
        blocks=[*blocks, table],
        reload_seconds=2 if busy else None,
    )


def _entry_fields(e: Entry | None, ping: bool | None) -> list[InputField]:
    """``e``: None for a new one. ``ping``: whether it is pinged, or None to leave that out."""
    fields = [
        InputField(
            name="hostname",
            label="Name",
            default=e.name if e else None,
            placeholder="@",
            help=NAME_HELP,
            max_length=253,
        ),
        InputField(
            name="value",
            label="Value",
            required=True,
            default=e.value if e else None,
            max_length=MAX_VALUE,
            placeholder=EXAMPLES.get(e.type, "") if e else "",
            placeholders={} if e else {"type": EXAMPLES},
        ),
        InputField(
            name="ttl",
            label="TTL (seconds)",
            type=FieldType.NUMBER,
            default=e.ttl if e else None,
            min=0,
            max=MAX_TTL,
            required=e is not None,
            help="" if e else "Empty: that of the zone.",
        ),
    ]
    if e is None:
        choices = {t: t for t in TYPES}
        kind = InputField(
            name="type",
            label="Type",
            type=FieldType.SELECT,
            choices=choices,
            default="A",
            narrow=True,
        )
        fields.insert(1, kind)
    if ping is not None:
        fields.append(
            InputField(
                name="ping",
                label="Ping it",
                type=FieldType.BOOL,
                default=ping,
                when={} if e else {"type": "A"},
            )
        )
    return fields


def add_entry(s: Server, z: Zone, pings: Pings) -> DrawerContent:
    if not z.editable:
        raise ValueError(f"Entries cannot be added to {z.name} on {s.name}.")
    can_ping = pings.enabled and z.pingable and pings.zone_on(s.host, z)
    fields = _entry_fields(None, True if can_ping else None)
    hidden = f"Types other than A and PTR are hidden once they are added. {HIDDEN}"
    group = DrawerGroup(
        title="Entry", hint=hidden if s.hide_system else "", parts=[Fields(fields=fields)]
    )
    params = {"host": s.host.id, "zone": z.name}
    return DrawerContent(
        subtitle=f"To {z.name} on {s.name}",
        columns=[[group]],
        save=Button(action="add_entry", label="Add entry", params=params),
    )


def entry(s: Server, z: Zone, e: Entry, pings: Pings) -> DrawerContent:
    """The drawer to change an entry."""
    params = {"host": s.host.id, "zone": z.name, "entry": id_of(z, e)}
    parts: list[DrawerPart] = [Text(label="Type", text=e.type)]
    changes = z.editable and e.editable
    if changes:
        if e.dynamic:
            text = "The machine registers this entry by itself, and may change it back."
            parts.append(Text(text=text, status=WARNING))
        can_ping = pings.enabled and pings.address(s.host, z, e) is not None
        ping = pings.entry_on(s.host, z, e) if can_ping else None
        parts.append(Fields(fields=_entry_fields(e, ping)))
    else:
        parts += [
            Text(label="Value", text=e.value),
            Text(text="Majakka cannot change this entry.", hint=True),
        ]
    remove = Button(
        action="remove_entries",
        label="Remove entry",
        danger=True,
        confirm=f"Remove {e.name} {e.type} {e.value[:200]} from {z.name}?",
        params=params,
    )
    return DrawerContent(
        name=e.name,
        subtitle=f"In {z.name} on {s.name}",
        columns=[[DrawerGroup(title="Entry", parts=parts)]],
        save=Button(action="edit_entry", label="Save", params=params) if changes else None,
        delete=remove if z.editable and e.removable else None,
    )
