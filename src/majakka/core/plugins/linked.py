"""What runs on a host, such as virtual machines and containers. Part of the public plugin API
(since 8.4).

A plugin says what it knows to run on a host with ``Plugin.linked_items()``. Core puts that
together, and finds the items that are hosts in Majakka themselves. So any plugin can ask with
``ctx.impact(host)`` what else stops when the host restarts, whichever plugins know of it.
"""

from __future__ import annotations

from collections import Counter
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field, model_validator

from majakka.core.plugins.panels import Href

MAX_LINES = 200  # of Impact.lines()


class Place(BaseModel):
    """Where an item of Plugin.other_items() runs, as far as its plugin can tell: core finds the
    host and the item that it is in, such as a container, whichever plugin knows that one (since
    plugin API 9.12). Without ``host`` and ``item``, by what answers at the address."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    address: str = ""  # the name or IP address at which Majakka reaches it
    port: int = Field(default=0, ge=0, le=65535)  # there
    host: str = ""  # the id of its host, if a user chose it
    item: str = ""  # the name of the item that it is in, such as a container, if a user said so


class LinkedItem(BaseModel):
    """Something that runs on a host, and stops while the host restarts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=500)  # the plugin's own, unique on the host
    kind: str = Field(min_length=1, max_length=40)  # for people, one of them: "Docker project"
    name: str = Field(min_length=1, max_length=200)
    running: bool = True  # one that does not run now is not affected
    parent: str = ""  # the id of the item it is part of, such as the project of a container
    href: Href | None = None  # its page in Majakka
    # Only for what has an OS of its own, so that it may be a host in Majakka too: the names and
    # addresses that it has. Core looks for the host.
    names: tuple[str, ...] = ()
    addresses: tuple[str, ...] = ()
    # How many backups or snapshots of it run on a schedule, as the plugin knows: 0 if none, and
    # None if that is not known. If it is a host in Majakka, they count as its backups. For plugins
    # with DataPoint.BACKUPS in their manifest's enriches (since plugin API 8.10).
    backups: int | None = Field(default=None, ge=0)
    # The network interfaces of the host that it is on, by their LinkedInterface.id, such as
    # "vmbr0" (since plugin API 9.10).
    networks: tuple[str, ...] = ()
    # For what can have the items of other plugins in it, such as a container (since plugin API
    # 9.12). See Place. The TCP ports of the host at which it answers, and the names that others in
    # its own network reach it by.
    ports: tuple[int, ...] = ()
    aliases: tuple[str, ...] = ()
    # Only in Plugin.other_items(): it runs on a host, but its plugin does not know which one. It is
    # then among the items there, with its parts (since plugin API 9.12).
    at: Place | None = None

    @model_validator(mode="after")
    def _no_host_itself(self) -> LinkedItem:
        if self.at and (self.names or self.addresses or self.backups is not None):
            raise ValueError("an item with 'at' cannot be a host: no names, addresses or backups")
        return self


class LinkedInterface(BaseModel):
    """A network interface of a host, such as a bridge, for the Topology page (since plugin API
    9.10)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=200)  # the plugin's own, unique on the host
    kind: str = Field(min_length=1, max_length=40)  # for people, one of them: "network bridge"
    name: str = Field(min_length=1, max_length=200)
    active: bool = True
    on: tuple[str, ...] = ()  # the ids of those that it uses, such as the ports of a bridge
    href: Href | None = None  # its page in Majakka


class LinkedHost(NamedTuple):
    """The host in Majakka that an item is itself (since plugin API 9.6)."""

    id: str
    name: str


class Placed(NamedTuple):
    """What core found for a Place (since plugin API 9.12)."""

    host: LinkedHost
    item: LinkedItem | None  # that it is in. None: on the host itself, or that is not known


class AffectedItem(BaseModel):
    """An item in the impact of a restart."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str
    name: str
    plugin: str  # the id of the plugin that knows of it
    href: Href | None = None
    host: str = ""  # the id of the host that it is itself, if Majakka has it
    host_name: str = ""
    depth: int = 0  # 0: on the host itself. More: part of, or on, the last one with one less


class Impact(BaseModel):
    """What else stops when a host restarts: all that runs on it, also on the hosts among that."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[AffectedItem, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.items)

    @property
    def summary(self) -> str:
        """Such as "2 Docker projects, 1 Docker container", or "" if nothing is known."""
        kinds = Counter(i.kind for i in self.items)
        return ", ".join(f"{n} {kind}{'' if n == 1 else 's'}" for kind, n in kinds.items())

    def lines(self, longest: int = MAX_LINES) -> list[str]:
        """One for each item, indented below what it is on."""
        found = []
        for i in self.items[:longest]:
            itself = f" (host {i.host_name})" if i.host else ""
            found.append(f"{'  ' * i.depth}{i.kind} {i.name}{itself}")
        if len(self.items) > longest:
            found.append(f"and {len(self.items) - longest} more")
        return found


async def _no_impact(host: object) -> Impact:
    """Used where there is no core, such as in a plugin's own tests."""
    return Impact()


async def _no_host(item: LinkedItem) -> str:
    """The same."""
    return ""


async def _no_linked_host(item: LinkedItem) -> LinkedHost | None:
    """The same."""
    return None


async def _no_place(place: Place) -> Placed | None:
    """The same."""
    return None
