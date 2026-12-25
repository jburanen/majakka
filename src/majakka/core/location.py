"""Where a host is: free text, in which some forms are recognised for later use, such as on a
map. Only the text is kept; what it is is worked out from it each time. Case does not matter."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

MAX_LOCATION = 200


class LocationKind(StrEnum):
    CITY = "city"  # City, ST
    COORDINATES = "coordinates"  # latitude and longitude
    AIRPORT = "airport"  # an IATA or ICAO code
    PLUS_CODE = "plus_code"  # an Open Location Code
    TEXT = "text"  # anything else


LABELS = {
    LocationKind.CITY: "City and state",
    LocationKind.COORDINATES: "Latitude and longitude",
    LocationKind.AIRPORT: "Airport code",
    LocationKind.PLUS_CODE: "Plus code",
    LocationKind.TEXT: "Free text",
}


@dataclass(frozen=True)
class Location:
    text: str  # as it was entered
    kind: LocationKind
    latitude: float | None = None
    longitude: float | None = None
    code: str = ""  # of the airport, or the plus code
    city: str = ""
    state: str = ""
    near: str = ""  # the place after a short plus code, as "CWC8+R9 Mountain View"

    @property
    def label(self) -> str:
        return LABELS[self.kind]


_NUMBER = r"[+-]?\d{1,3}(?:\.\d+)?"
# 37.7749, -122.4194 or 37.7749 -122.4194, or 37.7749° N, 122.4194° W
_DEGREES = re.compile(
    rf"({_NUMBER})\s*°?\s*([NS])?\s*[,;\s]\s*({_NUMBER})\s*°?\s*([EW])?", re.IGNORECASE
)
_OLC = "23456789CFGHJMPQRVWX"
_FULL_CODE = re.compile(rf"[{_OLC}]{{8}}\+[{_OLC}]{{2,3}}", re.IGNORECASE)
_SHORT_CODE = re.compile(rf"([{_OLC}]{{4,6}}\+[{_OLC}]{{2,3}})(?:[\s,]+(.+))?", re.IGNORECASE)
# In capitals, any code; in lower case, only one that is in the table of airports.
_AIRPORT = re.compile(r"[A-Za-z]{3,4}")
_CITY = re.compile(r"([^\W\d_][^,\d]*?)\s*,\s*([A-Za-z]{2})")
# The states, DC and the territories, so that "Rack, ab" is no city.
STATES = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM "
    "NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR GU VI AS MP".split()
)


def _known_airport(code: str) -> bool:
    from majakka.core.geodata import airport  # it reads this module

    return airport(code) is not None


def read_location(text: str) -> Location | None:
    """What the text is, or None if it is empty."""
    text = " ".join(text.split())
    if not text:
        return None
    if found := _DEGREES.fullmatch(text):
        lat, ns, lon, ew = found.groups()
        latitude = float(lat) * (-1 if (ns or "").upper() == "S" else 1)
        longitude = float(lon) * (-1 if (ew or "").upper() == "W" else 1)
        signed = (ns and lat.startswith(("-", "+"))) or (ew and lon.startswith(("-", "+")))
        if abs(latitude) <= 90 and abs(longitude) <= 180 and not signed:
            return Location(text, LocationKind.COORDINATES, latitude, longitude)
    if _FULL_CODE.fullmatch(text):
        return Location(text, LocationKind.PLUS_CODE, code=text.upper())
    if found := _SHORT_CODE.fullmatch(text):
        return Location(
            text, LocationKind.PLUS_CODE, code=found[1].upper(), near=(found[2] or "").strip()
        )
    if _AIRPORT.fullmatch(text) and (text.isupper() or _known_airport(text)):
        return Location(text, LocationKind.AIRPORT, code=text.upper())
    if (found := _CITY.fullmatch(text)) and found[2].upper() in STATES:
        return Location(text, LocationKind.CITY, city=found[1], state=found[2].upper())
    return Location(text, LocationKind.TEXT)


def check_location(text: str) -> str:
    """As it is kept. Raises ValueError."""
    text = " ".join(text.split())
    if len(text) > MAX_LOCATION or not text.isprintable():
        raise ValueError(f"enter a location of up to {MAX_LOCATION} characters")
    return text
