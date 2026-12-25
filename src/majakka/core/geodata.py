"""Where on Earth a host's location is, worked out offline: from coordinates, a plus code, or the
tables in place_tables/ of US places and of airports (both public domain, see
scripts/build_geodata.py). Nothing is looked up on the internet."""

from __future__ import annotations

import gzip
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from majakka.core.location import Location, LocationKind, read_location

DATA = Path(__file__).with_name("place_tables")


@dataclass(frozen=True)
class Point:
    latitude: float
    longitude: float
    name: str = ""  # of the place or airport, if it was found in a table


def _key(name: str) -> str:
    """For looking up a city: "Saint Paul", "st paul" and "St. Paul" are the same."""
    words = name.lower().replace(".", "").split()
    return " ".join("st" if w == "saint" else w for w in words)


@cache
def _places() -> dict[tuple[str, str], Point]:
    found: dict[tuple[str, str], Point] = {}
    with gzip.open(DATA / "places.tsv.gz", "rt", encoding="utf-8") as f:
        for line in f:
            name, state, lat, lon = line.rstrip("\r\n").split("\t")
            point = Point(float(lat), float(lon), f"{name}, {state}")
            found.setdefault((_key(name), state), point)
    return found


@cache
def _airports() -> dict[str, Point]:
    found: dict[str, Point] = {}
    with gzip.open(DATA / "airports.tsv.gz", "rt", encoding="utf-8") as f:
        for line in f:
            code, lat, lon, name = line.rstrip("\r\n").split("\t")
            found[code] = Point(float(lat), float(lon), name)
    return found


def city(name: str, state: str) -> Point | None:
    return _places().get((_key(name), state.upper()))


def airport(code: str) -> Point | None:
    return _airports().get(code.upper())


# ------------------------------------------------------------------ plus codes
# Open Location Code, https://github.com/google/open-location-code: pairs of digits of base 20
# for latitude and longitude, then a grid of 4 by 5 for each digit after the tenth.
_OLC = "23456789CFGHJMPQRVWX"
_PAIRS = (20.0, 1.0, 0.05, 0.0025, 0.000125)
_SEPARATOR = 8  # where "+" is in a full code


def _encode_pairs(latitude: float, longitude: float, digits: int) -> str:
    """The first ``digits`` digits, an even number up to 8, of the full code of a point."""
    lat = min(max(latitude, -90.0), 90.0 - 1e-9) + 90
    lon = (longitude + 180) % 360
    code = ""
    for res in _PAIRS[: digits // 2]:
        d, e = int(lat // res), int(lon // res)
        lat, lon = lat - d * res, lon - e * res
        code += _OLC[d] + _OLC[e]
    return code


def _decode_full(code: str) -> Point:
    """The centre of the area of a full code."""
    digits = code.upper().replace("+", "").rstrip("0")
    lat = lon = 0.0
    lat_res = lon_res = 20.0
    for n, ch in enumerate(digits):
        value = _OLC.index(ch)
        if n < 10:
            res = _PAIRS[n // 2]
            if n % 2 == 0:
                lat += value * res
            else:
                lon += value * res
            lat_res = lon_res = res
        else:
            lat_res, lon_res = lat_res / 5, lon_res / 4
            lat += (value // 4) * lat_res
            lon += (value % 4) * lon_res
    return Point(lat - 90 + lat_res / 2, lon - 180 + lon_res / 2)


def _recover(short: str, near: Point) -> Point:
    """The full code nearest to ``near`` that ends in ``short``, as the specification says."""
    padding = _SEPARATOR - short.index("+")
    resolution = 20.0 ** (2 - padding / 2)
    half = resolution / 2
    found = _decode_full(_encode_pairs(near.latitude, near.longitude, padding) + short)
    lat, lon = found.latitude, found.longitude
    if near.latitude + half < lat and lat - resolution >= -90:
        lat -= resolution
    elif near.latitude - half > lat and lat + resolution <= 90:
        lat += resolution
    if near.longitude + half < lon:
        lon -= resolution
    elif near.longitude - half > lon:
        lon += resolution
    return Point(lat, (lon + 180) % 360 - 180)


def _named(place: Location | None) -> Point | None:
    if place is None:
        return None
    if place.kind is LocationKind.CITY:
        return city(place.city, place.state)
    if place.kind is LocationKind.AIRPORT:
        return airport(place.code)
    return None


def locate(place: Location | None) -> Point | None:
    """Where it is, or None: free text, or a city, airport or the place after a short plus code
    that is not in the tables."""
    if place is None:
        return None
    if place.kind is LocationKind.COORDINATES:
        assert place.latitude is not None and place.longitude is not None
        return Point(place.latitude, place.longitude)
    if place.kind is LocationKind.PLUS_CODE:
        if place.code.index("+") == _SEPARATOR:
            return _decode_full(place.code)
        near = _named(read_location(place.near))
        return _recover(place.code, near) if near else None
    return _named(place)
