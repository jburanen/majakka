"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Block,
    Button,
    Buttons,
    Cell,
    DrawerContent,
    DrawerGroup,
    Fields,
    FieldType,
    Filters,
    InputField,
    PanelContent,
    Table,
    Text,
    utc_text,
)

from .checks import Check
from .server import (
    MAX_TEXT,
    Address,
    Scope,
    ServerState,
    exclusions_text,
    lease_text,
    number,
)

OK, WARNING, CRITICAL = HealthStatus.OK, HealthStatus.WARNING, HealthStatus.CRITICAL
UNKNOWN = HealthStatus.UNKNOWN
PAGE = 50  # rows
ALMOST_FULL, FULL = 80, 90  # percent: orange, and red
KINDS = {"reservations": "Reservations", "leases": "Leases"}
LEASE_HELP = "Such as 8d, 12h or 1d 12h, or unlimited."
EXCLUDED_HELP = "Parts of the range that are not given out, with commas in between."
CLIENT_HELP = "The MAC address, or another ID that the device sends."
Row = list[Cell | Button | str | int | datetime | None]


@dataclass(frozen=True)
class Server:
    """A host, and what is known about it."""

    host: Host
    name: str  # unique
    state: ServerState | None
    problem: str  # why it could not be read
    failed: str  # why the last change did not work

    @property
    def scopes(self) -> list[Scope]:
        return self.state.scopes if self.state else []


@dataclass(frozen=True)
class Partner:
    """The other server of a scope that is in failover."""

    server: Server | None  # None: it is not among the hosts, or was not read yet
    differs: list[str]  # what is not the same there
    both: bool  # a setting: changes go to both servers

    @property
    def follows(self) -> Server | None:
        """The server that gets the same changes."""
        return self.server if self.both else None


@dataclass(frozen=True)
class Pings:
    """What the settings and the last pings say."""

    enabled: bool  # for the whole plugin
    scope_on: Callable[[Host, Scope], bool]
    address_on: Callable[[Host, Address], bool]  # its own choice, whatever that of the scope
    check: Callable[[str], Check]


def labels(hosts: Iterable[Host]) -> dict[str, Host]:
    """The hosts by name, or by id if another one has the same name."""
    hosts = list(hosts)
    names = Counter(h.name for h in hosts)
    return {h.name if names[h.name] == 1 and h.name.isprintable() else h.id: h for h in hosts}


def link(page: str, host: Host, scope: str, **more: str) -> str:
    query = urlencode({"host": host.id, "scope": scope, **more})
    return f"/plugins/msft_dhcp/pages/{page}?{query}"


def _where(s: Server, partner: Partner | None) -> str:
    """The servers that a change is made on."""
    other = partner.follows if partner else None
    return f"{s.name} and {other.name}" if other else s.name


def count(number: int, one: str, more: str) -> str:
    return f"{number} {one if number == 1 else more}"


def message(text: str, status: HealthStatus | None = None) -> PanelContent:
    return PanelContent(blocks=[Text(text=text, status=status)])


NO_HOSTS = (
    "No DHCP servers yet. On the Hosts page, add a Windows host that is a DHCP server, and "
    "choose this plugin on it or give it the plugin's tag."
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


def _usage(scope: Scope) -> Cell:
    used, size = scope.usage
    status = OK
    if used * 100 >= size * FULL:
        status = CRITICAL
    elif used * 100 >= size * ALMOST_FULL:
        status = WARNING
    full = min(used / size, 1) if size else 1
    return Cell(text=f"{used} of {size}", status=status, meter=full)


def cidr(scope: Scope) -> str:
    """Such as 192.0.2.0/24."""
    return str(scope.network)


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
            known = [len(s.scopes), sum(scope.usage[0] for scope in s.scopes)]
        rows.append([_choice(s, chosen), *known, _refresh(s)])
    table = Table(columns=["Server", "Scopes", "In use", ""], fixed=["Scopes", "In use"], rows=rows)
    return PanelContent(blocks=[*_problems(found), table], reload_seconds=2 if busy else None)


def scope_servers(
    found: Sequence[tuple[Server, Scope]], chosen: Server | None, busy: bool
) -> PanelContent:
    """Those that have the scope of the page."""
    rows: list[Row] = [
        [
            _choice(s, chosen),
            "yes" if scope.active else "no",
            _usage(scope),
            _refresh(s),
            Button(
                drawer="scope",
                label=f"Edit the scope on {s.name}",
                icon="pencil",
                params={"host": s.host.id, "scope": scope.id},
            ),
        ]
        for s, scope in found
    ]
    table = Table(
        columns=["Server", "Active", "In use", "", ""],
        fixed=["Active", "In use"],
        rows=rows,
        empty="No server has this scope.",
    )
    blocks = [*_problems([s for s, _ in found]), table]
    return PanelContent(blocks=blocks, reload_seconds=2 if busy else None)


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


def _active(s: Server, scope: Scope, params: dict[str, str], partner: Partner | None) -> Button:
    if not scope.active:
        text = f"Activate {scope.id}"
        return Button(action="enable_scope", label=text, icon="power", on=False, params=params)
    return Button(
        action="disable_scope",
        label=f"Deactivate {scope.id}",
        icon="power",
        on=True,
        confirm=f"Deactivate the scope {scope.id} on {_where(s, partner)}? It then gives out no "
        "addresses, and "
        "devices cannot renew theirs.",
        params=params,
    )


def _answers(s: Server, scope: Scope, pings: Pings) -> Cell | str | None:
    """How many of the addresses that are pinged answer."""
    if not pings.scope_on(s.host, scope):
        return "off"
    replies = [
        pings.check(a.address).reply
        for a in scope.addresses
        if a.active and pings.address_on(s.host, a)
    ]
    if not replies:
        return None
    states = [r.ok if r else None for r in replies]
    status = WARNING if False in states else UNKNOWN if None in states else OK
    return Cell(text=f"{states.count(True)} of {len(states)}", status=status)


def _partner_cell(scope: Scope, partner: Partner | None, busy: bool) -> Cell | str | None:
    if partner is None:
        return None
    name = partner.server.name if partner.server else scope.partner
    if partner.differs and not busy:
        return Cell(text=name, note="(differs)", status=WARNING)
    return name


def _inherits(s: Server, scope: Scope, key: str) -> Cell | str | None:
    """The option of the scope, or else that of the server, in grey."""
    if own := getattr(scope, key):
        return ", ".join(own)
    server = getattr(s.state.options, key) if s.state and s.state.options else []
    if not server:
        return None
    return Cell(text=", ".join(server), muted=True, tooltip=f"Inherited from {s.name}")


def scopes(
    s: Server, pings: Pings, busy: bool, partners: dict[str, Partner | None]
) -> PanelContent:
    """``partners``: by the id of the scope."""
    rows: list[Row] = []
    for scope in s.scopes:
        partner = partners[scope.id]
        here = {"host": s.host.id, "scope": scope.id}
        row: Row = [
            Cell(text=cidr(scope), href=link("scope", s.host, scope.id)),
            scope.name,
            _active(s, scope, here, partner),
            _usage(scope),
        ]
        if pings.enabled:
            on = pings.scope_on(s.host, scope)
            row += [_power(on, f"addresses in {scope.id}", here), _answers(s, scope, pings)]
        row += [
            f"{scope.first} - {scope.last}",
            _inherits(s, scope, "dns"),
            _inherits(s, scope, "router"),
            ", ".join(scope.search) or None,
            lease_text(scope.lease),
            _partner_cell(scope, partner, busy),
            scope.description or None,
            Button(drawer="scope", label=f"Edit {scope.id}", icon="pencil", params=here),
        ]
        rows.append(row)
    ping = ["Ping", "Status"] if pings.enabled else []
    fixed = ["Scope", "Name", "Active", "In use", *ping, "Range", "Lease"]
    table = Table(
        columns=[
            *("Scope", "Name", "Active", "In use", *ping, "Range"),
            *(
                "DNS servers",
                "Routers",
                "DNS search list",
                "Lease",
                "Failover with",
                "Description",
                "",
            ),
        ],
        hidden=["DNS search list", "Failover with"],
        fixed=fixed,
        rows=rows,
        search=True,
        page_size=PAGE,
        empty="No scopes to show." if s.state else "This server was not read yet.",
    )
    return PanelContent(
        title=f"Scopes on {s.name}",
        blocks=[*_problems([s]), table],
        reload_seconds=2 if busy else None,
    )


def _scope_groups(scope: Scope | None) -> list[list[DrawerGroup]]:
    """``scope``: None for a new one."""
    general = [
        InputField(
            name="name",
            label="Name",
            required=True,
            default=scope.name if scope else None,
            placeholder="Lab clients",
            max_length=MAX_TEXT,
        ),
        InputField(
            name="description",
            label="Description",
            default=scope.description if scope else None,
            max_length=MAX_TEXT,
        ),
    ]
    given = [
        InputField(
            name="first",
            label="First address",
            required=True,
            default=scope.first if scope else None,
            placeholder="192.0.2.100",
            max_length=15,
        ),
        InputField(
            name="last",
            label="Last address",
            required=True,
            default=scope.last if scope else None,
            placeholder="192.0.2.199",
            max_length=15,
        ),
        InputField(
            name="excluded",
            label="Excluded addresses",
            default=exclusions_text(scope.excluded) if scope else None,
            placeholder="192.0.2.120 - 192.0.2.129",
            help=EXCLUDED_HELP,
            max_length=5000,
        ),
        InputField(
            name="lease_time",
            label="Lease time",
            required=True,
            default=lease_text(scope.lease) if scope else "8d",
            help=LEASE_HELP,
            max_length=40,
        ),
    ]
    router = InputField(
        name="router",
        label="Router",
        default=", ".join(scope.router) if scope else None,
        placeholder="192.0.2.1",
        max_length=1000,
    )
    options = [router, *(_option_field(key, scope) for key, _ in _OPTIONS)]
    if scope is None:
        network = InputField(
            name="network",
            label="Network",
            required=True,
            placeholder="192.0.2.0/24",
            max_length=18,
        )
        active = InputField(name="active", label="Active", type=FieldType.BOOL, default=True)
        general = [network, *general, active]
    return [
        [
            DrawerGroup(title="Scope", parts=[Fields(fields=general)]),
            DrawerGroup(title="Addresses", parts=[Fields(fields=given)]),
        ],
        [DrawerGroup(title="Options", hint=OWN_HINT, parts=[Fields(fields=options)])],
    ]


OWN_HINT = "What the scope gives out itself. If one is empty, that of the server options applies."


def _option_field(key: str, scope: Scope | None) -> InputField:
    own = _option_text(getattr(scope, key)) if scope else None
    if key == "dns":
        return InputField(
            name="dns",
            label="DNS servers",
            default=own,
            placeholder="192.0.2.53, 192.0.2.54",
            max_length=1000,
        )
    if key == "domain":
        return InputField(
            name="domain",
            label="DNS domain",
            default=own,
            placeholder="example.lan",
            max_length=253,
        )
    return InputField(
        name="search",
        label="DNS search list",
        default=own,
        placeholder="example.lan, lab.example.lan",
        help="The domains that devices add to a name they look up, as option 119. Windows does "
        "not use it. Majakka defines the option on the server if it is not.",
        max_length=1000,
    )


def add_scope(s: Server, found: Sequence[Server]) -> DrawerContent:
    """``s``: the server that is chosen at first."""
    columns = _scope_groups(None)
    params = {} if len(found) > 1 else {"host": s.host.id}
    if len(found) > 1:
        host = InputField(
            name="host",
            label="Server",
            type=FieldType.SELECT,
            choices={x.host.id: x.name for x in found},
            default=s.host.id,
        )
        columns[0].insert(0, DrawerGroup(title="Server", parts=[Fields(fields=[host])]))
    return DrawerContent(
        subtitle="" if len(found) > 1 else f"On {s.name}",
        columns=columns,
        save=Button(action="add_scope", label="Add", params=params),
    )


# ------------------------------------------------------------------ the page of a scope
def _failover(s: Server, scope: Scope, partner: Partner) -> Text:
    if partner.server is None:
        text = (
            f"This scope is in failover with {scope.partner}, but changes are only made on "
            f"{s.name}: Majakka does not know that server. Add it as a host with this plugin, or "
            "replicate the scope in the DHCP console after a change."
        )
        return Text(text=text, status=WARNING)
    name = partner.server.name
    if partner.both:
        text = f"This scope is in failover with {name}. Changes are made on both servers."
    else:
        text = (
            f"This scope is in failover with {name}. Changes are only made on {s.name}, as chosen "
            "in the settings of the plugin."
        )
    return Text(text=text, hint=True)


def _drift(s: Server, scope: Scope, partner: Partner) -> list[Block]:
    """If the scope is not the same on both servers."""
    if partner.server is None or not partner.differs:
        return []
    name, what = partner.server.name, ", ".join(partner.differs)
    button = Button(
        action="copy_scope",
        label=f"Copy to {name}",
        confirm=f"Make the scope {scope.id} on {name} the same as on {s.name}? This changes there: "
        f"{what}. Reservations that only {name} has are removed.",
        params={"host": s.host.id, "scope": scope.id},
    )
    text = f"This scope is not the same on {name}: {what}."
    return [Text(text=text, status=WARNING), Buttons(items=[button])]


def _heading(s: Server, scope: Scope, partner: Partner | None, busy: bool) -> list[Block]:
    text = f"{scope.name or scope.id} gives out {scope.first} to {scope.last} on {s.name}"
    if scope.excluded:
        text += f", except {exclusions_text(scope.excluded)}"
    blocks: list[Block] = [Text(text=f"{text}.")]
    if not scope.active:
        text = "This scope is not active: it gives out no addresses."
        blocks.append(Text(text=text, status=WARNING))
    if partner:
        blocks.append(_failover(s, scope, partner))
        if not busy:  # else one of them may be done before the other
            blocks += _drift(s, scope, partner)
    if scope.problem:
        text = f"Its addresses could not be read: {scope.problem}"
        blocks.append(Text(text=text, status=CRITICAL))
    return blocks


def _address_power(
    what: str, params: dict[str, str], address: str, check: Check
) -> tuple[Button, str]:
    """For one that is pinged: the button in the colour of the last ping, and when it last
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


def _state(a: Address) -> Cell | str:
    if a.state == "Declined":  # a device was offered it, and found that another one has it
        return Cell(text="Conflict", status=WARNING)
    if a.active:
        return "In use"
    return "Not in use" if a.reserved else a.state


def _what(a: Address) -> str:
    return f"{a.address} ({a.name})" if a.name else a.address


def _remove_question(a: Address, scope: Scope, where: str) -> str:
    if a.reserved:
        return f"Remove the reservation of {_what(a)} from {scope.id} on {where}?"
    return (
        f"Remove the lease of {_what(a)} from {scope.id} on {where}? The device can go on using "
        "the address until it renews, while the server may give it to another one."
    )


def addresses(
    s: Server,
    scope: Scope,
    pings: Pings,
    busy: bool,
    kinds: set[str],
    partner: Partner | None,
) -> PanelContent:
    """``kinds``: the ones of KINDS to show, or none for all."""
    here = {"host": s.host.id, "scope": scope.id}
    where = _where(s, partner)
    scope_on = pings.scope_on(s.host, scope)
    shown = [
        a
        for a in sorted(scope.addresses, key=lambda a: number(a.address))
        if not kinds or ("reservations" if a.reserved else "leases") in kinds
    ]
    rows: list[Row] = []
    for a in shown:
        params = {**here, "address": a.address}
        kind = "Reservation" if a.reserved else "Lease"
        row: Row = [a.address, a.name or None, a.client or None, kind, _state(a)]
        if pings.enabled:
            on, last = scope_on and pings.address_on(s.host, a), ""
            if not scope_on:
                power = _power(False, a.address, params, "Pings are off for this scope")
            elif not a.active:
                power = _power(False, a.address, params, "Only addresses in use are pinged")
            elif on:
                power, last = _address_power(a.address, params, a.address, pings.check(a.address))
            else:
                power = _power(False, a.address, params)
            row += [power, last]
        label = f"Edit {a.address}" if a.reserved else f"Reserve {a.address}"
        open_ = Button(
            drawer="address",
            label=label,
            icon="pencil" if a.reserved else "add",
            params=params,
        )
        remove = Button(
            action="remove_addresses",
            label=f"Remove {kind.lower()} {a.address}",
            icon="delete",
            danger=True,
            confirm=_remove_question(a, scope, where),
            params=params,
        )
        rows.append(
            [
                *row,
                a.expires,
                a.description or None,
                "" if a.state == "Declined" else open_,
                remove,
            ]
        )
    ping = ["Ping", "Last reply"] if pings.enabled else []
    switches = [
        Button(action="ping_on", label="Ping the selected", icon="power", on=True, params=here),
        Button(
            action="ping_off",
            label="Don't ping the selected",
            icon="power",
            on=False,
            params=here,
        ),
    ]
    table = Table(
        columns=[
            *("Address", "Name", "Client ID", "Type", "Status", *ping, "Expires"),
            *("Description", "", ""),
        ],
        hidden=["Description"],
        fixed=["Address", "Client ID", "Type", "Status", *ping, "Expires"],
        rows=rows,
        keys=[a.address for a in shown],
        search=True,
        page_size=PAGE,
        select=[
            *(switches if pings.enabled and scope_on else []),
            Button(
                action="remove_addresses",
                label="Remove",
                danger=True,
                confirm=f"Remove these leases and reservations from {scope.id} on {where}?",
                params=here,
            ),
        ],
        empty="No addresses of this kind."
        if kinds and scope.addresses
        else "No addresses are leased or reserved.",
    )
    buttons = [
        InputField(name=k, label=label, type=FieldType.BOOL, default=k in kinds)
        for k, label in KINDS.items()
    ]
    involved = [s, partner.server] if partner and partner.server else [s]
    blocks: list[Block] = [*_problems(involved), *_heading(s, scope, partner, busy)]
    return PanelContent(
        title=f"Addresses on {s.name}",
        blocks=[*blocks, Filters(fields=buttons, buttons=True), table],
        reload_seconds=2 if busy else None,
    )


def _delete_scope(s: Server, scope: Scope) -> Button:
    reserved = sum(a.reserved for a in scope.addresses)
    parts = [
        count(len(scope.addresses) - reserved, "lease", "leases"),
        count(reserved, "reservation", "reservations"),
    ]
    return Button(
        action="remove_scope",
        label="Delete scope",
        danger=True,
        confirm=f"Delete the scope {scope.id} ({scope.name}) from {s.name}, with "
        f"{' and '.join(parts)}? Majakka cannot undo this.",
        params={"host": s.host.id, "scope": scope.id},
    )


def _reservation_fields(scope: Scope, a: Address | None) -> list[InputField]:
    return [
        InputField(
            name="address",
            label="Address",
            required=True,
            default=a.address if a else None,
            placeholder=str(scope.network.network_address + 1),
            max_length=15,
        ),
        InputField(
            name="client",
            label="Client ID",
            required=True,
            default=a.client if a else None,
            placeholder="00-00-5e-00-53-01",
            help=CLIENT_HELP,
            max_length=MAX_TEXT,
        ),
        InputField(
            name="hostname",
            label="Name",
            required=True,
            default=a.name if a else None,
            placeholder="printer",
            max_length=MAX_TEXT,
        ),
        InputField(
            name="description",
            label="Description",
            default=a.description if a else None,
            max_length=MAX_TEXT,
        ),
    ]


def add_reservation(s: Server, scope: Scope, partner: Partner | None) -> DrawerContent:
    params = {"host": s.host.id, "scope": scope.id}
    return DrawerContent(
        subtitle=f"In {cidr(scope)} on {_where(s, partner)}",
        columns=[[_reservation(scope, None, s, partner)]],
        save=Button(action="add_reservation", label="Add", params=params),
    )


def _reservation(
    scope: Scope, a: Address | None, s: Server, partner: Partner | None
) -> DrawerGroup:
    hint = "Always gives the same address to a device."
    if a:
        hint = (
            "With another address, this becomes a new reservation, without options of its own."
            if a.reserved
            else "The device keeps this address once it is reserved."
        )
    parts: list[Any] = [Fields(fields=_reservation_fields(scope, a))]
    if partner:
        parts.append(_failover(s, scope, partner))
    return DrawerGroup(title="Reservation", hint=hint, parts=parts)


# ------------------------------------------------------------------ options
_OPTIONS = (
    ("dns", "DNS servers (6)"),
    ("domain", "DNS domain (15)"),
    ("search", "DNS search list (119)"),
)


def _option_text(value: str | list[str]) -> str | None:
    return (", ".join(value) if isinstance(value, list) else value) or None


def server_options(s: Server) -> PanelContent:
    found = s.state.options if s.state else None
    if found is None:
        text = "Read the server again to see its options." if s.state else "Not read yet."
        return PanelContent(title=f"Server options on {s.name}", blocks=[Text(text=text)])
    rows: list[Row] = [
        [
            label,
            _option_text(getattr(found, key)),
            Button(
                drawer="server_option",
                label=f"Change {label} on {s.name}",
                icon="pencil",
                params={"host": s.host.id, "option": key},
            ),
        ]
        for key, label in _OPTIONS
    ]
    table = Table(columns=["Option", "Value", ""], fixed=["Option"], rows=rows)
    return PanelContent(title=f"Server options on {s.name}", blocks=[table])


def server_option(s: Server, option: str) -> DrawerContent:
    """To change one option of the server. Raises ValueError."""
    label = dict(_OPTIONS).get(option)
    if label is None:
        raise ValueError("There is no such option.")
    found = s.state.options if s.state else None
    now = _option_text(getattr(found, option)) if found else None
    field = _option_field(option, None).model_copy(update={"default": now})
    hint = (
        f"For the scopes of {s.name} that have none of their own. A failover partner keeps its "
        "own server options."
    )
    params = {"host": s.host.id, "option": option}
    return DrawerContent(
        name=label,
        subtitle=f"On {s.name}",
        columns=[[DrawerGroup(title="Option", hint=hint, parts=[Fields(fields=[field])])]],
        save=Button(action="server_option", label="Save", params=params),
    )


def scope_options(s: Server, scope: Scope) -> PanelContent:
    """Its own, or those of the server."""
    server = s.state.options if s.state else None
    rows: list[Row] = []
    for key, label in _OPTIONS:
        own = _option_text(getattr(scope, key))
        inherited = _option_text(getattr(server, key)) if server else None
        if own:
            rows.append([label, own, "scope"])
        elif inherited:
            rows.append([label, inherited, "server"])
        else:
            rows.append([label, None, "not known" if server is None else None])
    table = Table(columns=["Option", "Value", "From"], fixed=["Option", "From"], rows=rows)
    return PanelContent(title=f"Options on {s.name}", blocks=[table])


# ------------------------------------------------------------------ the drawers of one thing
def edit_scope(s: Server, scope: Scope, partner: Partner | None) -> DrawerContent:
    columns = _scope_groups(scope)
    if partner:
        about = _failover(s, scope, partner)
        text = "To delete the scope, end its failover in the DHCP console first."
        columns[1].append(DrawerGroup(title="Failover", parts=[about, Text(text=text, hint=True)]))
    params = {"host": s.host.id, "scope": scope.id}
    return DrawerContent(
        name=cidr(scope),
        subtitle=f"On {_where(s, partner)}",
        columns=columns,
        save=Button(action="edit_scope", label="Save", params=params),
        delete=None if scope.partner else _delete_scope(s, scope),
    )


def address(s: Server, scope: Scope, a: Address, partner: Partner | None) -> DrawerContent:
    """To change a reservation, or make one of a lease."""
    params = {"host": s.host.id, "scope": scope.id, "was": a.address}
    save = Button(action="add_reservation", label="Reserve", params=params)
    delete = None
    if a.reserved:
        save = Button(action="edit_reservation", label="Save", params=params)
        delete = Button(
            action="remove_addresses",
            label="Remove reservation",
            danger=True,
            confirm=_remove_question(a, scope, _where(s, partner)),
            params={"host": s.host.id, "scope": scope.id, "address": a.address},
        )
    kind = "Reservation" if a.reserved else "Lease"
    return DrawerContent(
        name=a.address,
        subtitle=f"{kind} in {cidr(scope)} on {_where(s, partner)}",
        columns=[[_reservation(scope, a, s, partner)]],
        save=save,
        delete=delete,
    )
