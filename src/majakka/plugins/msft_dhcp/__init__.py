"""Windows DHCP: the scopes, leases and reservations of Microsoft DHCP servers, and whether the
addresses in use answer to ping. Only IPv4.

See server.py for how the server is read and changed, checks.py for ping, and pages.py for
what the panels show. All changes are jobs, so the activity log says what was changed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv4Network
from typing import Any

from pydantic import BaseModel

from majakka.core.models import Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    FieldType,
    InputField,
    PageSpec,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    RefreshSpec,
)

from . import pages
from .checks import Checks
from .server import (
    MAX_TEXT,
    Address,
    DhcpError,
    Scope,
    ServerState,
    change,
    client_id,
    differences,
    domain_name,
    exclusions,
    in_order,
    ip,
    ips,
    lease_time,
    new_network,
    new_range,
    plain,
    read,
    search_list,
    to_copy,
    usable,
)

INTERVAL = 60  # seconds between rounds of pings, unless the settings say otherwise
TICK = 5  # seconds until it looks again whether there is something to ping
JUST = 5  # seconds in which a job that a button started should have begun
MAX_REMOVE = 20_000  # characters of input for one job
SCOPE_ACTIONS = {
    "enable_scope": "Activated",
    "disable_scope": "Deactivated",
    "remove_scope": "Removed",
}

_SCOPE = InputField(
    name="scope",
    label="Scope",
    required=True,
    placeholder="192.0.2.0",
    help="The address of its network.",
    max_length=15,
)
_ADDRESS = InputField(name="address", label="Address", required=True, max_length=15)
_CLIENT = InputField(
    name="client",
    label="Client ID",
    required=True,
    help=pages.CLIENT_HELP,
    max_length=MAX_TEXT,
)
_NAME = InputField(name="hostname", label="Name", required=True, max_length=MAX_TEXT)
_DESCRIPTION = InputField(name="description", label="Description", max_length=MAX_TEXT)
_SETTINGS = [
    InputField(name="name", label="Name of the scope", required=True, max_length=MAX_TEXT),
    InputField(name="first", label="First address", required=True, max_length=15),
    InputField(name="last", label="Last address", required=True, max_length=15),
    InputField(
        name="excluded",
        label="Excluded addresses",
        help=pages.EXCLUDED_HELP,
        max_length=5000,
    ),
    InputField(name="router", label="Router", max_length=1000),
    InputField(name="dns", label="DNS servers", max_length=1000),
    InputField(name="domain", label="DNS domain", max_length=253),
    InputField(name="search", label="DNS search list", max_length=1000),
    InputField(
        name="lease_time",
        label="Lease time",
        required=True,
        default="8d",
        help=pages.LEASE_HELP,
        max_length=40,
    ),
    _DESCRIPTION,
]


def _action(short_name: str, name: str, description: str, **more: Any) -> ActionSpec:
    """One that runs on the DHCP servers."""
    given = {"uses_hosts": True, "timeout_seconds": 600, **more}
    return ActionSpec(short_name=short_name, name=name, description=description, **given)


class Off(BaseModel):
    """What is not to be pinged on a server. By default, everything in use is."""

    scopes: set[str] = set()
    addresses: set[str] = set()


class MsftDhcpPlugin(Plugin):
    manifest = PluginManifest(
        id="msft_dhcp",
        short_name="msft-dhcp",
        long_name="Windows DHCP",
        # A folder with a clock on a network, like that of the DHCP console of Windows.
        icon='<path d="M11 3.5h3.5L16 5h5v10H11zM11 7.5h10M16 15v4.5M3 19.5h18M5 19.5v2.5'
        'M19 19.5v2.5"/><circle cx="6.5" cy="8" r="4.5"/><path d="M6.5 5.5V8l1.7 1.3"/>',
        version="0.1.10",
        author="Majakka contributors",
        capabilities=[Capability.DHCP],
        homepage="https://learn.microsoft.com/en-us/windows-server/networking/technologies/dhcp/dhcp-top",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/msft_dhcp",
        description="View, add, change and remove the scopes and reservations of Windows DHCP "
        "servers, see their leases, and which addresses in use answer to ping.",
        tier=PluginTier.CORE,
        api_version="9.0",
        uses_hosts=True,
        default_tag="msft-dhcp",
        refresh=RefreshSpec(action="list"),
        sidebar=True,
        group_help={
            "Ping": "Whether the addresses in use answer, on the pages of the plugin.",
            "Changes": "Where Majakka makes changes to scopes and reservations.",
        },
        settings=[
            InputField(
                name="ping",
                category="Addresses",
                group="Ping",
                label="Ping addresses in use",
                type=FieldType.BOOL,
                default=True,
                help="While this is on, you can turn it off for single scopes and addresses on the "
                "pages of the plugin.",
            ),
            InputField(
                name="ping_interval",
                category="Addresses",
                group="Ping",
                label="Ping interval in seconds",
                type=FieldType.NUMBER,
                default=INTERVAL,
                min=10,
                max=7 * 24 * 3600,
                presets={"1m": 60, "1h": 3600, "6h": 6 * 3600, "24h": 24 * 3600},
                help="How often each address is pinged. New ones are pinged right away.",
            ),
            InputField(
                name="both",
                category="Failover",
                group="Changes",
                label="Make changes on both failover partners",
                type=FieldType.BOOL,
                default=True,
                help="For scopes in failover, if both servers are hosts with this plugin. Windows "
                "itself only shares the leases, and not changes to scopes and reservations.",
            ),
        ],
        actions=[
            _action(
                "list",
                "Read the scopes and leases",
                "Read all scopes of the DHCP server, with their leases and reservations.",
                workflow=True,
                reads_only=True,
            ),
            _action(
                "add_reservation",
                "Add a DHCP reservation",
                "Always give the same address to a device.",
                workflow=True,
                inputs=[_SCOPE, _ADDRESS, _CLIENT, _NAME, _DESCRIPTION],
            ),
            _action(
                "edit_reservation",
                "Change a DHCP reservation",
                "Change the address, device, name or description of a reservation.",
                inputs=[
                    *(_SCOPE, _ADDRESS, _CLIENT, _NAME, _DESCRIPTION),
                    InputField(name="was", label="Old address", required=True, max_length=15),
                    InputField(name="was_client", label="Old client ID", max_length=MAX_TEXT),
                ],
            ),
            _action(
                "remove_reservation",
                "Remove a DHCP reservation",
                "Remove the reservation of this address.",
                workflow=True,
                inputs=[_SCOPE, _ADDRESS],
            ),
            _action(
                "remove_addresses",
                "Remove DHCP leases and reservations",
                "Remove the selected leases and reservations of a scope.",
                inputs=[
                    _SCOPE,
                    InputField(
                        name="addresses", label="Addresses", required=True, max_length=MAX_REMOVE
                    ),
                ],
            ),
            _action(
                "add_scope",
                "Add a DHCP scope",
                "Create a scope with its options on the DHCP server.",
                workflow=True,
                inputs=[
                    InputField(
                        name="network",
                        label="Network",
                        required=True,
                        placeholder="192.0.2.0/24",
                        max_length=18,
                    ),
                    *_SETTINGS,
                    InputField(name="active", label="Active", type=FieldType.BOOL, default=True),
                ],
            ),
            _action(
                "server_option",
                "Change a DHCP server option",
                "Set the DNS servers, DNS domain or DNS search list of the server, for its scopes "
                "that have none of their own.",
                inputs=[
                    InputField(
                        name="option",
                        label="Option",
                        type=FieldType.SELECT,
                        choices={
                            "dns": "DNS servers (6)",
                            "domain": "DNS domain (15)",
                            "search": "DNS search list (119)",
                        },
                        required=True,
                    ),
                    InputField(name="value", label="Value", max_length=1000),
                ],
            ),
            _action(
                "edit_scope",
                "Change a DHCP scope",
                "Change the name, range, lease time and options of a scope.",
                inputs=[_SCOPE, *_SETTINGS],
            ),
            _action(
                "enable_scope",
                "Activate a DHCP scope",
                "Let the scope give out addresses.",
                workflow=True,
                inputs=[_SCOPE],
            ),
            _action(
                "disable_scope",
                "Deactivate a DHCP scope",
                "Stop the scope from giving out and renewing addresses.",
                workflow=True,
                inputs=[_SCOPE],
            ),
            _action(
                "copy_scope",
                "Copy a DHCP scope from its failover partner",
                "Make the scope and its reservations the same as on the partner of this server.",
                inputs=[_SCOPE],
            ),
            _action(
                "remove_scope",
                "Remove a DHCP scope",
                "Remove a scope with all of its leases and reservations from the DHCP server.",
                inputs=[_SCOPE],
            ),
            ActionSpec(
                short_name="open",
                name="Open a scope or address",
                description="Go to the page to change it. Changes nothing by itself.",
            ),
            ActionSpec(
                short_name="ping_on",
                name="Ping scopes or addresses",
                description="Ping them again after that was turned off.",
            ),
            ActionSpec(
                short_name="ping_off",
                name="Don't ping scopes or addresses",
                description="Stop pinging them.",
            ),
        ],
        pages=[
            PageSpec(id="scope", title="Scope", about="scope"),
            PageSpec(id="edit_scope", title="Edit scope", about="scope"),
            PageSpec(id="address", title="Address", about="address"),
            PageSpec(id="server_option", title="Server option"),
        ],
        panels=[
            # The main page: servers and server options in a row, the scopes below them, and
            # adding a scope in a column on the right, down to the bottom of the window.
            PanelSpec(
                id="servers",
                title="DHCP servers",
                description="Your Windows DHCP servers, to choose one or read it again.",
                min_width=220,
                width=3.3333,
                height=3,
                fit="height",
                refresh_seconds=15,
                shares=["host"],
                actions=["list"],
            ),
            PanelSpec(
                id="options",
                title="Server options",
                description="The DNS servers, DNS domain and DNS search list of the chosen server, "
                "for the scopes that set none of their own.",
                min_width=220,
                width=6,
                height=3,
                fit="height",
                refresh_seconds=15,
                shares=["host"],
                actions=["open"],
            ),
            PanelSpec(
                id="add_scope",
                title="Add a scope",
                description="Create a scope on the chosen server.",
                min_width=300,
                width=2.6667,
                height=5,
                fit="window",
                dashboard=False,
                shares=["host"],
                actions=["add_scope"],
                kind="form",
            ),
            PanelSpec(
                id="server_option",
                title="Server option",
                description="Change an option of the server.",
                page="server_option",
                min_width=300,
                width=6,
                height=3,
                fit="height",
                dashboard=False,
                shares=["host"],
                actions=["server_option"],
            ),
            PanelSpec(
                id="scopes",
                title="Scopes",
                description="The scopes of one of your Windows DHCP servers, how full they are, "
                "and how many of the addresses in use answer to ping.",
                min_width=400,
                width=9.3333,
                height=5,
                fit="window",
                refresh_seconds=15,
                shares=["host"],
                settings=[
                    InputField(
                        name="server",
                        label="Server",
                        help="The name of a host. Empty: the one that is chosen in the panel DHCP "
                        "servers, or the first one without that panel.",
                        max_length=253,
                    )
                ],
                multiple=True,
                actions=["enable_scope", "disable_scope", "ping_on", "ping_off"],
                kind="table",
            ),
            # The scope page: servers, options and deleting it in a row, and below them the
            # addresses, with adding a reservation beside them.
            PanelSpec(
                id="scope_servers",
                title="DHCP servers",
                description="The DHCP servers that have this scope, to choose one or read it "
                "again.",
                page="scope",
                min_width=220,
                width=3.6667,
                height=4,
                fit="height",
                refresh_seconds=15,
                shares=["host"],
                actions=["list", "open"],
            ),
            PanelSpec(
                id="scope_options",
                title="Options",
                description="The DNS servers, DNS domain and DNS search list that the scope gives "
                "out: its own, or else those of the server.",
                page="scope",
                min_width=220,
                width=6.3333,
                height=3,
                fit="height",
                refresh_seconds=15,
                shares=["host"],
            ),
            PanelSpec(
                id="delete_scope",
                title="Delete scope",
                description="Delete the scope with all of its leases and reservations.",
                page="scope",
                min_width=150,
                width=2,
                height=4,
                fit="height",
                shares=["host"],
                actions=["remove_scope"],
            ),
            PanelSpec(
                id="addresses",
                title="Addresses",
                description="The leases and reservations of a scope.",
                page="scope",
                min_width=480,
                width=9.6667,
                height=8,
                fit="window",
                refresh_seconds=15,
                shares=["host"],
                actions=["open", "remove_addresses", "copy_scope", "ping_on", "ping_off"],
                kind="table",
            ),
            PanelSpec(
                id="add_reservation",
                title="Add a reservation",
                description="Always give the same address to a device.",
                page="scope",
                min_width=300,
                width=2.3333,
                height=4,
                fit="height",
                shares=["host"],
                actions=["add_reservation"],
                kind="form",
            ),
            PanelSpec(
                id="edit_scope",
                title="Scope",
                description="Change a scope.",
                page="edit_scope",
                min_width=300,
                width=12,
                height=6,
                fit="height",
                actions=["edit_scope"],
            ),
            PanelSpec(
                id="address",
                title="Address",
                description="Change a reservation, or reserve a leased address.",
                page="address",
                min_width=300,
                width=12,
                height=5,
                fit="height",
                actions=["add_reservation", "edit_reservation"],
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, ServerState] = {}  # by host id; a copy of the cache
        self._off: dict[str, Off] = {}  # by host id; a copy of the store
        self._problems: dict[str, str] = {}  # host id -> why it could not be read
        self._failed: dict[str, str] = {}  # host id -> why the last change did not work
        self._locks: dict[str, asyncio.Lock] = {}  # by host id: one job at a time
        self._running = 0  # actions that run now
        self._pressed = -float(JUST)  # when a button last started a job
        self._checks = Checks(ctx)
        self._wake = asyncio.Event()
        self._pinging: asyncio.Task[None] | None = None

    async def setup(self) -> None:
        for key in await self.ctx.cache.keys():
            kind, _, host_id = key.partition(":")
            entry = await self.ctx.cache.get(key) if kind == "state" else None
            if entry is None:
                continue
            try:
                self._states[host_id] = ServerState.model_validate(entry.value)
            except ValueError:  # from another version of this plugin
                await self.ctx.cache.delete(key)
        for key in await self.ctx.store.keys():
            kind, _, host_id = key.partition(":")
            if kind == "off" and (entry := await self.ctx.store.get(key)):
                self._off[host_id] = Off.model_validate(entry.value)
        await self._checks.load()
        self._pinging = asyncio.create_task(self._ping_regularly())

    async def teardown(self) -> None:
        if self._pinging is not None:
            self._pinging.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pinging
        await self._checks.save()

    # ------------------------------------------------------------------ what is known
    def _hosts(self) -> list[Host]:
        # Another type of host has no PowerShell, also if the plugin was chosen on it.
        found = [h for h in self.ctx.hosts() if h.connection.transport == "winrm"]
        return sorted(found, key=lambda h: h.name.lower())

    def _state(self, host: Host) -> ServerState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

    def _servers(self) -> list[pages.Server]:
        return [
            pages.Server(
                host=h,
                name=name,
                state=self._state(h),
                problem=self._problems.get(h.id, ""),
                failed=self._failed.get(h.id, ""),
            )
            for name, h in pages.labels(self._hosts()).items()
        ]

    @staticmethod
    def _server(given: Mapping[str, str], servers: Iterable[pages.Server]) -> pages.Server:
        """What the browser asks for, like the next ones. Raises ValueError with a message."""
        server = next((s for s in servers if s.host.id == given.get("host")), None)
        if server is None:
            raise ValueError("There is no such DHCP server.")
        return server

    @staticmethod
    def _shown(view: Mapping[str, str], servers: Sequence[pages.Server]) -> pages.Server:
        """The one that the panels of the main page are about: that of the settings of the panel,
        or else the one that was clicked, or else the first."""
        if wanted := view.get("server", "").strip():
            for s in servers:
                if wanted.casefold() in (s.name.casefold(), s.host.id.casefold()):
                    return s
            raise ValueError(f"There is no DHCP server {wanted[:253]}.")
        return next((s for s in servers if s.host.id == view.get("host")), servers[0])

    def _scope(
        self, given: Mapping[str, str], servers: Iterable[pages.Server]
    ) -> tuple[pages.Server, Scope]:
        server = self._server(given, servers)
        if server.state is None:
            raise ValueError(f"{server.name} was not read yet. Refresh it on the main page.")
        id = given.get("scope", "")
        scope = server.state.scope(id)
        if scope is None:
            raise ValueError(f"There is no scope {id[:60]} on {server.name}.")
        return server, scope

    @staticmethod
    def _address(id: str | None, scope: Scope) -> Address:
        found = next((a for a in scope.addresses if a.address == id), None)
        if found is None:
            raise ValueError("This address is no longer leased or reserved.")
        return found

    def _partner(
        self, server: pages.Server, scope: Scope, servers: Iterable[pages.Server]
    ) -> pages.Partner | None:
        """The other server of its failover, as the servers themselves say. None: there is none.
        It is only the partner if it has this scope in a relationship with the same name, and one
        of the two says that the other is its partner."""
        if not scope.relation:
            return None
        found: list[tuple[pages.Server, Scope]] = []
        for other in servers:
            theirs = other.state.scope(scope.id) if other.state else None
            if other.host.id == server.host.id or theirs is None:
                continue
            if theirs.relation.casefold() == scope.relation.casefold() and (
                _is_called(other, scope.partner) or _is_called(server, theirs.partner)
            ):
                found.append((other, theirs))
        both = self.ctx.settings().get("both") is not False
        if len(found) != 1:  # more: it is not clear which one, so leave them alone
            return pages.Partner(server=None, differs=[], both=both)
        other, theirs = found[0]
        return pages.Partner(server=other, differs=differences(scope, theirs), both=both)

    # ------------------------------------------------------------------ ping
    def _enabled(self) -> bool:
        return self.ctx.settings().get("ping") is not False

    def _interval(self) -> int:
        return int(self.ctx.settings().get("ping_interval", INTERVAL))

    def _scope_on(self, host: Host, scope: Scope) -> bool:
        return scope.id not in self._off.get(host.id, Off()).scopes

    def _address_on(self, host: Host, a: Address) -> bool:
        return a.address not in self._off.get(host.id, Off()).addresses

    def _pings(self) -> pages.Pings:
        return pages.Pings(
            enabled=self._enabled(),
            scope_on=self._scope_on,
            address_on=self._address_on,
            check=self._checks.get,
        )

    async def _ping_once(self, *, only_new: bool = False) -> bool:
        """Whether there is anything to ping. ``only_new``: leave out what has a result."""
        if not self._enabled():
            self._checks.forget_results()
            return False
        servers = self._servers()
        wanted = {
            a.address
            for s in servers
            for scope in s.scopes
            if self._scope_on(s.host, scope)
            for a in scope.addresses
            if a.active and self._address_on(s.host, a)
        }
        # Only if everything is known: right after a start there are no hosts yet.
        complete = bool(servers) and all(s.state for s in servers)
        known = {a.address for s in servers for scope in s.scopes for a in scope.addresses}
        await self._checks.run(wanted, known if complete else None, only_new=only_new)
        return bool(wanted)

    async def _ping_regularly(self) -> None:
        """A round per interval. In between, it looks often for new addresses and changed settings,
        which would otherwise wait for up to days."""
        last: float | None = None  # when the last round began
        while True:
            self._wake.clear()
            now = time.monotonic()
            due = last is None or now - last >= self._interval()
            try:
                found = await self._ping_once(only_new=not due)
                if not found:
                    last = None
                elif due:
                    last = now
            except Exception as exc:  # noqa: BLE001 - try again next round
                self.ctx.logger.error("msft_dhcp.ping_failed", error=repr(exc))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(TICK):
                    await self._wake.wait()

    async def _save_off(self, host_id: str, off: Off) -> None:
        if off == self._off.get(host_id, Off()):
            return
        self._off[host_id] = off
        value = {"scopes": sorted(off.scopes), "addresses": sorted(off.addresses)}
        await self.ctx.store.set(f"off:{host_id}", value)
        self._wake.set()

    async def _set_ping(
        self, host_id: str, on: bool, *, scopes: Iterable[str] = (), addresses: Iterable[str] = ()
    ) -> None:
        off, some, chosen = self._off.get(host_id, Off()), set(scopes), set(addresses)
        new = Off(
            scopes=off.scopes - some if on else off.scopes | some,
            addresses=off.addresses - chosen if on else off.addresses | chosen,
        )
        await self._save_off(host_id, new)

    # ------------------------------------------------------------------ jobs
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        if host is None:
            return ActionResult(ok=False, message="This only works on the pages of the plugin.")
        if host.connection.transport != "winrm":
            return ActionResult(ok=False, message="This is not a Windows host.")
        self._running += 1
        try:
            async with self._locks.setdefault(host.id, asyncio.Lock()):
                self._failed.pop(host.id, None)
                if action == "list":
                    return await self._list(host)
                try:
                    result = await self._change(action, host, inputs)
                except Exception as exc:  # noqa: BLE001 - also shown on the page
                    result = ActionResult(ok=False, message=_text(exc))
                if not result.ok:
                    self._failed[host.id] = result.message
                return result
        finally:
            self._running -= 1

    async def _list(self, host: Host) -> ActionResult:
        try:
            async with await self.ctx.transports.open(host) as shell:
                state = await self._read(shell, host)
        except Exception as exc:  # noqa: BLE001 - also shown on the page
            self._problems[host.id] = _text(exc)
            return ActionResult(ok=False, message=self._problems[host.id])
        problems = [f"{s.id}: {s.problem}" for s in state.scopes if s.problem]
        found = [a for s in state.scopes for a in s.addresses]
        reserved = sum(a.reserved for a in found)
        message = (
            f"{pages.count(len(state.scopes), 'scope', 'scopes')}, "
            f"{pages.count(len(found) - reserved, 'lease', 'leases')}, "
            f"{pages.count(reserved, 'reservation', 'reservations')}."
        )
        if problems:
            message += f" Could not read {pages.count(len(problems), 'scope', 'scopes')}."
        return ActionResult(ok=not problems, message=message, output="\n".join(problems))

    async def _read(self, shell: Any, host: Host, only: str = "") -> ServerState:
        """All scopes, or ``only`` this one again if the others are known."""
        names, found, options = await read(shell, [only] if only and self._state(host) else [])
        # Only now: a job on its partner can read this server too.
        before = self._state(host)
        partly = before if only else None
        for s in found:  # what was read before is better than nothing
            if s.problem and before and (old := before.scope(s.id)):
                s.addresses = old.addresses
        if partly:
            found += [s for s in partly.scopes if s.id != only]
        state = ServerState(
            address=host.connection.address,
            read_at=partly.read_at if partly else datetime.now(UTC),
            names=names,
            scopes=in_order(found),
            options=options or (before.options if before else None),
        )
        self._states[host.id] = state
        self._problems.pop(host.id, None)
        self._wake.set()
        try:
            await self.ctx.cache.set(f"state:{host.id}", state.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("msft_dhcp.not_cached", host=host.id, error=str(exc))
        return state

    async def _change(self, action: str, host: Host, inputs: dict[str, Any]) -> ActionResult:
        """Everything is checked before the server is asked for anything."""
        if action == "add_scope":
            id, order = _new_scope(inputs)
            return await self._do(host, id, action, order, f"Added the scope {id}.")
        if action == "server_option":
            order = _option_order(inputs)
            return await self._do(host, "", action, order, "Changed the server option.")
        id = ip(str(inputs["scope"]), "The scope")
        state = self._state(host)
        # If it is not known, the server still refuses what does not fit in the scope.
        known = state.scope(id) if state else None
        if action in SCOPE_ACTIONS:
            message = f"{SCOPE_ACTIONS[action]} the scope {id}."
            result = await self._do(host, id, action, {}, message)
            if action == "remove_scope" and known:
                off = self._off.get(host.id, Off())
                kept = {a for a in off.addresses if IPv4Address(a) not in known.network}
                await self._save_off(host.id, Off(scopes=off.scopes - {id}, addresses=kept))
            return result
        if action == "copy_scope":
            return await self._copy(host, id)
        if action == "edit_scope":
            order = _scope_order(inputs, known.network if known else None)
            return await self._do(host, id, action, order, f"Changed the scope {id}.")
        if action in ("add_reservation", "edit_reservation"):
            order = _reservation_order(inputs, known.network if known else None)
            what = f"{order['address']} for {order['name']} ({order['client']})"
            if action == "add_reservation":
                return await self._do(host, id, action, order, f"Reserved {what}.")
            return await self._edit_reservation(host, id, inputs, order, what)
        if action == "remove_reservation":
            wanted = [{"address": ip(inputs["address"], "The address"), "reserved": True}]
        else:
            wanted = [
                {key: a[key] for key in ("address", "client", "reserved")}
                for a in json.loads(inputs["addresses"])
            ]
        return await self._remove(host, id, wanted)

    async def _copy(self, host: Host, id: str) -> ActionResult:
        """Make the scope on this host the same as on its partner. Both are read again first."""
        servers = self._servers()
        server, scope = self._scope({"host": host.id, "scope": id}, servers)
        partner = self._partner(server, scope, servers)
        if partner is None or partner.server is None:
            raise ValueError(f"The failover partner of {server.name} for {id} is not known.")
        source = partner.server.host
        async with await self.ctx.transports.open(source) as shell:
            wanted = (await self._read(shell, source, id)).scope(id)
        async with await self.ctx.transports.open(host) as shell:
            now = (await self._read(shell, host, id)).scope(id)
            if wanted is None or now is None or not now.relation:
                raise ValueError(f"{id} is no longer in failover on both servers.")
            if wanted.relation.casefold() != now.relation.casefold():
                raise ValueError(f"{id} is no longer in failover between these servers.")
            if problem := wanted.problem or now.problem:
                raise ValueError(f"The scope could not be read: {problem}")
            what = differences(wanted, now)
            try:
                for do, order in to_copy(wanted, now):
                    for a in await change(shell, do, id, **order):
                        if "kept" in a:
                            raise DhcpError(f"{a['kept']} was not removed: {a['reason']}")
            finally:  # also if only some of it worked
                note = await self._read_again(shell, host, id)
        if not what:
            return ActionResult(message=f"The scope {id} was already the same.{note}")
        message = f"Copied the scope {id} from {partner.server.name}: {', '.join(what)}."
        return ActionResult(message=message + note)

    async def _edit_reservation(
        self, host: Host, scope: str, inputs: dict[str, Any], order: dict[str, Any], what: str
    ) -> ActionResult:
        was, now = str(inputs["was"]), order["address"]
        order["old"] = {"address": was, "client": inputs.get("was_client") or ""}
        message = f"Changed the reservation of {was}: {what}."
        result = await self._do(host, scope, "edit_reservation", order, message)
        if was != now and was in self._off.get(host.id, Off()).addresses:
            # The choice not to ping it stays with the device.
            await self._set_ping(host.id, True, addresses=[was])
            await self._set_ping(host.id, False, addresses=[now])
        return result

    async def _do(
        self, host: Host, scope: str, do: str, order: dict[str, Any], message: str
    ) -> ActionResult:
        """Change something, and read the scope again."""
        async with await self.ctx.transports.open(host) as shell:
            await change(shell, do, scope, **order)
            message += await self._read_again(shell, host, scope)
        return ActionResult(message=message)

    async def _remove(
        self, host: Host, scope: str, wanted: Sequence[dict[str, Any]]
    ) -> ActionResult:
        async with await self.ctx.transports.open(host) as shell:
            answers = await change(shell, "remove", scope, addresses=wanted)
            gone = [a["removed"] for a in answers if "removed" in a]
            await self._set_ping(host.id, True, addresses=gone)
            note = await self._read_again(shell, host, scope)
        kept = [f"{a['kept']} was not removed: {a['reason']}" for a in answers if "kept" in a]
        lines = [f"Removed {address}." for address in gone]
        # Such as a lease, once the partner of the server has removed it.
        lines += [f"{a['gone']} was already gone." for a in answers if "gone" in a] + kept
        message = lines[0] if len(lines) == 1 else f"Removed {len(gone)} of {len(lines)} addresses."
        if kept and len(lines) > 1:
            message += f" {kept[0]}"
        return ActionResult(ok=not kept, message=message + note, output="\n".join(lines))

    async def _read_again(self, shell: Any, host: Host, scope: str) -> str:
        """After a change. If this fails, the change still counts."""
        try:
            await self._read(shell, host, scope)
        except Exception as exc:  # noqa: BLE001
            self._problems[host.id] = _text(exc)
            return f" Reading the scope again did not work: {self._problems[host.id]}"
        return ""

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        servers = self._servers()
        if not servers:
            return pages.no_hosts()
        busy = self._running > 0 or time.monotonic() - self._pressed < JUST
        try:
            if panel_id in ("servers", "add_scope", "scopes", "options", "server_option"):
                chosen = self._shown(view, servers)
                if panel_id == "servers":
                    return pages.servers(servers, chosen, busy)
                if panel_id == "add_scope":
                    return pages.add_scope(chosen)
                if panel_id == "options":
                    return pages.server_options(chosen)
                if panel_id == "server_option":
                    return pages.server_option(chosen, view.get("option", ""))
                partners = {c.id: self._partner(chosen, c, servers) for c in chosen.scopes}
                return pages.scopes(chosen, self._pings(), busy, partners)
            if panel_id == "scope_servers":
                having = [(s, c) for s in servers for c in s.scopes if c.id == view.get("scope")]
                now = next((s for s, _ in having if s.host.id == view.get("host")), None)
                return pages.scope_servers(having, now, busy)
            server, scope = self._scope(view, servers)
            partner = self._partner(server, scope, servers)
            if panel_id == "addresses":
                kinds = {k for k in pages.KINDS if view.get(k) == "true"}
                return pages.addresses(server, scope, self._pings(), busy, kinds, partner)
            if panel_id == "delete_scope":
                return pages.delete_scope(server, scope)
            if panel_id == "scope_options":
                return pages.scope_options(server, scope)
            if panel_id == "add_reservation":
                return pages.add_reservation(server, scope, partner)
            if panel_id == "edit_scope":
                return pages.edit_scope(server, scope, partner)
            return pages.address(server, scope, self._address(view.get("address"), scope), partner)
        except ValueError as exc:
            return pages.message(str(exc), pages.WARNING)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """Check what comes from the browser. Changes on a server are jobs."""
        servers = self._servers()
        try:
            if action == "list":
                return await self._start(action, self._server(params, servers), {})
            if action == "server_option":
                server = self._server(params, servers)
                option = params.get("option", "")
                given: dict[str, Any] = {"option": option, "value": params.get(option, "")}
                _option_order(given)
                return await self._start(action, server, given, "/plugins/msft_dhcp")
            if action == "open" and panel_id == "options":
                server = self._server(params, servers)
                return ActionResult(
                    message="Opened the option.",
                    href=pages.option_link(server.host, params.get("option", "")),
                )
            if action == "add_scope":
                server = self._server(params, servers)
                _new_scope(params)
                active = params.get("active") != "false"
                inputs = {**_settings(params), "network": params["network"], "active": active}
                return await self._start(action, server, inputs)
            server, scope = self._scope(params, servers)
            if action in ("ping_on", "ping_off"):
                return await self._switch(panel_id, action == "ping_on", params, server, scope)
            if action == "open":
                return self._open(panel_id, params, server, scope)
            here = {"scope": scope.id}
            if action == "remove_scope":  # Windows refuses this for one in failover
                # The page of the scope is about to be empty.
                return await self._start(action, server, here, "/plugins/msft_dhcp")
            partner = self._partner(server, scope, servers)
            if action == "copy_scope":
                if partner is None or partner.server is None:
                    raise ValueError("The failover partner of this scope is not known.")
                return await self._start(action, partner.server, here)
            also = partner.follows if partner else None
            if action in SCOPE_ACTIONS:
                return await self._start(action, server, here, also=also)
            if action == "remove_addresses":
                inputs = {**here, "addresses": _as_json(self._chosen(params, scope))}
                return await self._start(action, server, inputs, also=also)
            back = pages.link("scope", server.host, scope.id)
            if action == "edit_scope":
                _scope_order(params, scope.network)
                inputs = {**here, **_settings(params)}
                return await self._start(action, server, inputs, back, also=also)
            order = _reservation_order(params, scope.network)
            inputs = {**here, **order, "hostname": order["name"]}
            del inputs["name"]
            if action == "edit_reservation":
                old = self._address(params.get("was"), scope)
                if not old.reserved:
                    raise ValueError(f"{old.address} is no longer reserved.")
                inputs |= {"was": old.address, "was_client": old.client}
            # Away from the page of an address: that may be another one now.
            href = back if panel_id == "address" else None
            return await self._start(action, server, inputs, href, also=also)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

    async def _start(
        self,
        action: str,
        server: pages.Server,
        inputs: dict[str, Any],
        href: str | None = None,
        *,
        also: pages.Server | None = None,
    ) -> ActionResult:
        """``also``: the failover partner, for the same change."""
        spec = self.manifest.action(action)
        assert spec is not None  # core only passes on what a panel declares
        both = [server, also] if also else [server]
        job = await self.ctx.start_job(action, [s.host for s in both], inputs)
        self._pressed = time.monotonic()
        message = f"{spec.name}: started on {' and '.join(s.name for s in both)}."
        return ActionResult(message=message, job_id=job, href=href)

    def _open(
        self, panel_id: str, params: Mapping[str, str], server: pages.Server, scope: Scope
    ) -> ActionResult:
        if panel_id == "scope_servers":
            link = pages.link("edit_scope", server.host, scope.id)
            return ActionResult(message="Opened the scope.", href=link)
        a = self._address(params.get("address"), scope)
        link = pages.link("address", server.host, scope.id, address=a.address)
        return ActionResult(message="Opened the address.", href=link)

    def _chosen(self, params: Mapping[str, str], scope: Scope) -> list[Address]:
        """The address of a row, or those that were selected."""
        if "selected" not in params:
            return [self._address(params.get("address"), scope)]
        keys = [k for k in params["selected"].split("\n") if k]
        if not keys:
            raise ValueError("Select at least one row.")
        by_key = {a.address: a for a in scope.addresses}
        if any(k not in by_key for k in keys):
            raise ValueError("Some of these are no longer there. Reload the page.")
        return [by_key[k] for k in keys]

    async def _switch(
        self,
        panel_id: str,
        on: bool,
        params: Mapping[str, str],
        server: pages.Server,
        scope: Scope,
    ) -> ActionResult:
        state = "will be pinged" if on else "will not be pinged"
        if panel_id == "scopes":
            await self._set_ping(server.host.id, on, scopes=[scope.id])
            return ActionResult(message=f"Addresses in {scope.id} {state}.")
        chosen = self._chosen(params, scope)
        found = [a.address for a in chosen if a.active]
        if not found:
            raise ValueError("Only addresses in use are pinged.")
        if not self._scope_on(server.host, scope):
            raise ValueError(f"Pings are off for {scope.id}.")
        await self._set_ping(server.host.id, on, addresses=found)
        if "selected" not in params:
            return ActionResult(message=f"{found[0]} {state}.")
        text = f"{pages.count(len(found), 'address', 'addresses')} {state}."
        if left := len(chosen) - len(found):
            text += f" {left} of the selected {'is' if left == 1 else 'are'} not in use."
        return ActionResult(message=text)


def _is_called(server: pages.Server, name: str) -> bool:
    """Whether another server means this one: by its name, full name or address."""
    names = [*(server.state.names if server.state else []), server.host.connection.address or ""]
    wanted = name.casefold().rstrip(".")
    return bool(wanted) and wanted in {n.casefold().rstrip(".") for n in names}


def _settings(params: Mapping[str, str]) -> dict[str, Any]:
    return {f.name: params.get(f.name, "") for f in _SETTINGS}


# ------------------------------------------------------------------ what was entered
# In a form or in a workflow. These make what the scripts need of it, and raise ValueError.
def _entered(given: Mapping[str, Any], name: str) -> str:
    return str(given.get(name) or "")


def _scope_order(given: Mapping[str, Any], network: IPv4Network | None) -> dict[str, Any]:
    first, last = _entered(given, "first"), _entered(given, "last")
    if network:
        first, last = new_range(first, last, network)
    else:
        first, last = ip(first, "The first address"), ip(last, "The last address")
    return {
        "name": plain(_entered(given, "name"), "a name", required=True),
        "description": plain(_entered(given, "description"), "the description"),
        "first": first,
        "last": last,
        "excluded": exclusions(_entered(given, "excluded"), first, last),
        "router": ips(_entered(given, "router"), "The router"),
        "dns": ips(_entered(given, "dns"), "The DNS server"),
        "domain": domain_name(_entered(given, "domain")),
        "search": search_list(_entered(given, "search")),
        "lease": lease_time(_entered(given, "lease_time")),
    }


def _option_order(given: Mapping[str, Any]) -> dict[str, Any]:
    """What the script server_option needs."""
    option, value = _entered(given, "option"), _entered(given, "value")
    if option == "dns":
        return {"option": option, "dns": ips(value, "The DNS server")}
    if option == "domain":
        return {"option": option, "domain": domain_name(value)}
    if option == "search":
        return {"option": option, "search": search_list(value)}
    raise ValueError("Choose the option dns, domain or search.")


def _new_scope(given: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    network = new_network(_entered(given, "network"))
    order = _scope_order(given, network)
    order |= {"mask": str(network.netmask), "active": given.get("active") not in (False, "false")}
    return str(network.network_address), order


def _reservation_order(given: Mapping[str, Any], network: IPv4Network | None) -> dict[str, Any]:
    address, what = _entered(given, "address"), "The address"
    return {
        "address": usable(address, network, what) if network else ip(address, what),
        "client": client_id(_entered(given, "client")),
        "name": plain(_entered(given, "hostname"), "a name", required=True),
        "description": plain(_entered(given, "description"), "the description"),
    }


def _as_json(found: list[Address]) -> str:
    text = json.dumps([a.model_dump(include={"address", "client", "reserved"}) for a in found])
    if len(text) > MAX_REMOVE:
        raise ValueError("Select fewer addresses at once.")
    return text


def _text(exc: Exception) -> str:
    """What went wrong, for the user."""
    if isinstance(exc, TimeoutError):
        return "The server did not answer in time."
    if isinstance(exc, DhcpError | OSError | ValueError):
        return str(exc)
    # Not the text: a library could put a secret in it.
    return f"Something went wrong ({type(exc).__name__})."


PLUGIN = MsftDhcpPlugin
