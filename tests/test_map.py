from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import READER_PASSWORD, csrf_from, login
from majakka.core.geodata import Point, airport, city, locate
from majakka.core.host_map import host_map
from majakka.core.location import read_location
from majakka.core.models import Connection, Host


def _near(point: Point | None, lat: float, lon: float, within: float = 0.05) -> bool:
    return (
        point is not None
        and abs(point.latitude - lat) < within
        and abs(point.longitude - lon) < within
    )


@pytest.mark.parametrize(
    ("text", "lat", "lon"),
    [
        ("Minneapolis, MN", 44.96, -93.27),
        ("saint paul, MN", 44.95, -93.10),  # St. Paul
        ("Nashville, TN", 36.17, -86.78),  # Nashville-Davidson
        ("Honolulu, HI", 21.32, -157.85),  # Urban Honolulu
        ("MSP", 44.88, -93.22),
        ("KMSP", 44.88, -93.22),
        ("EGLL", 51.47, -0.46),
        ("44.98, -93.27", 44.98, -93.27),
        ("849VCWC8+R9", 37.4221, -122.0841),
        ("CWC8+R9 Mountain View, CA", 37.4221, -122.0841),
        ("86P8XPHP+42", 44.978, -93.265),
        ("minneapolis, mn", 44.96, -93.27),
        ("msp", 44.88, -93.22),
        ("xphp+42 minneapolis, mn", 44.978, -93.265),
    ],
)
def test_locations_are_placed_offline(text: str, lat: float, lon: float) -> None:
    assert _near(locate(read_location(text)), lat, lon)


@pytest.mark.parametrize("text", ["rack 3", "Nowhere, ZZ", "QQQ", "CWC8+R9 Nowhere", ""])
def test_what_cannot_be_placed(text: str) -> None:
    assert locate(read_location(text)) is None


def test_the_tables_name_what_they_found() -> None:
    assert (found := city("Minneapolis", "mn")) and found.name == "Minneapolis, MN"
    assert (field := airport("sfo")) and "San Francisco" in field.name


def _host(name: str, location: str, ping: str | None = None) -> Host:
    facts = {"ping": ping} if ping else {}
    connection = Connection(address="192.0.2.1")
    return Host(id=name, name=name, connection=connection, location=location, facts=facts)


def test_hosts_at_one_place_share_it() -> None:
    found = host_map(
        [
            _host("b", "Minneapolis, MN", "up"),
            _host("a", "minneapolis, MN", "down"),
            _host("c", "MSP", "up"),
            _host("d", "44.98, -93.27"),
            _host("e", "Rack 3"),
            _host("f", ""),
        ]
    )
    by_label = {p.label: p for p in found.places}
    assert set(by_label) == {"minneapolis, MN", "MSP", "44.98, -93.27"}
    city_place = by_label["minneapolis, MN"]  # as the first host by name has it
    assert [h.name for h in city_place.hosts] == ["a", "b"] and city_place.status == "down"
    assert by_label["MSP"].status == "up" and by_label["44.98, -93.27"].status == "unknown"
    assert [h.name for h in found.unplaced] == ["e"]


def _add(client: TestClient, name: str, location: str) -> None:
    data = {
        "name": name,
        "address": "192.0.2.20",
        "os_type": "linux",
        "ping": "no",
        "tags": "",
        "location": location,
        "linux.username": "majakka",
        "linux.auth": "password",
        "linux.password": "CHANGEME",
        "linux.port": "22",
        "csrf": csrf_from(client, "/hosts/new"),
    }
    assert client.post("/hosts/new", data=data).status_code in (200, 303)


def test_the_map_page_and_its_places(client: TestClient) -> None:
    _add(client, "web-01", "Minneapolis, MN")
    _add(client, "web-02", "somewhere")
    page = client.get("/map").text
    assert '<div class="host-map full" data-places="/map/places"' in page
    assert "/static/map.js" in page
    assert "data-panel=" not in page and "Customize" not in page  # only the map
    data = client.get("/map/places").json()
    assert data["tiles"].startswith("https://") and data["unplaced"] == 1
    (place,) = data["places"]
    assert place["label"] == "Minneapolis, MN" and place["status"] == "unknown"
    assert place["hosts"] == [{"name": "web-01", "href": "/hosts/web-01/edit", "ping": ""}]


def test_readers_see_the_map_without_links(client: TestClient) -> None:
    _add(client, "web-01", "MSP")
    client.cookies.clear()
    login(client, "reader", READER_PASSWORD)
    (place,) = client.get("/map/places").json()["places"]
    assert place["hosts"][0]["href"] == ""


def test_the_map_panel_can_go_on_the_dashboard(client: TestClient) -> None:
    data = {"csrf": csrf_from(client, "/"), "panel": "_core/map"}
    assert client.post("/dashboard/add", data=data).json()["ok"]
    page = client.get("/").text
    assert 'data-panel="_core/map"' in page and "/static/map.js" in page


@pytest.mark.parametrize(
    ("text", "kind", "placed"),
    [
        ("Minneapolis, MN", "city", True),
        ("Nowhere, MN", "city", False),
        ("MSP", "airport", True),
        ("rack 3", "text", False),
        ("", "", False),
    ],
)
def test_locate_a_location_while_it_is_typed(
    client: TestClient, text: str, kind: str, placed: bool
) -> None:
    found = client.get("/map/locate", params={"text": text}).json()
    assert found["kind"] == kind and ("lat" in found) is placed
    if placed:
        assert found["tiles"] and found["name"]


def _general(client: TestClient, **changes: str) -> object:
    form = {
        "csrf": csrf_from(client, "/settings/general"),
        "title": "",
        "subtitle": "",
        "host_refresh": "",
        "time_zone": "UTC",
        "ping_interval": "60",
        "map_style": "tiles",
        "map_tiles": "",
    }
    return client.post("/settings/general", data=form | changes)


def test_own_map_tiles(client: TestClient) -> None:
    own = "https://tiles.example.lan/{z}/{x}/{y}.png"
    assert _general(client, map_tiles=own).status_code in (200, 303)  # type: ignore[attr-defined]
    data = client.get("/map/places").json()
    assert data["style"] == "tiles" and data["tiles"] == own
    assert "OpenStreetMap" in data["attribution"]  # always, it cannot be changed
    bad = _general(client, map_tiles="javascript:{z}{x}{y}")
    assert "Enter the address of the map tiles" in bad.text  # type: ignore[attr-defined]
    assert _general(client).status_code in (200, 303)  # type: ignore[attr-defined]
    assert "openstreetmap" in client.get("/map/places").json()["tiles"]


def test_outlines_in_place_of_tiles(client: TestClient) -> None:
    assert _general(client, map_style="outlines").status_code in (200, 303)  # type: ignore[attr-defined]
    data = client.get("/map/places").json()
    assert data["style"] == "outlines" and "Natural Earth" in data["attribution"]
    shapes = client.get("/static/map/outlines.json").json()
    kinds = {f["properties"]["k"] for f in shapes["features"]}
    assert kinds == {"country", "state"} and len(shapes["features"]) > 200
    assert "Choose what maps show" in _general(client, map_style="nope").text  # type: ignore[attr-defined]
