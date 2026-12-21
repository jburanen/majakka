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
from .checks import Checks, addresses
from .server import (
    MAX_TTL,
    MAX_VALUE,
    TYPES,
    DnsError,
    Entry,
    Identity,
    ServerState,
    Zone,
    change,
    entry_name,
    entry_value,
    identity,
    in_order,
    new_zone,
    read,
)

INTERVAL = 60  # seconds between rounds of pings
IDLE = 5  # seconds until it looks again whether there is something to ping
JUST = 5  # seconds in which a job that a button started should have begun
MAX_REMOVE = 20_000  # characters of input for one job
SCOPES = {"domain": "Domain", "forest": "Forest", "file": ""}
UPDATES = {"none": "None", "secure": "Secure", "any": "NonsecureAndSecure"}
SECURE_NEEDS_AD = "Only a zone in Active Directory can have secure updates."
SOA_STAYS = "The SOA entry belongs to the zone, and cannot be removed."

_ZONE = InputField(
    name="domain", label="Zone", required=True, placeholder="example.lan", max_length=253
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
    return InputField(name="ping", label="Ping it", type=FieldType.BOOL, default=default)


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
        icon='<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.5 3.5 6 3.5 9s-1 6.5-3.5 '
        '9c-2.5-2.5-3.5-6-3.5-9s1-6.5 3.5-9z"/>',
        version="0.1.0",
        author="Majakka contributors",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/msft_dns",
        description="View, add, change and remove the zones and entries of Windows DNS servers, "
        "and see which entries answer to ping.",
        tier=PluginTier.CORE,
        api_version="6.13",
        uses_hosts=True,
        default_tag="msft-dns",
        refresh=RefreshSpec(action="list"),
        sidebar=True,
        settings=[
            InputField(
                name="ping",
                label="Ping the entries",
                type=FieldType.BOOL,
                default=True,
                help="Majakka pings what the entries point to, once a minute. While this is on, "
                "you can turn it off for single zones and entries on the pages of the plugin.",
            )
        ],
        actions=[
            _action(
                "list",
                "Read the zones and entries",
                "Read all zones of the DNS server, and their entries.",
                workflow=True,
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
                        label="Keep it in",
                        type=FieldType.SELECT,
                        choices=pages.STORAGE,
                        default="file",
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
                "remove_zone",
                "Remove a DNS zone",
                "Remove a zone with all of its entries. One in Active Directory is removed from "
                "all DNS servers that have it.",
                inputs=[_ZONE],
            ),
            ActionSpec(
                short_name="open",
                name="Open an entry",
                description="Go to the page to change an entry. Changes nothing by itself.",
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
        pages=[PageSpec(id="zone", title="Zone"), PageSpec(id="entry", title="Edit entry")],
        panels=[
            PanelSpec(
                id="zones",
                title="Zones",
                description="The zones of your Windows DNS servers, and how many of their entries "
                "answer to ping.",
                min_width=400,
                width=12,
                height=5,
                refresh_seconds=15,
                actions=["remove_zone", "ping_on", "ping_off"],
            ),
            PanelSpec(
                id="servers",
                title="DNS servers",
                description="Your Windows DNS servers, to read them again.",
                min_width=300,
                width=4,
                height=4,
                refresh_seconds=15,
                actions=["list"],
            ),
            PanelSpec(
                id="add_zone",
                title="Add a zone",
                description="Create a forward or reverse zone.",
                min_width=300,
                width=8,
                height=4,
                dashboard=False,
                actions=["add_zone"],
            ),
            PanelSpec(
                id="entries",
                title="Entries",
                description="The entries of a zone.",
                page="zone",
                min_width=480,
                width=12,
                height=8,
                refresh_seconds=15,
                actions=["open", "remove_entries", "ping_on", "ping_off"],
            ),
            PanelSpec(
                id="add_entry",
                title="Add an entry",
                description="Add an entry to the zone.",
                page="zone",
                min_width=300,
                width=12,
                height=4,
                actions=["add_entry"],
            ),
            PanelSpec(
                id="entry",
                title="Entry",
                description="Change an entry.",
                page="entry",
                min_width=300,
                width=12,
                height=5,
                actions=["edit_entry"],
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
        """What the browser asks for, like the next two. Raises ValueError with a message."""
        server = next((s for s in servers if s.host.id == given.get("host")), None)
        if server is None:
            raise ValueError("There is no such DNS server.")
        return server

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

    async def _ping_once(self) -> bool:
        """Whether there was anything to ping."""
        if not self._enabled():
            self._checks.forget_results()
            return False
        hosts = self._hosts()
        states = [(h, s) for h in hosts if (s := self._state(h))]
        wanted = {
            address
            for h, state in states
            for z in state.zones
            if self._zone_on(h, z)
            for e in z.entries
            if self._entry_on(h, z, e) and (address := self._address(h, z, e))
        }
        # Only if everything is known: right after a start there are no hosts yet.
        complete = bool(hosts) and len(states) == len(hosts)
        known = {a for h, _ in states for a in self._addresses.get(h.id, {}).values()}
        await self._checks.run(wanted, known if complete else None)
        return bool(wanted)

    async def _ping_regularly(self) -> None:
        while True:
            self._wake.clear()
            found = False
            try:
                found = await self._ping_once()
            except Exception as exc:  # noqa: BLE001 - try again next round
                self.ctx.logger.error("msft_dns.ping_failed", error=repr(exc))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(INTERVAL if found else IDLE):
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
            if order["updates"] == "Secure" and not order["scope"]:
                raise ValueError(SECURE_NEEDS_AD)
            return await self._do(host, zone, action, order, f"Added the zone {zone}.")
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
        if inputs.get("ping", True):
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
        if panel_id == "servers":
            return pages.servers(servers, busy)
        if panel_id == "add_zone":
            return pages.add_zone(servers)
        pings = self._pings()
        if panel_id == "zones":
            return pages.zones(servers, pings, busy)
        try:
            server, zone = self._zone(view, servers)
            if panel_id == "entries":
                return pages.entries(server, zone, pings, busy)
            if panel_id == "add_entry":
                return pages.add_entry(server, zone, pings)
            return pages.entry(server, zone, self._entry(view, zone), pings)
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
            if action == "add_zone":
                inputs = {k: params.get(k, "") for k in ("domain", "storage", "updates")}
                inputs["domain"] = new_zone(inputs["domain"])
                if inputs["updates"] == "secure" and inputs["storage"] == "file":
                    raise ValueError(SECURE_NEEDS_AD)
                return await self._start(action, self._server(params, servers), inputs)
            server, zone = self._zone(params, servers)
            if action == "remove_zone":
                return await self._start(action, server, {"domain": zone.name})
            if not zone.editable:
                raise ValueError(f"The entries of {zone.name} cannot be changed here.")
            if action == "open":
                id = pages.id_of(zone, self._entry(params, zone))
                link = pages.entry_link(server.host, zone.name, id)
                return ActionResult(message="Opened the entry.", href=link)
            if action == "edit_entry":
                return await self._start_edit(server, zone, params)
            if action == "add_entry":
                inputs = _entered(params, zone.name, params.get("type", ""))
            else:
                inputs = {"entries": _as_json(self._chosen(params, zone))}
            return await self._start(action, server, {"domain": zone.name, **inputs})
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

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
            raise ValueError("Enter the TTL.")
        link = pages.zone_link(server.host, zone.name)
        ping = {"ping": new["ping"]} if "ping" in new else {}
        was = pages.identity_of(zone, old)
        now = identity(zone.name, new["hostname"], old.type, new["value"])
        if was == now and new["ttl"] == old.ttl:  # the server has nothing to do
            if ping:
                await self._set_ping(server.host.id, new["ping"], entries=[was])
            return ActionResult(message="Saved.", href=link)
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
        return await self._start("edit_entry", server, inputs, link)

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
        if panel_id == "zones":
            by_key = {
                pages.zone_key(s, z): (s.host.id, z.name)
                for s in servers
                for z in (s.state.zones if s.state else [])
            }
            keys = _keys(params, by_key)
            for host_id, name in (by_key[k] for k in keys):
                await self._set_ping(host_id, on, zones=[name])
            return ActionResult(message=f"{pages.count(len(keys), 'zone', 'zones')} {state}.")
        server, zone = self._zone(params, servers)
        if "selected" not in params:
            await self._set_ping(server.host.id, on, zones=[zone.name])
            return ActionResult(message=f"{zone.name} {state}.")
        found = [pages.identity_of(zone, e) for e in self._chosen(params, zone)]
        await self._set_ping(server.host.id, on, entries=found)
        message = f"{pages.count(len(found), 'entry', 'entries')} {state}"
        if on and not self._zone_on(server.host, zone):
            return ActionResult(message=f"{message} once pings are on for the zone.")
        return ActionResult(message=f"{message}.")


def _keys(params: Mapping[str, str], known: Mapping[str, object]) -> list[str]:
    """The rows that were selected. Raises ValueError."""
    keys = [k for k in params.get("selected", "").split("\n") if k]
    if not keys:
        raise ValueError("Select at least one row.")
    if any(k not in known for k in keys):
        raise ValueError("Some of these are no longer there. Reload the page.")
    return keys


def _entered(params: Mapping[str, str], zone: str, type_: str) -> dict[str, Any]:
    """What was entered in the form of an entry, checked. Raises ValueError."""
    found: dict[str, Any] = {
        "hostname": entry_name(params.get("hostname", ""), zone),
        "type": type_,
        "value": entry_value(type_, params.get("value", ""), zone)[0],
    }
    if ttl := params.get("ttl", "").strip():
        if not (ttl.isascii() and ttl.isdecimal() and len(ttl) < 11 and int(ttl) <= MAX_TTL):
            raise ValueError(f"The TTL is a number of seconds, up to {MAX_TTL}.")
        found["ttl"] = int(ttl)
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
