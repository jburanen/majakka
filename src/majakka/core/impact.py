"""What stops when a host restarts, from what the plugins that use it know to run on it: see
plugins/linked.py. Nothing is stored: plugins answer from what they last read."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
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
)
from majakka.log import get_logger

log = get_logger(__name__)

TIMEOUT = 3  # seconds for one plugin: it is to answer from what it has
WAIT, WAIT_LONG = 2, 10  # seconds for DNS: for a page, and for a job


@dataclass(frozen=True)
class Known:
    """An item on a host, for its settings and details."""

    plugin_id: str
    item: LinkedItem
    host: Host | None  # that it is itself
    depth: int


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

    async def items(self, host: Host, wait: float = WAIT) -> list[Known]:
        """All that runs on the host itself, also what is stopped now, each followed by its
        parts."""
        found: list[Known] = []
        hosts = [h for h in self._hosts() if h.id != host.id]
        all_items = {i: await self._ask(i, host) for i in self._users(host)}
        ips = await self._addresses([i for its in all_items.values() for i in its], hosts, wait)
        for plugin_id, items in all_items.items():
            ids = {i.id for i in items}
            parts: dict[str, list[LinkedItem]] = {}
            for i in items:
                parts.setdefault(i.parent if i.parent in ids else "", []).append(i)
            waiting = [(i, 0) for i in reversed(parts.pop("", []))]
            while waiting:
                item, depth = waiting.pop()
                found.append(Known(plugin_id, item, _host_of(item, hosts, ips), depth))
                waiting += [(p, depth + 1) for p in reversed(parts.pop(item.id, []))]
        return found

    async def tree(self, host: Host, can_read: Callable[[str], bool]) -> list[Known]:
        """All that runs on the host, and on the hosts that run on it, each of those below the item
        that it is. ``can_read``: whether to show the items of a plugin, and what is below them."""
        contents: dict[str, list[Known]] = {}
        level = [host]
        while level:  # each host once: they can be on each other, if names mislead
            found = await asyncio.gather(*(self.items(h) for h in level))
            for h, items in zip(level, found, strict=True):
                contents[h.id] = [k for k in items if can_read(k.plugin_id)]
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
        found = [
            ItemBackups(k.plugin_id, place, k.host.id, k.item.backups)
            for place in self._hosts()
            for k in await self.items(place, WAIT_LONG)
            if k.host and k.item.backups is not None
        ]
        hosts = self._hosts()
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
