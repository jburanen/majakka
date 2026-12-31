"""How everything is connected: hosts, what runs on them, and their network interfaces. Nothing is
read for it: it puts together what the plugins last read, see plugins/linked.py and impact.py."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel

from majakka.core.impact import ImpactService
from majakka.core.models import Host

Group = Literal["host", "item", "network"]
Status = Literal["up", "down", "unknown"]


class TopologyNode(BaseModel):
    id: str
    group: Group
    kind: str  # for people: "Docker project"
    name: str
    status: Status = "unknown"
    parent: str = ""  # the node that it runs on, or is a part of
    plugin: str = ""  # that knows of it; of a host, that knows where it runs
    href: str = ""


class TopologyLink(BaseModel):
    """A network: from what is on it, or made with it, to the interface."""

    source: str
    target: str


class Topology(BaseModel):
    nodes: list[TopologyNode] = []
    links: list[TopologyLink] = []


def _host_node(host: Host) -> TopologyNode:
    ping = host.facts.get("ping")
    status: Status = "up" if ping == "up" else "down" if ping == "down" else "unknown"
    return TopologyNode(
        id=f"host:{host.id}", group="host", kind="Host", name=host.name, status=status
    )


async def topology(
    impact: ImpactService, hosts: list[Host], can_read: Callable[[str], bool]
) -> Topology:
    """``can_read``: whether to show what a plugin knows. A guest that is a host in Majakka is one
    node: the host, on the one that it runs on."""
    nodes = {n.id: n for n in map(_host_node, hosts)}
    links: list[TopologyLink] = []
    found, networks = await asyncio.gather(
        asyncio.gather(*(impact.items(h) for h in hosts)),
        asyncio.gather(*(impact.interfaces(h) for h in hosts)),
    )

    def above(node: str) -> set[str]:
        out: set[str] = set()
        while node and node not in out:
            out.add(node)
            node = nodes[node].parent
        return out

    for host, items, interfaces in zip(hosts, found, networks, strict=True):
        place = f"host:{host.id}"
        there: dict[tuple[str, str], str] = {}  # (plugin, interface) -> node
        for plugin, cards in interfaces.items():
            if not can_read(plugin):
                continue
            for card in cards:
                node = f"net:{host.id}/{plugin}/{card.id}"
                there[plugin, card.id] = node
                nodes[node] = TopologyNode(
                    id=node,
                    group="network",
                    kind=card.kind,
                    name=card.name,
                    status="up" if card.active else "down",
                    parent=place,
                    plugin=plugin,
                    href=card.href or "",
                )
            links += [
                TopologyLink(source=there[plugin, c.id], target=there[plugin, below])
                for c in cards
                for below in dict.fromkeys(c.on)
                if below != c.id and (plugin, below) in there
            ]
        mine: dict[tuple[str, str], str] = {}  # (plugin, item) -> node
        for k in items:
            if not can_read(k.plugin_id):
                continue
            item = k.item
            parent = mine.get(k.above, place) if k.above else place
            if k.host and (node := f"host:{k.host.id}") in nodes:
                # Hosts can be on each other, if names mislead, and one can be found twice.
                if not nodes[node].parent and node not in above(parent):
                    was = nodes[node]
                    status = was.status if was.status != "unknown" else _status(item.running)
                    more = {"parent": parent, "plugin": k.plugin_id, "status": status}
                    nodes[node] = was.model_copy(update=more | {"kind": f"Host, {item.kind}"})
            else:
                node = f"item:{host.id}/{k.plugin_id}/{item.id}"
                nodes[node] = TopologyNode(
                    id=node,
                    group="item",
                    kind=item.kind,
                    name=item.name,
                    status=_status(item.running),
                    parent=parent,
                    plugin=k.plugin_id,
                    href=item.href or "",
                )
            mine[k.plugin_id, item.id] = node
            links += [
                TopologyLink(source=node, target=there[k.plugin_id, n])
                for n in dict.fromkeys(item.networks)
                if (k.plugin_id, n) in there
            ]
    return Topology(nodes=list(nodes.values()), links=links)


def _status(running: bool) -> Status:
    return "up" if running else "down"
