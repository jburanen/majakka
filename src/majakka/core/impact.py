"""What stops when a host restarts, from what the plugins that use it know to run on it: see
plugins/linked.py. Nothing is stored: plugins answer from what they last read."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace

from majakka.core.lookups import Addresses, Lookups, address
from majakka.core.models import Host
from majakka.core.plugins.base import Plugin
from majakka.core.plugins.linked import (
    AffectedItem,
    Impact,
    LinkedHost,
    LinkedInterface,
    LinkedItem,
    Place,
    Placed,
)
from majakka.log import get_logger

log = get_logger(__name__)

TIMEOUT = 3  # seconds for one plugin: it is to answer from what it has
WAIT, WAIT_LONG = 2, 10  # seconds for DNS: for a page, and for a job

Key = tuple[str, str]  # the id of a plugin, and of its item
# In items(): the plugin, its item, what that is in, its depth, and whether what it is in runs.
_Waiting = tuple[str, LinkedItem, Key | None, int, bool]


@dataclass(frozen=True)
class Known:
    """An item on a host, for its settings and details."""

    plugin_id: str
    item: LinkedItem
    host: Host | None  # that it is itself
    depth: int
    above: Key | None = None  # the item that it is part of, or in: also one of another plugin


@dataclass(frozen=True)
class _Resident:
    """An item that its plugin knows, but not where it runs: with what core found."""

    host_id: str
    plugin_id: str
    above: Key | None  # the item of another plugin that it is in
    items: list[LinkedItem]  # itself, and its parts


@dataclass(frozen=True)
class ItemBackups:
    plugin_id: str
    place: Host | None  # where the item runs, such as a hypervisor, if the plugin says so
    host_id: str  # the host that the item is
    count: int


class ImpactService:
    def __init__(
        self,
        users: Callable[[Host], list[str]],
        plugin: Callable[[str], Plugin | None],
        hosts: Callable[[], list[Host]],
        loaded: Callable[[], list[str]] = list,
    ) -> None:
        """``users``: the ids of the plugins that use a host now. ``loaded``: of all plugins."""
        self._loaded = loaded
        self._users = users
        self._plugin = plugin
        self._hosts = hosts
        self._lookups = Lookups()
        self._finding: asyncio.Task[list[_Resident]] | None = None

    async def items(self, host: Host, wait: float = WAIT) -> list[Known]:
        """All that runs on the host itself, also what is stopped now, each followed by its
        parts."""
        found: list[Known] = []
        hosts = [h for h in self._hosts() if h.id != host.id]
        residents, own = await asyncio.gather(self._residents(), self._on(host))
        ips = await self._addresses([i for _, i in own], hosts, wait)
        parts: dict[Key | None, list[tuple[str, LinkedItem]]] = {}

        def add(plugin_id: str, items: Iterable[LinkedItem], otherwise: Key | None) -> None:
            """``otherwise``: what those are in that are part of none of these."""
            items = list(items)
            ids = {i.id for i in items}
            for i in items:
                above = (plugin_id, i.parent) if i.parent in ids else otherwise
                parts.setdefault(above, []).append((plugin_id, i))

        for plugin_id in dict.fromkeys(p for p, _ in own):
            add(plugin_id, (i for p, i in own if p == plugin_id), None)
        there = {(p, i.id) for p, i in own}
        guests: set[Key] = set()
        for r in residents:
            if r.host_id == host.id:
                add(r.plugin_id, r.items, r.above if r.above in there else None)
                guests |= {(r.plugin_id, i.id) for i in r.items}

        def below(above: Key | None, depth: int, on: bool) -> list[_Waiting]:
            return [(p, i, above, depth, on) for p, i in reversed(parts.pop(above, []))]

        waiting = below(None, 0, True)
        while waiting:
            plugin_id, item, above, depth, on = waiting.pop()
            key = (plugin_id, item.id)
            if key in guests and not on:  # its plugin does not know that this stopped
                item = item.model_copy(update={"running": False})
            found.append(Known(plugin_id, item, _host_of(item, hosts, ips), depth, above))
            waiting += below(key, depth + 1, item.running)
        return found

    async def _on(self, host: Host) -> list[tuple[str, LinkedItem]]:
        """What the plugins that use the host say, with their ids."""
        return [(p, i) for p in self._users(host) for i in await self._ask(p, host)]

    # ------------------------------------------------------------------ where items run
    async def _residents(self) -> list[_Resident]:
        """The items of all plugins that say where they are, on any host. Many ask at the same time,
        such as one for each host: they share the answer."""
        if self._finding is None or self._finding.done():
            self._finding = asyncio.create_task(self._find_residents())
        return await asyncio.shield(self._finding)

    async def _find_residents(self) -> list[_Resident]:
        found = []
        for plugin_id in self._loaded():
            items = await self._ask(plugin_id, None)
            for item in items:
                if item.at is None or not (at := await self._place(item.at)):
                    continue
                host, above = at
                key = (above[0], above[1].id) if above else None
                found.append(_Resident(host.id, plugin_id, key, _with_parts(item, items)))
        return found

    async def residents(self, host_ids: Collection[str]) -> set[str]:
        """The ids of the plugins that look after something on these hosts without using them."""
        return {r.plugin_id for r in await self._residents() if r.host_id in host_ids}

    async def place_of(self, place: Place) -> Placed | None:
        found = await self._place(place)
        if found is None:
            return None
        host, above = found
        return Placed(LinkedHost(host.id, host.name), above[1] if above else None)

    async def _place(self, place: Place) -> tuple[Host, tuple[str, LinkedItem] | None] | None:
        """The host, and the item on it with the plugin that knows it. None if that is not certain:

        - the host is the one that the user chose, or the only one at the address;
        - the item there has the name that the user gave, or else the port or the address;
        - without such a host, the address can be a name in a network of containers, on any."""
        hosts = self._hosts()
        at_address = await self._at(place.address, hosts)
        if place.host:
            here = [h for h in hosts if h.id == place.host]
        else:
            here = at_address
        named = place.item or place.address
        found: list[tuple[Host, tuple[str, LinkedItem]]] = []
        for host in here or ([] if place.host else hosts):
            items = await self._on(host)
            its = _called(named, items, stopped=bool(place.item))
            if not its and not place.item and place.port and host in at_address:
                its = [k for k in items if k[1].running and place.port in k[1].ports]
            found += [(host, k) for k in its]
        if len(found) == 1:
            return found[0]
        return (here[0], None) if len(here) == 1 else None

    async def _at(self, name: str, hosts: list[Host]) -> list[Host]:
        """The hosts at an address. Majakka connects to it, so unlike for the name of an item, it is
        no matter if DNS has an address for every name."""
        if not name:
            return []
        ips = await self._lookups.find({name, *(h.connection.address for h in hosts)}, WAIT)
        if own := ips.get(name):
            return [h for h in hosts if own & ips.get(h.connection.address, frozenset())]
        return [h for h in hosts if any(_same_name(name, n) for n in _names(h))]

    async def tree(self, host: Host, can_read: Callable[[str], bool]) -> list[Known]:
        """All that runs on the host, and on the hosts that run on it, each of those below the item
        that it is. ``can_read``: whether to show the items of a plugin, and what is below them."""
        contents: dict[str, list[Known]] = {}
        level = [host]
        while level:  # each host once: they can be on each other, if names mislead
            found = await asyncio.gather(*(self.items(h) for h in level))
            for h, items in zip(level, found, strict=True):
                contents[h.id] = _only(items, can_read)
            below = {k.host.id: k.host for h in level for k in contents[h.id] if k.host}
            level = [h for i, h in below.items() if i not in contents]

        tree: list[Known] = []

        def add(host_id: str, depth: int, on: bool) -> None:
            for k in contents.pop(host_id, []):
                # What was last read on a host that is off now does not run.
                running = on and k.item.running
                item = k.item.model_copy(update={"running": running})
                tree.append(replace(k, item=item, depth=depth + k.depth))
                if k.host:
                    add(k.host.id, depth + k.depth + 1, running)

        add(host.id, 0, True)
        return tree

    async def host_of(self, item: LinkedItem) -> str:
        """The name of the host that an item is itself, or ""."""
        host = await self.linked_host(item)
        return host.name if host else ""

    async def linked_host(self, item: LinkedItem) -> LinkedHost | None:
        hosts = self._hosts()
        host = _host_of(item, hosts, await self._addresses([item], hosts, WAIT))
        return LinkedHost(host.id, host.name) if host else None

    async def knows(self, plugin_id: str, host: Host) -> bool:
        """Whether the plugin uses the host, or one of its items is that host: then it can offer to
        reboot it."""
        if plugin_id in self._users(host):
            return True
        return any(k.plugin_id == plugin_id for _, k in await self.places_of(host))

    async def places_of(self, host: Host, wait: float = WAIT_LONG) -> list[tuple[Host, Known]]:
        """The items that are this host, each with the host that it runs on: such as the virtual
        machine that it is, on a hypervisor."""
        places = [p for p in self._hosts() if p.id != host.id]
        found = await asyncio.gather(*(self.items(p, wait) for p in places))
        return [
            (place, k)
            for place, items in zip(places, found, strict=True)
            for k in items
            if k.host and k.host.id == host.id
        ]

    async def backups(self) -> list[ItemBackups]:
        """The backups of items that are hosts, as the plugins of the hosts they run on know, and
        those that look after them from elsewhere."""
        hosts = self._hosts()
        on = await asyncio.gather(*(self.items(place, WAIT_LONG) for place in hosts))
        found = [
            ItemBackups(k.plugin_id, place, k.host.id, k.item.backups)
            for place, items in zip(hosts, on, strict=True)
            for k in items
            if k.host and k.item.backups is not None
        ]
        others = {i: await self._ask(i, None) for i in self._loaded()}
        ips = await self._addresses([x for its in others.values() for x in its], hosts, WAIT_LONG)
        for plugin_id, items in others.items():
            for item in items:
                host = _host_of(item, hosts, ips) if item.backups is not None else None
                if host and item.backups is not None:
                    found.append(ItemBackups(plugin_id, None, host.id, item.backups))
        return found

    async def _addresses(
        self, items: list[LinkedItem], hosts: list[Host], wait: float
    ) -> dict[str, Addresses]:
        """What DNS says about the addresses of the hosts, and the names of items that have no
        address."""
        if not any(i.names or i.addresses for i in items):
            return {}
        names = {n for i in items if not i.addresses for n in i.names}
        probes = {n: _probe(n) for n in names}
        found = await self._lookups.find(
            {*names, *probes.values(), *(h.connection.address for h in hosts)}, wait
        )
        # A domain can have an address for every name that is not there. That says nothing.
        return found | {n: frozenset() for n, p in probes.items() if found[n] == found[p]}

    async def _ask(self, plugin_id: str, host: Host | None) -> list[LinkedItem]:
        """Its items on the host, or without one, those that are on none."""
        plugin = self._plugin(plugin_id)
        if plugin is None:
            return []
        try:
            async with asyncio.timeout(TIMEOUT):
                if host is None:
                    return list(await plugin.other_items())
                return list(await plugin.linked_items(host))
        except Exception as exc:  # noqa: BLE001 - what the other plugins know still counts
            log.error("impact.plugin_failed", plugin=plugin_id, host=_id(host), error=repr(exc))
            return []

    async def interfaces(self, host: Host) -> dict[str, list[LinkedInterface]]:
        """The network interfaces of the host, by the plugin that knows them."""

        async def ask(plugin_id: str) -> list[LinkedInterface]:
            plugin = self._plugin(plugin_id)
            if plugin is None:
                return []
            try:
                async with asyncio.timeout(TIMEOUT):
                    return list(await plugin.interfaces(host))
            except Exception as exc:  # noqa: BLE001 - what the other plugins know still counts
                log.error("impact.plugin_failed", plugin=plugin_id, host=host.id, error=repr(exc))
                return []

        users = self._users(host)
        return dict(zip(users, await asyncio.gather(*map(ask, users)), strict=True))

    async def of(self, host: Host) -> Impact:
        """What runs now on the host, and on the hosts that run on it."""
        found: list[AffectedItem] = []
        await self._add(host, 0, {host.id}, found)
        return Impact(items=tuple(found))

    async def _add(self, host: Host, depth: int, seen: set[str], found: list[AffectedItem]) -> None:
        stopped_at: int | None = None  # leaves out the parts of what is stopped
        for k in await self.items(host):
            if stopped_at is not None and k.depth > stopped_at:
                continue
            stopped_at = None if k.item.running else k.depth
            if not k.item.running:
                continue
            found.append(
                AffectedItem(
                    kind=k.item.kind,
                    name=k.item.name,
                    plugin=k.plugin_id,
                    href=k.item.href,
                    host=k.host.id if k.host else "",
                    host_name=k.host.name if k.host else "",
                    depth=depth + k.depth,
                )
            )
            if k.host and k.host.id not in seen:  # hosts can be on each other, if names mislead
                seen.add(k.host.id)
                await self._add(k.host, depth + k.depth + 1, seen, found)


def _only(items: list[Known], can_read: Callable[[str], bool]) -> list[Known]:
    """Those of the plugins that the user can read. What is in an item of another one moves up."""
    found: list[Known] = []
    above: list[Known] = []  # what the last one is in, and itself
    for k in items:
        del above[k.depth :]
        if can_read(k.plugin_id):
            found.append(replace(k, depth=sum(can_read(a.plugin_id) for a in above)))
        above.append(k)
    return found


def _with_parts(item: LinkedItem, items: list[LinkedItem]) -> list[LinkedItem]:
    found, ids = [item], {item.id}
    more = True
    while more:
        its = [i for i in items if i.parent in ids and i.id not in ids and i.at is None]
        found += its
        ids |= {i.id for i in its}
        more = bool(its)
    return found


def _called(
    name: str, items: list[tuple[str, LinkedItem]], *, stopped: bool
) -> list[tuple[str, LinkedItem]]:
    """Those that others can be in and that have this name, or else that are reached by it."""
    name = name.strip().lower()
    can = [k for k in items if name and k[1].aliases and (stopped or k[1].running)]
    return [k for k in can if k[1].name.lower() == name] or [
        k for k in can if name in (a.lower() for a in k[1].aliases)
    ]


def _id(host: Host | None) -> str | None:
    return host.id if host else None


def _probe(name: str) -> str:
    """A name in the same domain that nobody has."""
    _, dot, domain = name.partition(".")
    return f"majakka-no-such-name{dot}{domain}"


def _host_of(item: LinkedItem, hosts: Iterable[Host], ips: Mapping[str, Addresses]) -> Host | None:
    """The host that the item is itself, or None if that is not certain. ``ips``: by name, what
    DNS says. In this order:

    - an address of the item is that of the host, or what the name of the host has in DNS;
    - without an address, the same for what the name of the item has in DNS;
    - they have the same name, and their addresses do not say otherwise.
    """
    own = {address(a) for a in item.addresses} - {""}
    in_dns = {ip for n in item.names for ip in ips.get(n, ())}
    hosts = list(hosts)

    def of(host: Host) -> Addresses:
        return ips.get(host.connection.address, frozenset())

    named = [h for h in hosts if any(_same_name(n, o) for n in item.names for o in _names(h))]
    same = [h for h in hosts if of(h) & (own or in_dns)]
    if len(same) > 1:  # such as one address with two ports: the name may tell
        same = [h for h in same if h in named]
    elif not same:
        same = [h for h in named if not (own and of(h))]
    return same[0] if len(same) == 1 else None


def _names(host: Host) -> list[str]:
    where = host.connection.address
    return [host.name] if address(where) else [host.name, where]


def _same_name(a: str, b: str) -> bool:
    """Equal, or one is the short form of the other: "web01" and "web01.example.lan"."""
    a, b = a.strip().lower(), b.strip().lower()
    if not a or not b:
        return False
    return a == b or a.startswith(f"{b}.") or b.startswith(f"{a}.")
