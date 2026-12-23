from __future__ import annotations

import pytest

from majakka.core.location import LocationKind, read_location


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Springfield, IL", LocationKind.CITY),
        ("St. Louis, MO", LocationKind.CITY),
        ("39.78, -89.65", LocationKind.COORDINATES),
        ("39.78 -89.65", LocationKind.COORDINATES),
        ("39.78\u00b0 N, 89.65\u00b0 W", LocationKind.COORDINATES),
        ("SPI", LocationKind.AIRPORT),
        ("KSPI", LocationKind.AIRPORT),
        ("86GGQ8XX+XX", LocationKind.PLUS_CODE),
        ("Q8XX+XX Springfield", LocationKind.PLUS_CODE),
        ("lab", LocationKind.TEXT),
        ("Rack 3, room B", LocationKind.TEXT),
        ("91, 200", LocationKind.TEXT),
    ],
)
def test_forms_of_a_location_are_recognised(text: str, kind: LocationKind) -> None:
    found = read_location(text)
    assert found is not None and found.kind is kind


def test_what_a_location_holds() -> None:
    south_west = read_location("33.9\u00b0 S, 151.2\u00b0 W")
    assert south_west and (south_west.latitude, south_west.longitude) == (-33.9, -151.2)
    short = read_location("Q8XX+XX Springfield")
    assert short and (short.code, short.near) == ("Q8XX+XX", "Springfield")
    assert read_location("  ") is None
