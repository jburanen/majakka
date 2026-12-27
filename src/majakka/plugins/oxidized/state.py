"""What Majakka last read of Oxidized, and what it says about each node."""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from .api import Stats, a_time
from .source import Row, Source

VERSIONS_AFTER = timedelta(hours=24)  # read the versions again, also if nothing seems to change
_FAILED = {
    "no_connection": "No connection",
    "timelimit": "Took too long",
    "fail": "Failed",
}


class Health(StrEnum):
    OK = "ok"
    LATE = "late"
    FAILED = "failed"
    WAITING = "waiting"


class Node(BaseModel):
    name: str
    group: str = ""
    address: str = ""
    model: str = ""
    status: str = "never"  # of the last run, as Oxidized calls it
    last_run: datetime | None = None
    seconds: float | None = None  # that the last run took
    changed: str = ""  # when the configuration last changed, or "unknown" after a restart

    # From the versions that Oxidized keeps. It makes one only if the configuration changed.
    versions: int | None = None
    first: datetime | None = None
    newest: datetime | None = None
    versions_for: str = ""  # ``changed`` when they were read
    versions_at: datetime | None = None

    stats: Stats | None = None
    last_success: datetime | None = None
    host: str = ""  # the name of the host in Majakka that it is

    @property
    def full_name(self) -> str:
        return f"{self.group}/{self.name}" if self.group else self.name

    @property
    def addresses(self) -> tuple[str, ...]:
        """Without one, Oxidized gives the name in its place."""
        try:
            return (str(ipaddress.ip_address(self.address)),)
        except ValueError:
            return ()

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(n for n in (self.name, self.address) if n and not _is_ip(n)))

    def needs_versions(self, now: datetime) -> bool:
        return (
            self.versions_at is None
            or self.versions_for != self.changed
            or now - self.versions_at > VERSIONS_AFTER
        )


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


class State(BaseModel):
    settings: list[str]  # of the plugin when it was read, to notice others
    read_at: datetime
    server: str = ""  # the name of the host with the file of the nodes
    interval: int | None = None
    source: Source = Field(default_factory=Source)
    nodes: list[Node] = Field(default_factory=list)
    rows: list[Row] = Field(default_factory=list)  # of the file, without its secrets
    note: str = ""  # what could not be read, although the API answers

    def node(self, full_name: str) -> Node | None:
        return next((n for n in self.nodes if n.full_name == full_name), None)

    def row_of(self, full_name: str) -> Row | None:
        """The line of a node. Oxidized can give groups another name (group_map): then the name of
        the node says it, if there is only one."""
        rows = {self.source.full_name(r): r for r in self.rows}
        if full_name in rows:
            return rows[full_name]
        name = full_name.rpartition("/")[2]
        column = self.source.column("name")
        same = [r for r in self.rows if r.get(column) == name]
        alone = sum(n.name == name for n in self.nodes) <= 1
        return same[0] if len(same) == 1 and alone else None

    def not_loaded(self) -> list[str]:
        """Nodes in the file that Oxidized does not have, such as with a model it does not know."""
        known = {n.full_name for n in self.nodes}
        found = [self.source.full_name(r) for r in self.rows]
        names = {n.name for n in self.nodes}
        return [f for f in found if f not in known and f.rpartition("/")[2] not in names]

    def health(self, node: Node) -> Health:
        """Against when it was read, not now: Majakka may not have looked for a while."""
        if node.status == "never":
            return Health.WAITING
        if node.status != "success":
            return Health.FAILED
        if self.interval and node.last_success:
            allowed = timedelta(seconds=2 * self.interval) + timedelta(hours=1)
            if self.read_at - node.last_success > allowed:
                return Health.LATE
        return Health.OK

    def says(self, node: Node) -> str:
        health = self.health(node)
        if health is Health.OK:
            return "The last backup worked"
        if health is Health.LATE:
            return "Late: the last backup worked, but the next one did not come in time"
        if health is Health.WAITING:
            return "In the queue, or not backed up since Oxidized started"
        return _FAILED.get(node.status, node.status.replace("_", " ").capitalize())


def parse_nodes(found: Any) -> list[Node]:
    """/nodes.json. Raises ValueError."""
    if not isinstance(found, list):
        raise ValueError("What answers there is not the API of Oxidized.")
    nodes: dict[str, Node] = {}
    for own in found:
        if not isinstance(own, dict) or not own.get("name"):
            continue
        name = str(own["name"])
        # "group" is "default" for a node without one: the full name tells.
        group = str(own.get("full_name") or name).removesuffix(name).rstrip("/")
        last = own.get("last") if isinstance(own.get("last"), dict) else {}
        assert isinstance(last, dict)
        took = last.get("time")
        node = Node(
            name=name,
            group=group,
            address=str(own.get("ip") or ""),
            model=str(own.get("model") or "").rpartition("::")[2],
            status=str(last.get("status") or "never"),
            last_run=a_time(last.get("end")),
            seconds=float(took) if isinstance(took, int | float) else None,
            changed=str(own.get("mtime") or "unknown"),
        )
        nodes[node.full_name] = node
    return sorted(nodes.values(), key=lambda n: n.full_name.lower())


def carry_over(nodes: list[Node], old: State | None, seen: Mapping[str, datetime]) -> None:
    """What Oxidized forgets when it restarts, or what is only read again if something changed."""
    before = {n.full_name: n for n in old.nodes} if old else {}
    for node in nodes:
        if known := before.get(node.full_name):
            for field in ("versions", "first", "newest", "versions_for", "versions_at", "host"):
                setattr(node, field, getattr(known, field))
            node.stats = known.stats
        settle(node, seen.get(node.full_name))


def settle(node: Node, seen: datetime | None = None) -> None:
    """The last backup that worked, by all that is known."""
    times = [
        node.last_success,
        seen,
        node.newest,
        node.stats.last_success if node.stats else None,
        node.last_run if node.status == "success" else None,
    ]
    node.last_success = max(filter(None, times), default=None)
