"""The hosts on a map: grouped by where they are, from their physical location (see
location.py and geodata.py), with whether they answer to a ping."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from majakka.core.geodata import locate
from majakka.core.location import read_location
from majakka.core.models import Host

UP, DOWN, UNKNOWN = "up", "down", "unknown"


@dataclass
class MapPlace:
    latitude: float
    longitude: float
    label: str  # the location as the first host has it
    hosts: list[Host] = field(default_factory=list)

    @property
    def status(self) -> str:
        """Down if one host does not answer, up if one does, unknown if none is pinged."""
        pings = {h.facts.get("ping") for h in self.hosts}
        return DOWN if DOWN in pings else UP if UP in pings else UNKNOWN


@dataclass
class HostMap:
    places: list[MapPlace]
    unplaced: list[Host]  # with a location that is not on the map, such as free text


def host_map(hosts: Iterable[Host]) -> HostMap:
    """Hosts at the same point share a place. Those without a location are left out."""
    places: dict[tuple[float, float], MapPlace] = {}
    unplaced = []
    for host in sorted(hosts, key=lambda h: h.name.lower()):
        if not host.location:
            continue
        point = locate(read_location(host.location))
        if point is None:
            unplaced.append(host)
            continue
        key = (round(point.latitude, 4), round(point.longitude, 4))
        place = places.setdefault(key, MapPlace(*key, label=host.location))
        place.hosts.append(host)
    return HostMap(list(places.values()), unplaced)
