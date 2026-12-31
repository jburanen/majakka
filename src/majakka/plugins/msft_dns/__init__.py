"""Windows DNS: the zones and entries of Microsoft DNS servers, and whether they answer to ping.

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
from typing import Any

from pydantic import BaseModel

from majakka.core.models import Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    DrawerContent,
    DrawerSpec,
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
    Suggest,
    Suggestion,
)

from . import compare, pages
from .checks import Checks, addresses
from .server import (
    MAX_TTL,
    MAX_VALUE,
    TYPES,
    DnsError,
    Entry,
    Identity,
    ServerState,
    Wrong,
    Zone,
    change,
    entry_name,
    entry_value,
    identity,
    in_order,
    new_zone,
    read,
)

INTERVAL = 60  # seconds between rounds of pings, unless the settings say otherwise
TICK = 5  # seconds until it looks again whether there is something to ping
JUST = 5  # seconds in which a job that a button started should have begun
MAX_REMOVE = 20_000  # characters of input for one job
SCOPES, UPDATES = pages.SCOPES, pages.ALLOWED  # as Windows calls them
KEEP = {"": "As it is"}
# As placeholders: one of each usual type.
_EXAMPLE = """\
@ A 192.0.2.10
www CNAME example.lan
@ MX 10 mail.example.lan
@ TXT v=spf1 mx -all
_ldap._tcp SRV 0 100 389 dc1.example.lan"""
# Actions that only read one zone.
_LOOKS = ("read_zone", "check_zone", "check_entry", "compare_zone")
SOA_STAYS = "The SOA entry belongs to the zone, and cannot be removed."

_ZONE = InputField(
    name="domain",
    label="Zone",
    required=True,
    placeholder="example.lan",
    max_length=253,
    suggest=Suggest.PLUGIN,
)
_NAME = InputField(
    name="hostname", label="Name", placeholder="@", help=pages.NAME_HELP, max_length=253
)
_TYPE = InputField(
    name="type",
    label="Type",
    type=FieldType.SELECT,
    choices={t: t for t in TYPES},
    default="A",
    required=True,
)
_VALUE = InputField(
    name="value", label="Value", required=True, help=pages.VALUE_HELP, max_length=MAX_VALUE
)

_SERVER = InputField(
    name="server",
    label="Server",
    help="The name of a host. Empty: the one that is chosen in the panel DNS servers, or the first "
    "one without that panel.",
    max_length=253,
)


def _ttl(*, required: bool) -> InputField:
    return InputField(
        name="ttl",
        label="TTL (seconds)",
        type=FieldType.NUMBER,
        min=0,
        max=MAX_TTL,
        required=required,
        help="" if required else "Empty: that of the zone.",
    )


def _ping(default: bool | None) -> InputField:
    return InputField(name="ping", label=pages.PING_LABEL, type=FieldType.BOOL, default=default)


def _action(short_name: str, name: str, description: str, **more: Any) -> ActionSpec:
    """One that runs on the DNS servers."""
    given = {"uses_hosts": True, "timeout_seconds": 600, **more}
    return ActionSpec(short_name=short_name, name=name, description=description, **given)


class Off(BaseModel):
    """What is not to be pinged on a server. By default, everything is."""

    zones: set[str] = set()  # in lower case
    entries: set[Identity] = set()


class MsftDnsPlugin(Plugin):
    manifest = PluginManifest(
        id="msft_dns",
        short_name="msft-dns",
        long_name="Windows DNS",
        # A globe on a pyramid of servers, like that of the DNS Manager of Windows.
        icon='<circle cx="12" cy="6.5" r="5"/><path d="M7 6.5h10M12 1.5c2.6 2.8 2.6 7.2 0 10'
        'c-2.6-2.8-2.6-7.2 0-10z"/><path d="M6.5 14h11v4h-11zM12 14v4M2 18h20v4.5H2zM8.7 18v4.5'
        'M15.3 18v4.5"/>',
        version="0.3.3",
        author="Majakka contributors",
        capabilities=[Capability.DNS],
        homepage="https://learn.microsoft.com/en-us/windows-server/networking/dns/dns-overview",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/msft_dns",
        description="View, add, change and remove the zones and entries of Windows DNS servers, "
        "and see which A entries answer to ping.",
        tier=PluginTier.CORE,
        api_version="9.8",
        uses_hosts=True,
        default_tag="msft-dns",
        refresh=RefreshSpec(action="list"),
        sidebar=True,
        group_help={
            "Ping": "Whether the addresses of A entries answer, on the pages of the plugin.",
            "Display": "What the pages of the plugin show.",
        },
        settings=[
            InputField(
                name="ping",
                category="Zones and entries",
                group="Ping",
                label="Ping A entries",
                type=FieldType.BOOL,
                default=True,
                help="Majakka pings the address of each A entry. While this is on, you can turn "
                "it off for single zones and entries on the pages of the plugin.",
            ),
            InputField(
                name="ping_interval",
                category="Zones and entries",
                group="Ping",
                label="Ping interval in seconds",
                type=FieldType.NUMBER,
                default=INTERVAL,
                min=10,
                max=7 * 24 * 3600,
                presets={"1m": 60, "1h": 3600, "6h": 6 * 3600, "24h": 24 * 3600},
                help="How often each address is pinged. New entries are pinged right away.",
            ),
            InputField(
                name="hide_system",
                category="Zones and entries",
                group="Display",
                label="Hide system zones and entries",
                type=FieldType.BOOL,
                default=True,
                help="Show only A and PTR entries, and hide everything of Active Directory: names "
                "that start with _, DomainDnsZones and ForestDnsZones. This only changes what "
                "Majakka shows, and nothing on the server.",
            ),
        ],
        actions=[
            _action(
                "list",
                "Read the zones and entries",
                "Read all zones of the DNS server, and their entries.",
                workflow=True,
                reads_only=True,
            ),
            _action(
                "read_zone",
                "Read a DNS zone",
                "Read the entries of one zone. The output has a line for each, such as "
                "www A 192.0.2.10, so that a condition can compare the zones of two servers.",
                workflow=True,
                reads_only=True,
                inputs=[_ZONE],
            ),
            _action(
                "check_zone",
                "Check that a DNS zone is there",
                "Look for a zone of any kind on the DNS server, also a forwarder. It can also be "
                "a condition of If.",
                workflow=True,
                reads_only=True,
                answers="a DNS zone is there",
                fails_with="must",
                inputs=[
                    _ZONE,
                    InputField(
                        name="must",
                        label="Fail if it is missing",
                        type=FieldType.BOOL,
                        default=True,
                    ),
                ],
            ),
            _action(
                "check_entry",
                "Check that a DNS entry is there",
                "Look for an entry on the DNS server. It can also be a condition of If.",
                workflow=True,
                reads_only=True,
                answers="a DNS entry is there",
                fails_with="must",
                inputs=[
                    *(_ZONE, _NAME, _TYPE),
                    _VALUE.model_copy(
                        update={
                            "required": False,
                            "help": f"{pages.VALUE_HELP} Empty: any value.".strip(),
                        }
                    ),
                    InputField(
                        name="must",
                        label="Fail if it is missing",
                        type=FieldType.BOOL,
                        default=True,
                    ),
                ],
            ),
            _action(
                "compare_zone",
                "Compare a DNS zone with a list",
                "Look whether the zone has the entries of a list. The output is same, or what is "
                "different. It can also be a condition of If.",
                workflow=True,
                reads_only=True,
                answers="a DNS zone is as in a list",
                fails_with="must",
                inputs=[
                    _ZONE,
                    InputField(
                        name="records",
                        label="Entries",
                        required=True,
                        lines=8,
                        max_length=20_000,
                        placeholder=_EXAMPLE,
                        help="One on each line: its name, type and value. @ is the zone itself. "
                        "The TTL does not count.",
                    ),
                    InputField(
                        name="exact",
                        label="The zone may have no other entries",
                        type=FieldType.BOOL,
                        default=False,
                        help="Except for SOA, and the NS entries of the zone itself.",
                    ),
                    InputField(
                        name="must",
                        label="Fail if they are different",
                        type=FieldType.BOOL,
                        default=True,
                    ),
                ],
            ),
            _action(
                "add_entry",
                "Add a DNS entry",
                "Add an entry to a zone of the DNS server.",
                workflow=True,
                inputs=[_ZONE, _NAME, _TYPE, _VALUE, _ttl(required=False), _ping(True)],
            ),
            _action(
                "edit_entry",
                "Change a DNS entry",
                "Change the name, value or TTL of an entry.",
                inputs=[
                    *(_ZONE, _NAME, _TYPE, _VALUE),
                    InputField(name="new_hostname", label="New name", max_length=253),
                    InputField(
                        name="new_value", label="New value", required=True, max_length=MAX_VALUE
                    ),
                    _ttl(required=True),
                    _ping(None),
                ],
            ),
            _action(
                "remove_entry",
                "Remove a DNS entry",
                "Remove the entry with this name, type and value.",
                workflow=True,
                inputs=[_ZONE, _NAME, _TYPE, _VALUE],
            ),
            _action(
                "remove_entries",
                "Remove DNS entries",
                "Remove the selected entries of a zone.",
                inputs=[
                    _ZONE,
                    InputField(
                        name="entries", label="Entries", required=True, max_length=MAX_REMOVE
                    ),
                ],
            ),
            _action(
                "add_zone",
                "Add a DNS zone",
                "Create a primary zone on the DNS server.",
                workflow=True,
                inputs=[
                    _ZONE.model_copy(update={"help": "Or a network, for its reverse zone."}),
                    InputField(
                        name="storage",
                        label="Replicated to",
                        type=FieldType.SELECT,
                        choices=pages.REPLICATION,
                        default="domain",
                    ),
                    InputField(
                        name="updates",
                        label="Dynamic updates",
                        type=FieldType.SELECT,
                        choices=pages.UPDATES,
                        default="none",
                    ),
                ],
            ),
            _action(
                "edit_zone",
                "Change a DNS zone",
                "Change where a primary zone is replicated to, and its dynamic updates. Active "
                "Directory syncs that to the other servers that have the zone.",
                inputs=[
                    _ZONE,
                    InputField(
                        name="storage",
                        label="Replicated to",
                        type=FieldType.SELECT,
                        choices=KEEP | pages.REPLICATION,
                        default="",
                    ),
                    InputField(
                        name="updates",
                        label="Dynamic updates",
                        type=FieldType.SELECT,
                        choices=KEEP | pages.UPDATES,
                        default="",
                    ),
                ],
            ),
            _action(
                "remove_zone",
                "Remove a DNS zone",
                "Remove a zone with all of its entries from the DNS server. Active Directory syncs "
                "that to the other servers that have the zone.",
                inputs=[_ZONE],
            ),
            ActionSpec(
                short_name="ping_on",
                name="Ping zones or entries",
                description="Ping them again after that was turned off.",
            ),
            ActionSpec(
                short_name="ping_off",
                name="Don't ping zones or entries",
                description="Stop pinging them.",
            ),
        ],
        pages=[
            PageSpec(id="zone", title="Zone", about="zone"),
        ],
        drawers=[
            DrawerSpec(id="add_zone", title="Add a zone", button="Add Zone", actions=["add_zone"]),
            DrawerSpec(
                id="zone",
                title="Zone",
                columns=2,
                button="Edit zone",
                icon="pencil",
                page="zone",
                actions=["edit_zone", "remove_zone"],
            ),
            DrawerSpec(
                id="add_entry",
                title="Add an entry",
                button="Add Entry",
                page="zone",
                actions=["add_entry"],
            ),
            DrawerSpec(id="entry", title="Entry", actions=["edit_entry", "remove_entries"]),
        ],
        panels=[
            # The main page: rings about the chosen server, and below them its zones, with the
            # servers beside them.
            *(
                PanelSpec(
                    id=f"{id}_ring",
                    title=title,
                    description=description,
                    min_width=240,
                    width=3,
                    height=2.6667,
                    refresh_seconds=15,
                    shares=["host"],
                    settings=[_SERVER],
                    kind="ring",
                )
                for id, title, description in (
                    ("ping", "Ping results", "How many of the A entries that are pinged answer."),
                    ("types", "Entries by type", "The entries of all zones, by type."),
                    (
                        "zones",
                        "Entries per forward zone",
                        "How many entries each forward zone has.",
                    ),
                    (
                        "reverse_zones",
                        "Entries per reverse zone",
                        "How many entries each reverse zone has.",
                    ),
                )
            ),
            PanelSpec(
                id="zones",
                title="Zones",
                description="The zones of one of your Windows DNS servers, and how many of their "
                "entries answer to ping.",
                min_width=400,
                width=9,
                height=5,
                fit="window",
                refresh_seconds=15,
                shares=["host"],
                settings=[_SERVER],
                multiple=True,
                actions=["ping_on", "ping_off"],
                kind="table",
            ),
            PanelSpec(
                id="servers",
                title="DNS servers",
                description="Your Windows DNS servers, to choose one or read it again.",
                min_width=220,
                width=3,
                height=4,
                fit="height",
                refresh_seconds=15,
                shares=["host"],
                actions=["list"],
            ),
            # The zone page: the entries, and the servers that have the zone beside them.
            PanelSpec(
                id="entries",
                title="Entries",
                description="The entries of a zone.",
                page="zone",
                min_width=480,
                width=8,
                height=8,
                fit="window",
                refresh_seconds=15,
                shares=["host"],
                actions=["remove_entries", "ping_on", "ping_off"],
                kind="table",
            ),
            PanelSpec(
                id="zone_servers",
                title="DNS servers",
                description="The DNS servers that have this zone, to choose one or read it again.",
                page="zone",
                min_width=220,
                width=4,
                height=4,
                fit="height",
                refresh_seconds=15,
                shares=["host"],
                actions=["list"],
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, ServerState] = {}  # by host id; a copy of the cache
        self._addresses: dict[str, dict[str, str]] = {}  # host id -> entry id -> what to ping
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
                self._keep(host_id, ServerState.model_validate(entry.value))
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
    async def suggestions(self, action: str, field: str, hosts: Sequence[Host]) -> list[Suggestion]:
        """The zones of the servers, but not where a new one gets its name."""
        if field != "domain" or action == "add_zone":
            return []
        states = [s for h in hosts if (s := self._states.get(h.id))]
        return [Suggestion(value=z.name) for s in states for z in in_order(s.zones)]

    def _hosts(self) -> list[Host]:
        # Another type of host has no PowerShell, also if the plugin was chosen on it.
        found = [h for h in self.ctx.hosts() if h.connection.transport == "winrm"]
        return sorted(found, key=lambda h: h.name.lower())

    def _state(self, host: Host) -> ServerState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

    def _keep(self, host_id: str, state: ServerState) -> None:
        self._states[host_id] = state
        self._addresses[host_id] = addresses(state)

    def _servers(self) -> list[pages.Server]:
        hide_system = self.ctx.settings().get("hide_system") is not False
        return [
            pages.Server(
                host=h,
                name=name,
                state=self._state(h),
                problem=self._problems.get(h.id, ""),
                failed=self._failed.get(h.id, ""),
                hide_system=hide_system,
            )
            for name, h in pages.labels(self._hosts()).items()
        ]

    @staticmethod
    def _server(given: Mapping[str, str], servers: Iterable[pages.Server]) -> pages.Server:
        """What the browser asks for, like the next two. Raises ValueError with a message."""
        server = next((s for s in servers if s.host.id == given.get("host")), None)
        if server is None:
            raise ValueError("There is no such DNS server.")
        return server

    @staticmethod
    def _shown(view: Mapping[str, str], servers: Sequence[pages.Server]) -> pages.Server:
        """The one that the panels of the main page are about: that of the settings of the panel,
        or else the one that was clicked, or else the first."""
        if wanted := view.get("server", "").strip():
            for s in servers:
                if wanted.casefold() in (s.name.casefold(), s.host.id.casefold()):
                    return s
            raise ValueError(f"There is no DNS server {wanted[:253]}.")
        return next((s for s in servers if s.host.id == view.get("host")), servers[0])

    def _zone(
        self, given: Mapping[str, str], servers: Iterable[pages.Server]
    ) -> tuple[pages.Server, Zone]:
        server = self._server(given, servers)
        if server.state is None:
            raise ValueError(f"{server.name} was not read yet. Refresh it on the main page.")
        name = given.get("zone", "")
        zone = server.state.zone(name)
        if zone is None:
            raise ValueError(f"There is no zone {name[:253]} on {server.name}.")
        if not any(z is zone for z in server.zones):
            raise ValueError(f"{zone.name} is a system zone, and hidden. {pages.HIDDEN}")
        return server, zone

    @staticmethod
    def _entry(given: Mapping[str, str], zone: Zone) -> Entry:
        wanted = given.get("entry")
        found = next((e for e in zone.entries if pages.id_of(zone, e) == wanted), None)
        if found is None:
            raise ValueError("This entry is no longer there. It may have changed.")
        return found

    # ------------------------------------------------------------------ ping
    def _enabled(self) -> bool:
        return self.ctx.settings().get("ping") is not False

    def _interval(self) -> int:
        return int(self.ctx.settings().get("ping_interval", INTERVAL))

    def _zone_on(self, host: Host, zone: Zone) -> bool:
        off = self._off.get(host.id)
        return off is None or zone.name.casefold() not in off.zones

    def _entry_on(self, host: Host, zone: Zone, e: Entry) -> bool:
        off = self._off.get(host.id)
        return off is None or pages.identity_of(zone, e) not in off.entries

    def _address(self, host: Host, zone: Zone, e: Entry) -> str | None:
        return self._addresses.get(host.id, {}).get(pages.id_of(zone, e))

    def _pings(self) -> pages.Pings:
        return pages.Pings(
            enabled=self._enabled(),
            zone_on=self._zone_on,
            entry_on=self._entry_on,
            address=self._address,
            check=self._checks.get,
        )

    async def _ping_once(self, *, only_new: bool = False) -> bool:
        """Whether there is anything to ping. ``only_new``: leave out what has a result."""
        if not self._enabled():
            self._checks.forget_results()
            return False
        servers = self._servers()
        wanted = {
            address
            for s in servers
            for z in s.zones  # what is hidden is not pinged either
            if self._zone_on(s.host, z)
            for e in s.entries(z)
            if self._entry_on(s.host, z, e) and (address := self._address(s.host, z, e))
        }
        # Only if everything is known: right after a start there are no hosts yet.
        complete = bool(servers) and all(s.state for s in servers)
        known = {a for s in servers for a in self._addresses.get(s.host.id, {}).values()}
        await self._checks.run(wanted, known if complete else None, only_new=only_new)
        return bool(wanted)

    async def _ping_regularly(self) -> None:
        """A round per interval. In between, it looks often for new entries and changed settings,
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
                self.ctx.logger.error("msft_dns.ping_failed", error=repr(exc))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(TICK):
                    await self._wake.wait()

    async def _save_off(self, host_id: str, off: Off) -> None:
        if off == self._off.get(host_id, Off()):
            return
        self._off[host_id] = off
        value = {"zones": sorted(off.zones), "entries": sorted(map(list, off.entries))}
        await self.ctx.store.set(f"off:{host_id}", value)
        self._wake.set()

    async def _set_ping(
        self,
        host_id: str,
        on: bool,
        *,
        zones: Iterable[str] = (),
        entries: Iterable[Identity] = (),
    ) -> None:
        off = self._off.get(host_id, Off())
        named, chosen = {z.casefold() for z in zones}, set(entries)
        new = Off(
            zones=off.zones - named if on else off.zones | named,
            entries=off.entries - chosen if on else off.entries | chosen,
        )
        await self._save_off(host_id, new)

    async def _follow(self, host: Host, before: ServerState | None, now: ServerState) -> None:
        """An entry that is not pinged got another value elsewhere, such as by DHCP: the choice
        stays with it, if it is clear which one it is."""
        off = self._off.get(host.id)
        if off is None or not off.entries or before is None:
            return
        old = {pages.identity_of(z, e) for z in before.zones for e in z.entries}
        by_name: dict[tuple[str, str, str], list[Identity]] = {}
        for z in now.zones:
            for e in z.entries:
                i = pages.identity_of(z, e)
                by_name.setdefault(i[:3], []).append(i)
        moved = {
            i: same[0]
            for i in off.entries
            if len(same := by_name.get(i[:3], [])) == 1 and same[0] != i and same[0] not in old
        }
        entries = (off.entries - moved.keys()) | set(moved.values())
        await self._save_off(host.id, Off(zones=off.zones, entries=entries))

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
                if action in _LOOKS:
                    try:
                        return await self._look(action, host, inputs)
                    except Exception as exc:  # noqa: BLE001 - it changes nothing: not on the page
                        return ActionResult(ok=False, message=_text(exc))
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
        problems = [f"{z.name}: {z.problem}" for z in state.zones if z.problem]
        zones = pages.count(len(state.zones), "zone", "zones")
        entries = pages.count(sum(len(z.entries) for z in state.zones), "entry", "entries")
        message = f"{zones}, {entries}."
        if problems:
            message += f" Could not read {pages.count(len(problems), 'zone', 'zones')}."
        return ActionResult(ok=not problems, message=message, output="\n".join(problems))

    async def _look(self, action: str, host: Host, inputs: dict[str, Any]) -> ActionResult:
        """Read a zone now, and say what is in it."""
        name = new_zone(str(inputs["domain"]))
        wanted = compare.listed(name, str(inputs["records"])) if action == "compare_zone" else set()
        async with await self.ctx.transports.open(host) as shell:
            zone = (await self._read(shell, host, name)).zone(name)
        fails = inputs.get("must", True) is True
        if action == "check_zone":  # it is there too if its entries cannot be read
            if zone is None:
                message = f"{host.name} has no zone {name}."
                return ActionResult(
                    ok=not fails, message=message, output=compare.MISSING, answer=False
                )
            message = f"{host.name} has the zone {zone.name} ({zone.kind})."
            return ActionResult(message=message, output=compare.PRESENT, answer=True)
        if zone is None:
            raise ValueError(f"{host.name} has no zone {name}.")
        if zone.problem:  # what is known then is from before
            raise DnsError(f"The zone {zone.name} could not be read: {zone.problem}")
        if not zone.has_entries:
            raise ValueError(f"{zone.name} is a zone without entries of its own on {host.name}.")
        found = compare.rows(zone)
        if action == "read_zone":
            message = f"{zone.name}: {pages.count(len(found), 'entry', 'entries')}."
            return ActionResult(message=message, output=compare.text(found))
        if action == "check_entry":
            type_, value = str(inputs["type"]), str(inputs.get("value") or "")
            entry = str(inputs.get("hostname") or "")
            there = compare.matching(found, zone.name, entry, type_, value)
            if there:
                return ActionResult(
                    message=f"There is {there[0][0]} {type_} {', '.join(r[2] for r in there)}.",
                    output=compare.PRESENT,
                    answer=True,
                )
            others = compare.matching(found, zone.name, entry, type_, "")
            now = f" It has {', '.join(r[2] for r in others)}." if others else ""
            what = f"{entry_name(entry, zone.name)} {type_} {value}".strip()
            message = f"{zone.name} has no entry {what}.{now}"
            return ActionResult(ok=not fails, message=message, output=compare.MISSING, answer=False)
        lines = compare.differences(found, wanted, inputs.get("exact") is True)
        if not lines:
            return ActionResult(
                message=f"{zone.name} is as in the list.", output=compare.SAME, answer=True
            )
        number = pages.count(len(lines), "difference", "differences")
        return ActionResult(
            ok=not fails,
            message=f"{zone.name}: {number}. {lines[0]}",
            output="\n".join(lines),
            answer=False,
        )

    async def _read(self, shell: Any, host: Host, only: str = "") -> ServerState:
        """All zones, or ``only`` this one again if the others are known."""
        before = self._state(host)
        partly = before if only else None
        found = await read(shell, [only] if partly else [])
        for z in found:  # what was read before is better than nothing
            if z.problem and before and (old := before.zone(z.name)):
                z.entries = old.entries
        if partly:
            found += [z for z in partly.zones if z.name.casefold() != only.casefold()]
        state = ServerState(
            address=host.connection.address,
            read_at=partly.read_at if partly else datetime.now(UTC),
            zones=in_order(found),
        )
        await self._follow(host, before, state)
        self._keep(host.id, state)
        self._problems.pop(host.id, None)
        self._wake.set()
        try:
            await self.ctx.cache.set(f"state:{host.id}", state.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("msft_dns.not_cached", host=host.id, error=str(exc))
        return state

    async def _change(self, action: str, host: Host, inputs: dict[str, Any]) -> ActionResult:
        """Everything is checked before the server is asked for anything."""
        zone = str(inputs["domain"]).removesuffix(".")
        if action == "add_zone":
            zone = new_zone(zone)
            order = {"scope": SCOPES[inputs["storage"]], "updates": UPDATES[inputs["updates"]]}
            return await self._do(host, zone, action, order, f"Added the zone {zone}.")
        if action == "edit_zone":
            changed = {}
            if storage := inputs.get("storage"):
                changed["scope"] = SCOPES[storage]
            if updates := inputs.get("updates"):
                changed["updates"] = UPDATES[updates]
            if not changed:
                return ActionResult(message="Nothing to change.")
            return await self._do(host, zone, action, changed, f"Changed the zone {zone}.")
        if action == "remove_zone":
            result = await self._do(host, zone, action, {}, f"Removed the zone {zone}.")
            off, name = self._off.get(host.id, Off()), zone.casefold()
            kept = {i for i in off.entries if i[0] != name}
            await self._save_off(host.id, Off(zones=off.zones - {name}, entries=kept))
            return result
        if action == "add_entry":
            return await self._add(host, zone, inputs)
        if action == "edit_entry":
            return await self._edit(host, zone, inputs)
        if action == "remove_entry":
            name = entry_name(inputs.get("hostname", ""), zone)
            value, _ = entry_value(inputs["type"], inputs["value"], zone)
            wanted = [{"name": name, "type": inputs["type"], "value": value}]
        else:
            wanted = [
                {key: str(e[key]) for key in ("name", "type", "value")}
                for e in json.loads(inputs["entries"])
            ]
        return await self._remove(host, zone, wanted)

    async def _do(
        self,
        host: Host,
        zone: str,
        do: str,
        order: dict[str, Any],
        message: str,
        *,
        on: Iterable[Identity] = (),
        off: Iterable[Identity] = (),
    ) -> ActionResult:
        """Change something, and read the zone again. ``on`` and ``off``: the entries that are
        to be pinged from now on, or not."""
        async with await self.ctx.transports.open(host) as shell:
            await change(shell, do, zone, **order)
            # In this order: an entry can be both the old and the new one.
            await self._set_ping(host.id, True, entries=on)
            await self._set_ping(host.id, False, entries=off)
            message += await self._read_again(shell, host, zone)
        return ActionResult(message=message)

    async def _add(self, host: Host, zone: str, inputs: dict[str, Any]) -> ActionResult:
        name, type_ = entry_name(inputs.get("hostname", ""), zone), inputs["type"]
        value, fields = entry_value(type_, inputs["value"], zone)
        order = {"name": name, "type": type_, "fields": fields, "ttl": inputs.get("ttl")}
        message = f"Added {name} {type_} {value} to {zone}."
        new = [identity(zone, name, type_, value)]
        if type_ != "A" or inputs.get("ping", True):
            return await self._do(host, zone, "add", order, message, on=new)
        return await self._do(host, zone, "add", order, message, off=new)

    async def _edit(self, host: Host, zone: str, inputs: dict[str, Any]) -> ActionResult:
        type_ = inputs["type"]
        old = {"name": inputs.get("hostname", "@"), "type": type_, "value": inputs["value"]}
        name = entry_name(inputs.get("new_hostname", ""), zone)
        value, fields = entry_value(type_, inputs["new_value"], zone)
        order = {"old": old, "name": name, "type": type_, "fields": fields, "ttl": inputs["ttl"]}
        message = f"Changed {old['name']} {type_} {old['value']} to {name} {type_} {value}."
        was, now = (
            identity(zone, old["name"], type_, old["value"]),
            identity(zone, name, type_, value),
        )
        pinged = inputs.get("ping", was not in self._off.get(host.id, Off()).entries)
        if pinged:
            return await self._do(host, zone, "edit", order, message, on=[was, now])
        return await self._do(host, zone, "edit", order, message, on=[was], off=[now])

    async def _remove(
        self, host: Host, zone: str, wanted: Sequence[dict[str, str]]
    ) -> ActionResult:
        if any(w["type"] == "SOA" for w in wanted):
            raise ValueError(SOA_STAYS)
        async with await self.ctx.transports.open(host) as shell:
            answers = await change(shell, "remove", zone, entries=wanted)
            gone = [
                identity(zone, w["name"], w["type"], w["value"])
                for w, a in zip(wanted, answers, strict=True)
                if "removed" in a
            ]
            await self._set_ping(host.id, True, entries=gone)
            note = await self._read_again(shell, host, zone)
        kept = [f"{a['kept']} was not removed: {a['reason']}" for a in answers if "kept" in a]
        lines = [f"Removed {a['removed']}." for a in answers if "removed" in a] + kept
        message = lines[0] if len(lines) == 1 else f"Removed {len(gone)} of {len(lines)} entries."
        if kept and len(lines) > 1:
            message += f" {kept[0]}"
        return ActionResult(ok=not kept, message=message + note, output="\n".join(lines))

    async def _read_again(self, shell: Any, host: Host, zone: str) -> str:
        """After a change. If this fails, the change still counts."""
        try:
            await self._read(shell, host, zone)
        except Exception as exc:  # noqa: BLE001
            self._problems[host.id] = _text(exc)
            return f" Reading the zone again did not work: {self._problems[host.id]}"
        return ""

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        servers = self._servers()
        if not servers:
            return pages.no_hosts()
        busy = self._running > 0 or time.monotonic() - self._pressed < JUST
        pings = self._pings()
        try:
            if panel_id in ("servers", "zones") or panel_id.endswith("_ring"):
                chosen = self._shown(view, servers)
                if panel_id == "servers":
                    return pages.servers(servers, chosen, busy)
                if panel_id == "ping_ring":
                    return pages.ping_ring(chosen, pings, busy)
                if panel_id == "types_ring":
                    return pages.types_ring(chosen, busy)
                if panel_id == "zones_ring":
                    return pages.zones_ring(chosen, "forward", busy)
                if panel_id == "reverse_zones_ring":
                    return pages.zones_ring(chosen, "reverse", busy)
                kinds = {k for k in pages.KINDS if view.get(k) == "true"}
                return pages.zones(chosen, pings, busy, kinds)
            if panel_id == "zone_servers":
                name = view.get("zone", "").casefold()
                having = [(s, z) for s in servers for z in s.zones if z.name.casefold() == name]
                now = next((s for s, _ in having if s.host.id == view.get("host")), None)
                return pages.zone_servers(having, now, busy)
            server, zone = self._zone(view, servers)
            return pages.entries(server, zone, pings, busy)
        except ValueError as exc:
            return pages.message(str(exc), pages.WARNING)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """Check what comes from the browser. Changes on a server are jobs."""
        servers = self._servers()
        try:
            if action in ("ping_on", "ping_off"):
                return await self._switch(panel_id, action == "ping_on", params, servers)
            if action == "list":
                return await self._start(action, self._server(params, servers), {})
            server, zone = self._zone(params, servers)
            if not zone.editable:
                raise ValueError(f"The entries of {zone.name} cannot be changed here.")
            inputs = {"entries": _as_json(self._chosen(params, zone))}
            return await self._start(action, server, {"domain": zone.name, **inputs})
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

    # ------------------------------------------------------------------ drawers
    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        servers = self._servers()
        if not servers:
            raise ValueError(pages.NO_HOSTS)
        if drawer_id == "add_zone":
            return pages.add_zone(self._shown(view, servers), servers)
        server, zone = self._zone(view, servers)
        if drawer_id == "zone":
            return pages.zone(server, zone, self._pings())
        if drawer_id == "add_entry":
            return pages.add_entry(server, zone, self._pings())
        return pages.entry(server, zone, self._entry(view, zone), self._pings())

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """Check what was entered. Changes on a server are jobs."""
        servers = self._servers()
        try:
            if action == "add_zone":
                return await self._start_add_zone(params, servers)
            server, zone = self._zone(params, servers)
            if action == "remove_zone":
                there = "/plugins/msft_dns"  # the page of the zone is about to be empty
                return await self._start(action, server, {"domain": zone.name}, there)
            if action == "edit_zone":
                return await self._start_edit_zone(server, zone, params)
            if not zone.editable:
                raise ValueError(f"The entries of {zone.name} cannot be changed here.")
            if action == "edit_entry":
                return await self._start_edit(server, zone, params)
            if action == "add_entry":
                inputs = _entered(params, zone.name, params.get("type", ""))
            else:
                inputs = {"entries": _as_json([self._entry(params, zone)])}
            return await self._start(action, server, {"domain": zone.name, **inputs})
        except Wrong as exc:
            return ActionResult(ok=False, message="", errors=exc.fields)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

    async def _start_add_zone(
        self, params: Mapping[str, str], servers: Sequence[pages.Server]
    ) -> ActionResult:
        server = self._server(params, servers)
        inputs = {k: params.get(k, "") for k in ("domain", "storage", "updates")}
        try:
            inputs["domain"] = new_zone(inputs["domain"])
        except ValueError as exc:
            raise Wrong({"domain": str(exc)}) from None
        if server.state and server.state.zone(inputs["domain"]):
            raise Wrong({"domain": f"{server.name} has this zone already."})
        return await self._start("add_zone", server, inputs)

    async def _start_edit_zone(
        self, server: pages.Server, zone: Zone, params: Mapping[str, str]
    ) -> ActionResult:
        inputs = {}
        if zone.editable:
            storage, updates = params.get("storage", ""), params.get("updates", "")
            if zone.integrated and storage in SCOPES and SCOPES[storage] != zone.scope:
                inputs["storage"] = storage
            if updates in UPDATES and UPDATES[updates] != zone.updates:
                if updates == "secure" and not zone.integrated:
                    raise Wrong({"updates": "Only zones in Active Directory can have these."})
                inputs["updates"] = updates
        if zone.pingable and "ping" in params:
            await self._set_ping(server.host.id, params["ping"] == "yes", zones=[zone.name])
        if not inputs:
            return ActionResult(message="Saved.")
        return await self._start("edit_zone", server, {"domain": zone.name, **inputs})

    async def _start(
        self, action: str, server: pages.Server, inputs: dict[str, Any], href: str | None = None
    ) -> ActionResult:
        spec = self.manifest.action(action)
        assert spec is not None  # core only passes on what a panel declares
        job = await self.ctx.start_job(action, [server.host], inputs)
        self._pressed = time.monotonic()
        message = f"{spec.name}: started on {server.name}."
        return ActionResult(message=message, job_id=job, href=href)

    async def _start_edit(
        self, server: pages.Server, zone: Zone, params: dict[str, str]
    ) -> ActionResult:
        old = self._entry(params, zone)
        if not old.editable:
            raise ValueError("Majakka cannot change this entry.")
        new = _entered(params, zone.name, old.type)
        if "ttl" not in new:
            raise Wrong({"ttl": "Enter the TTL."})
        ping = {"ping": new["ping"]} if "ping" in new else {}
        was = pages.identity_of(zone, old)
        now = identity(zone.name, new["hostname"], old.type, new["value"])
        if was == now and new["ttl"] == old.ttl:  # the server has nothing to do
            if ping:
                await self._set_ping(server.host.id, new["ping"], entries=[was])
            return ActionResult(message="Saved.")
        inputs = {
            "domain": zone.name,
            "hostname": old.name,
            "type": old.type,
            "value": old.value,
            "new_hostname": new["hostname"],
            "new_value": new["value"],
            "ttl": new["ttl"],
            **ping,
        }
        return await self._start("edit_entry", server, inputs)

    def _chosen(self, params: Mapping[str, str], zone: Zone) -> list[Entry]:
        """The entry of a row, or those that were selected."""
        if "selected" not in params:
            return [self._entry(params, zone)]
        by_key = {pages.entry_key(zone, e): e for e in zone.entries}
        return [by_key[k] for k in _keys(params, by_key)]

    async def _switch(
        self, panel_id: str, on: bool, params: Mapping[str, str], servers: Sequence[pages.Server]
    ) -> ActionResult:
        state = "will be pinged" if on else "will not be pinged"
        server, zone = self._zone(params, servers)
        if panel_id == "zones":
            if not zone.pingable:
                raise ValueError(f"{zone.name} has no A entries to ping.")
            await self._set_ping(server.host.id, on, zones=[zone.name])
            return ActionResult(message=f"{zone.name} {state}.")
        chosen = self._chosen(params, zone)
        found = [e for e in chosen if self._address(server.host, zone, e) is not None]
        if not found:
            raise ValueError("Only A entries are pinged, if their address can be.")
        if not self._zone_on(server.host, zone):
            raise ValueError(f"Pings are off for {zone.name}.")
        await self._set_ping(
            server.host.id, on, entries=[pages.identity_of(zone, e) for e in found]
        )
        if "selected" not in params:
            return ActionResult(message=f"{found[0].name} {found[0].type} {state}.")
        text = f"{pages.count(len(found), 'entry', 'entries')} {state}."
        if left := len(chosen) - len(found):
            text += f" {left} of the selected cannot be pinged."
        return ActionResult(message=text)


def _keys(params: Mapping[str, str], known: Mapping[str, object]) -> list[str]:
    """The rows that were selected. Raises ValueError."""
    keys = [k for k in params.get("selected", "").split("\n") if k]
    if not keys:
        raise ValueError("Select at least one row.")
    if any(k not in known for k in keys):
        raise ValueError("Some of these are no longer there. Reload the page.")
    return keys


def _entered(params: Mapping[str, str], zone: str, type_: str) -> dict[str, Any]:
    """What was entered about an entry, checked. Raises Wrong."""
    found: dict[str, Any] = {"type": type_}
    wrong: dict[str, str] = {}
    try:
        found["hostname"] = entry_name(params.get("hostname", ""), zone)
    except ValueError as exc:
        wrong["hostname"] = str(exc)
    try:
        found["value"] = entry_value(type_, params.get("value", ""), zone)[0]
    except ValueError as exc:
        wrong["value"] = str(exc)
    if ttl := params.get("ttl", "").strip():
        if ttl.isascii() and ttl.isdecimal() and len(ttl) < 11 and int(ttl) <= MAX_TTL:
            found["ttl"] = int(ttl)
        else:
            wrong["ttl"] = f"The TTL is a number of seconds, up to {MAX_TTL}."
    if wrong:
        raise Wrong(wrong)
    if "ping" in params:
        found["ping"] = params["ping"] == "true"
    return found


def _as_json(found: list[Entry]) -> str:
    if any(not e.removable for e in found):
        raise ValueError(SOA_STAYS)
    text = json.dumps([e.model_dump(include={"name", "type", "value"}) for e in found])
    if len(text) > MAX_REMOVE:
        raise ValueError("Select fewer entries at once.")
    return text


def _text(exc: Exception) -> str:
    """What went wrong, for the user."""
    if isinstance(exc, TimeoutError):
        return "The server did not answer in time."
    if isinstance(exc, DnsError | OSError | ValueError):
        return str(exc)
    # Not the text: a library could put a secret in it.
    return f"Something went wrong ({type(exc).__name__})."


PLUGIN = MsftDnsPlugin
