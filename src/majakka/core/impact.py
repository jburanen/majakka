"""What stops when a host restarts, from what the plugins that use it know to run on it: see
plugins/linked.py. Nothing is stored: plugins answer from what they last read."""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from majakka.core.models import Host
from majakka.core.plugins.base import Plugin
from majakka.core.plugins.linked import AffectedItem, Impact, LinkedItem
from majakka.log import get_logger

log = get_logger(__name__)

TIMEOUT = 3  # seconds for one plugin: it is to answer from what it has


@dataclass(frozen=True)
class Known:
    """An item on a host, for its settings page."""

    plugin_id: str
    item: LinkedItem
    host: Host | None  # that it is itself
    depth: int


class ImpactService:
    def __init__(
        self,
        users: Callable[[Host], list[str]],
        plugin: Callable[[str], Plugin | None],
        hosts: Callable[[], list[Host]],
    ) -> None:
        """``users``: the ids of the plugins that use a host now."""
        self._users = users
        self._plugin = plugin
        self._hosts = hosts

    async def items(self, host: Host) -> list[Known]:
        """All that runs on the host itself, also what is stopped now, each followed by its
        parts."""
        found: list[Known] = []
        hosts = [h for h in self._hosts() if h.id != host.id]
        for plugin_id in self._users(host):
            items = await self._ask(plugin_id, host)
            ids = {i.id for i in items}
            parts: dict[str, list[LinkedItem]] = {}
            for i in items:
                parts.setdefault(i.parent if i.parent in ids else "", []).append(i)
            waiting = [(i, 0) for i in reversed(parts.pop("", []))]
            while waiting:
                item, depth = waiting.pop()
                found.append(Known(plugin_id, item, _host_of(item, hosts), depth))
                waiting += [(p, depth + 1) for p in reversed(parts.pop(item.id, []))]
        return found

    async def _ask(self, plugin_id: str, host: Host) -> list[LinkedItem]:
        plugin = self._plugin(plugin_id)
        if plugin is None:
            return []
        try:
            async with asyncio.timeout(TIMEOUT):
                return list(await plugin.linked_items(host))
        except Exception as exc:  # noqa: BLE001 - what the other plugins know still counts
            log.error("impact.plugin_failed", plugin=plugin_id, host=host.id, error=repr(exc))
            return []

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


def _host_of(item: LinkedItem, hosts: Iterable[Host]) -> Host | None:
    """The host that the item is itself: with one of its addresses, or else its name. None if that
    fits more than one."""
    addresses = {a.strip().lower() for a in item.addresses}
    hosts = list(hosts)
    same = [h for h in hosts if h.connection.address.lower() in addresses]
    if not same:
        same = [h for h in hosts if any(_same_name(n, o) for n in item.names for o in _names(h))]
    return same[0] if len(same) == 1 else None


def _names(host: Host) -> list[str]:
    address = host.connection.address
    return [host.name] if _is_ip(address) else [host.name, address]


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _same_name(a: str, b: str) -> bool:
    """Equal, or one is the short form of the other: "web01" and "web01.example.lan"."""
    a, b = a.strip().lower(), b.strip().lower()
    if not a or not b:
        return False
    return a == b or a.startswith(f"{b}.") or b.startswith(f"{a}.")
