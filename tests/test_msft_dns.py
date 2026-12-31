"""The Windows DNS plugin, with a DNS server that answers as the scripts in server.py do.
See test_msft_dns_scripts.py for the scripts themselves."""

from __future__ import annotations

import asyncio
import base64
import html
import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import pytest
from fastapi.testclient import TestClient
from httpx import Response

import majakka.plugins.msft_dns as msft_dns
from conftest import ADMIN_PASSWORD, csrf_from, drawer_get, login
from majakka.config import Settings
from majakka.core.db import PluginCacheRecord, PluginStoreRecord
from majakka.core.inventory import HostSpec
from majakka.core.ping import PingUnavailableError
from majakka.core.plugin_cache import purge
from majakka.core.plugins import Button, Cell, Filters, Form, InputField, PluginManifest, PluginTier
from majakka.core.runtime import Runtime
from majakka.core.transport import CommandResult, LoginRefusedError
from majakka.main import create_app
from majakka.plugins.msft_dns import MsftDnsPlugin, checks, compare
from majakka.plugins.msft_dns.server import (
    CHANGE,
    Entry,
    ServerState,
    Zone,
    entry_id,
    entry_name,
    entry_value,
    identity,
    new_zone,
)

HOST = {
    "id": "dns1",
    "name": "dns1",
    "address": "192.0.2.53",
    "os_type": "windows",
    "ping": False,
    "tags": ["msft-dns"],
    "settings": {"username": "EXAMPLE\\majakka", "password": "windows-password"},
}
UP, DOWN = "192.0.2.10", "192.0.2.11"  # see no_real_ping in conftest.py
Row = tuple[str, str, str]


class Dns:
    """The server: zone -> its entries, as name, type, value -> TTL."""

    def __init__(self) -> None:
        self.zones: dict[str, dict[Row, int]] = {
            "example.lan": {
                ("@", "SOA", "dc1.example.lan. admin.example.lan. 7"): 3600,
                ("web", "A", UP): 3600,
                ("db", "A", DOWN): 600,
                ("www", "CNAME", "web.example.lan."): 3600,
                ("note", "TXT", "<b>hi</b>"): 3600,
            },
            "2.0.192.in-addr.arpa": {("10", "PTR", "web.example.lan."): 3600},
        }
        self.kinds: dict[str, str] = {}
        self.scopes: dict[str, str] = {}
        self.updates: dict[str, str] = {}
        self.integrated = True
        self.orders: list[dict[str, Any]] = []
        self.error: Exception | None = None  # when it connects
        self.refuses = ""  # changes, with this text
        self.unreadable = ""  # a zone

    async def __aenter__(self) -> Dns:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        found = re.match(r"\$given = '([A-Za-z0-9+/=]*)'\n", command)
        assert found, command[:200]
        order = json.loads(base64.b64decode(found[1]))
        if command.endswith(CHANGE):
            answers = self.change(order)
        else:
            only = [z.casefold() for z in order["zones"]]  # as -contains does
            answers = [{"zone": self.zone(z)} for z in self.zones if only in ([], [z])]
        done = answers if answers and "error" in answers[-1] else [*answers, {"done": True}]
        return CommandResult(0, "\n".join(json.dumps(a) for a in done), "")

    def zone(self, name: str) -> dict[str, Any]:
        bad = name == self.unreadable
        return {
            "name": name,
            "kind": self.kinds.get(name, "Primary"),
            "integrated": self.integrated,
            "scope": self.scopes.get(name, "Domain") if self.integrated else "",
            "updates": self.updates.get(
                name, "NonsecureAndSecure" if name.endswith(".arpa") else "Secure"
            ),
            "read_only": False,
            "problem": "The zone is not loaded." if bad else "",
            "entries": []
            if bad
            else [
                {"name": n, "type": t, "value": v, "ttl": ttl, "dynamic": n == "db"}
                for (n, t, v), ttl in self.zones[name].items()
            ],
        }

    def change(self, order: dict[str, Any]) -> list[dict[str, Any]]:
        self.orders.append(order)
        if self.refuses:
            return [{"error": self.refuses}]
        do, name = order["do"], order["zone"]
        if do == "add_zone":
            self.zones[name] = {}
        elif do == "edit_zone":
            self.scopes[name] = order.get("scope") or self.scopes.get(name, "Domain")
            self.updates[name] = order.get("updates") or self.updates.get(name, "Secure")
        elif do == "remove_zone":
            del self.zones[name]
        elif do == "remove":
            answers = []
            for e in order["entries"]:
                key, what = (e["name"], e["type"], e["value"]), f"{e['name']} {e['type']}"
                there = self.zones[name].pop(key, None) is not None
                answers.append({"removed": what} if there else {"kept": what, "reason": "gone."})
            return answers
        else:
            if do == "edit":
                old = order["old"]
                del self.zones[name][(old["name"], old["type"], old["value"])]
            value = " ".join(str(v) for v in order["fields"].values())
            self.zones[name][(order["name"], order["type"], value)] = order["ttl"] or 3600
        return []


def _rt(client: TestClient) -> Runtime:
    return client.app.state.runtime  # type: ignore[attr-defined,no-any-return]


def _plugin(client: TestClient) -> MsftDnsPlugin:
    plugin = _rt(client).plugins.get("msft_dns")
    assert isinstance(plugin, MsftDnsPlugin)
    return plugin


def _call(client: TestClient, function: Any, *args: Any) -> Any:
    return client.portal.call(function, *args)  # type: ignore[union-attr]


@pytest.fixture
def dns(setup_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[Dns]:
    found = Dns()

    async def open_(_: Any) -> Dns:
        if found.error:
            raise found.error
        return found

    monkeypatch.setattr(_rt(setup_client).transports, "open", open_)
    yield found


@pytest.fixture
def ready(client: TestClient, dns: Dns) -> TestClient:
    """With the host, after it was read and pinged once."""
    r = client.post("/api/hosts", json=HOST)
    assert r.status_code == 201, r.text
    _show_all(client)
    _read(client)
    _ping(client)
    return client


def _show_all(client: TestClient) -> None:
    url = "/api/plugins/msft_dns/settings"
    assert client.put(url, json={"settings": {"hide_system": False}}).status_code == 200


def _run(client: TestClient, action: str, **inputs: Any) -> Any:
    host = _rt(client).inventory.get("dns1")
    return _call(client, _plugin(client).run_action, action, host, inputs)


def _read(client: TestClient) -> None:
    result = _run(client, "list")
    assert result.ok, result


def _ping(client: TestClient) -> None:
    _call(client, _plugin(client)._ping_once)


DRAWERS = ("add_zone", "zone", "add_entry", "entry")


def _drawer(client: TestClient, drawer: str, **view: str) -> str:
    r = drawer_get(client, f"/drawers/msft_dns/{drawer}?{urlencode(view)}")
    assert r.status_code in (200, 404) and "could not be loaded" not in r.text, r.text
    return r.text


def _panel(client: TestClient, panel: str, **view: str) -> str:
    if panel in DRAWERS:
        return _drawer(client, panel, **view)
    r = client.get(f"/dashboard/panels/msft_dns/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _entries(client: TestClient, zone: str = "example.lan") -> str:
    return _panel(client, "entries", host="dns1", zone=zone)


def _text(page: str) -> str:
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page).split()))


def _row(page: str, *words: str) -> str:
    """The row of a table with all of these words."""
    rows = [r for r in re.findall(r"<tr>.*?</tr>", page, re.DOTALL) if "<td" in r]
    found = [r for r in rows if all(f">{w}<" in r for w in words)]
    assert len(found) == 1, (words, rows)
    return found[0]


def _power(row: str) -> tuple[str, str]:
    """The power button in a row: on, off or disabled, and its tooltip."""
    ((look, hint, rest),) = re.findall(
        r'class="power (\w+) icon-button" title="([^"]*)"([^>]*)', row
    )
    return ("disabled" if rest.endswith(" disabled") else look, html.unescape(hint))


def _press(client: TestClient, panel: str, action: str, **params: str) -> Any:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    kind = "drawers" if panel in DRAWERS else "dashboard/panels"
    r: Response = client.post(f"/{kind}/msft_dns/{panel}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    body = r.json()
    if "message" in body:  # a drawer that stays open says it itself
        body["toast"] = {"message": " ".join([body["message"], *body["errors"].values()]).strip()}
    return body


def _job(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    assert body["ok"], body

    async def settle() -> None:
        for task in list(_rt(client).jobs._tasks):
            await task

    _call(client, settle)
    (step,) = client.get(f"/api/jobs/{body['toast']['job']}").json()["results"]["steps"]
    return step["hosts"]["dns1"]  # type: ignore[no-any-return]


def _id(name: str, type_: str, value: str, zone: str = "example.lan") -> str:
    return entry_id(identity(zone, name, type_, value))


HERE = {"host": "dns1", "zone": "example.lan"}


# ------------------------------------------------------------------ what is shown
def test_it_is_a_core_plugin(client: TestClient) -> None:
    loaded = _rt(client).plugins.plugins["msft_dns"]
    m = loaded.instance.manifest
    assert loaded.tier is PluginTier.CORE
    assert (m.short_name, m.long_name) == ("msft-dns", "Windows DNS")
    assert m.log_name("add_entry") == "msft-dns.add_entry"
    page = client.get("/plugins/msft_dns")
    assert page.status_code == 200 and "Windows DNS" in page.text
    assert "No DNS servers yet" in _panel(client, "zones")


def test_zones_and_entries(ready: TestClient) -> None:
    zones = _panel(ready, "zones")
    row = _row(zones, "example.lan")
    assert "/plugins/msft_dns/pages/zone?host=dns1&amp;zone=example.lan" in row
    assert ">Domain<" in row and "1 of 2" in row and "warning" in row
    assert " of " not in _row(zones, "2.0.192.in-addr.arpa", "Primary, reverse")
    assert _text(_row(_panel(ready, "servers"), "dns1")).startswith("dns1 2 6")
    assert ">Nonsecure and Secure<" in _row(zones, "2.0.192.in-addr.arpa")
    page = _entries(ready)
    assert "Primary zone on dns1, replicated to the domain." in _text(page)
    assert "&lt;b&gt;hi&lt;/b&gt;" in page
    assert "Edit www CNAME" in page and "Edit @ SOA" not in page and "Remove @ SOA" not in page
    address = "/plugins/msft_dns/pages/zone?host=dns1&zone=example.lan"
    assert ready.get(address).status_code == 200
    # Its pencil opens a drawer: over the zone, and also from an address.
    drawer = quote(f"/drawers/msft_dns/entry?{_link('db', 'A', DOWN)}", safe="")
    assert f'href="/plugins/msft_dns?drawer={drawer}"' in page
    here = html.escape(f"{address}&drawer={quote('/drawers/msft_dns/zone?', safe='')}")
    assert here in ready.get(address).text  # Edit zone, in the title bar
    r = ready.get(f"/drawers/msft_dns/entry?{_link('db', 'A', DOWN)}", follow_redirects=False)
    assert r.headers["location"] == f"/plugins/msft_dns?drawer={drawer}"


def _second(client: TestClient, dns: Dns) -> None:
    """Another server, with only some of the zones."""
    host = HOST | {"id": "dns2", "name": "dns2", "address": "192.0.2.54"}
    r = client.post("/api/hosts", json=host)
    assert r.status_code == 201, r.text
    before = dict(dns.zones)
    del dns.zones["2.0.192.in-addr.arpa"]
    dns.zones["other.lan"] = {("web", "A", UP): 60}
    host = _rt(client).inventory.get("dns2")
    assert _call(client, _plugin(client).run_action, "list", host, {}).ok
    dns.zones = before


def _title(page: str) -> str:
    found = re.search(r'data-own-name="([^"]*)"', page)
    return html.unescape(found[1]) if found else ""


def _chosen(page: str) -> dict[str, bool]:
    """The servers to choose from, and whether each is the chosen one."""
    found = re.findall(r'data-choose="host" value="([^"]*)" aria-pressed="(\w+)"', page)
    return {host: pressed == "true" for host, pressed in found}


def test_one_server_at_a_time(ready: TestClient, dns: Dns) -> None:
    _second(ready, dns)
    assert _chosen(_panel(ready, "servers")) == {"dns1": True, "dns2": False}  # the first
    assert _chosen(_panel(ready, "servers", host="dns2")) == {"dns1": False, "dns2": True}
    for view, name in (({}, "dns1"), ({"host": "dns2"}, "dns2"), ({"host": "gone"}, "dns1")):
        zones, form = _panel(ready, "zones", **view), _panel(ready, "add_zone", **view)
        assert _title(zones) == f"Zones on {name}"
        assert f'<option value="{name}" selected>{name}</option>' in form
        for ring, kind in (("zones_ring", "forward"), ("reverse_zones_ring", "reverse")):
            assert _title(_panel(ready, ring, **view)) == f"Entries per {kind} zone on {name}"
        assert ("other.lan" in zones) == (name == "dns2")
        assert ("in-addr.arpa" in zones) == (name == "dns1")
    # A panel on the dashboard can always be about one server.
    assert _title(_panel(ready, "zones", server="DNS2", host="dns1")) == "Zones on dns2"
    assert "There is no DNS server nope." in _panel(ready, "zones", server="nope")


def test_servers_of_a_zone(ready: TestClient, dns: Dns) -> None:
    _second(ready, dns)
    both = _panel(ready, "zone_servers", host="dns2", zone="Example.lan")
    assert _chosen(both) == {"dns1": False, "dns2": True}
    assert _chosen(_panel(ready, "zone_servers", host="dns2", zone="other.lan")) == {"dns2": True}
    assert "No server has this zone." in _panel(ready, "zone_servers", host="dns1", zone="x.lan")
    for host in ("dns1", "dns2"):
        here = {"host": host, "zone": "example.lan"}
        assert _title(_panel(ready, "entries", **here)) == f"Entries on {host}"
        assert f"To example.lan on {host}" in _panel(ready, "add_entry", **here)


def test_the_order_of_the_panels(ready: TestClient) -> None:
    for address, wanted, fits in (
        (
            "",
            ["ping_ring", "types_ring", "zones_ring", "reverse_zones_ring", "zones", "servers"],
            ["window", "height"],
        ),
        (
            "/pages/zone?host=dns1&zone=example.lan",
            ["entries", "zone_servers"],
            ["window", "height"],
        ),
    ):
        page = ready.get(f"/plugins/msft_dns{address}").text.split('id="dashboard"')[1]
        assert re.findall(r'data-panel="msft_dns/(\w+)"', page) == wanted
        assert re.findall(r'data-fit="(\w+)"', page) == fits
    # On the dashboard they have a size of their own.
    data = {"csrf": csrf_from(ready, "/hosts"), "panel": "msft_dns/zones"}
    assert ready.post("/dashboard/add", data=data).json()["ok"]
    page = ready.get("/").text.split('id="dashboard"')[1]
    assert 'data-panel="msft_dns/zones"' in page and "data-fit" not in page


def _link(name: str, type_: str, value: str) -> str:
    return f"host=dns1&zone=example.lan&entry={_id(name, type_, value)}"


def test_readers_change_nothing(reader_client: TestClient, dns: Dns) -> None:
    host = _call(reader_client, _add_host, _rt(reader_client))
    assert host.id == "dns1"
    values = {"hide_system": False}
    _call(reader_client, _rt(reader_client).plugin_options.save, "msft_dns", values)
    _read(reader_client)
    page = _entries(reader_client)
    assert "data-action" not in page and "web.example.lan." in page
    assert re.search(r'class="power (on|waiting)" role="img"', _row(page, "web", "A"))
    assert "drawer" not in page and "Add Zone" not in reader_client.get("/plugins/msft_dns").text
    assert drawer_get(reader_client, "/drawers/msft_dns/add_zone").status_code == 403
    data = {"csrf": csrf_from(reader_client, "/hosts"), "params": json.dumps(HERE)}
    url = "/dashboard/panels/msft_dns/entries/actions/ping_off"
    assert reader_client.post(url, data=data).status_code == 403
    url = "/drawers/msft_dns/zone/actions/remove_zone"
    assert reader_client.post(url, data=data).status_code == 403


async def _add_host(rt: Runtime) -> Any:
    return await rt.inventory.create(HostSpec.model_validate(HOST))


def test_what_is_not_there(ready: TestClient) -> None:
    assert "There is no such DNS server." in _panel(ready, "entries", host="x", zone="example.lan")
    assert "&lt;b&gt;" in _panel(ready, "entries", host="dns1", zone="<b>")
    assert "no longer there" in _panel(ready, "entry", **HERE, entry="nope")


# ------------------------------------------------------------------ ping
def test_bubbles(ready: TestClient) -> None:
    page = _entries(ready)
    assert _power(_row(page, "web", "A")) == (
        "on",
        f"{UP}: answers in 1.2 ms. Don't ping web A",
    )
    down = _row(page, "db", "A")
    assert _power(down)[0] == "failing" and ">never<" in down
    assert _power(down)[1] == f"{DOWN}: does not answer (No reply). Don't ping db A"


def test_when_it_last_answered(
    ready: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert checks.short_date(date(2026, 3, 9)) == "26/3/9"
    assert checks.short_date(date(2026, 12, 31)) == "26/12/31"

    async def silent(address: str) -> tuple[float | None, str]:
        return None, "No reply"

    monkeypatch.setattr("majakka.core.ping.ping", silent)
    then = datetime(2026, 3, 9, 12, tzinfo=UTC)
    _plugin(ready)._checks._last[UP] = then
    _ping(ready)
    row = _row(_entries(ready), "web", "A")
    assert _power(row)[0] == "failing" and ">2026-03-09 12:00:00 UTC<" in row  # in local time

    # It is kept, also after a restart, and the caches being emptied.
    async def stored() -> Any:
        async with _rt(ready).db.session() as s:
            return await s.get(PluginStoreRecord, ("msft_dns", "replies"))

    assert _call(ready, stored).value == {UP: "2026-03-09T12:00:00+00:00"}
    fresh = checks.Checks(_plugin(ready).ctx)
    _call(ready, fresh.load)
    assert fresh.get(UP).last == then


def test_old_replies_are_forgotten_with_the_entry(ready: TestClient, dns: Dns) -> None:
    assert _plugin(ready)._checks.get(UP).last
    dns.zones["example.lan"].pop(("web", "A", UP))
    _read(ready)
    _ping(ready)
    assert not _plugin(ready)._checks.get(UP).last


def test_power_buttons(ready: TestClient) -> None:
    zones, page = _panel(ready, "zones"), _entries(ready)
    assert _power(_row(zones, "example.lan")) == ("on", "Don't ping example.lan")
    reverse = _row(zones, "2.0.192.in-addr.arpa")
    assert _power(reverse) == ("disabled", "It has no A entries to ping")
    assert _power(_row(page, "web", "A")) == (
        "on",
        f"{UP}: answers in 1.2 ms. Don't ping web A",
    )
    assert _power(_row(page, "www", "CNAME")) == ("disabled", "Only A entries can be pinged")
    _press(ready, "entries", "ping_off", **HERE, entry=_id("web", "A", UP))
    assert _power(_row(_entries(ready), "web", "A")) == ("off", "Ping web A")
    _press(ready, "zones", "ping_off", **HERE)
    assert _power(_row(_panel(ready, "zones"), "example.lan")) == ("off", "Ping example.lan")
    assert 'data-key="' not in zones and "Clear selection" not in zones


def test_columns_of_the_zones(ready: TestClient) -> None:
    head = _panel(ready, "zones").split("<thead>")[1].split("</thead>")[0]
    wanted = ["Entries", "Zone", "Ping", "Status", "Type", "Replicated to", "Dynamic updates"]
    assert re.findall(r'data-column="([^"]+)"', head) == wanted
    assert head.count("data-usual") == len(wanted)


def test_columns_of_the_entries(ready: TestClient, dns: Dns) -> None:
    def head() -> str:
        return _entries(ready).split("<thead>")[1].split("</thead>")[0]

    wanted = ["Type", "Name", "Value", "Ping", "Last reply", "TTL", "Dynamic"]
    assert re.findall(r'data-column="([^"]+)"', head()) == wanted
    narrow = head().count("fixed")
    dns.zones["example.lan"][("key", "TXT", "k" * 200)] = 60  # it would push the others out
    _read(ready)
    assert head().count("fixed") == narrow - 1


def test_kinds_of_zones(ready: TestClient, dns: Dns) -> None:
    dns.zones["partner.lan"] = {}
    dns.kinds["partner.lan"] = "Forwarder"
    _read(ready)
    names = {
        "forward": "example.lan",
        "reverse": "2.0.192.in-addr.arpa",
        "forwarder": "partner.lan",
    }

    def shown(**view: str) -> set[str]:
        page = _panel(ready, "zones", **view)
        return {kind for kind, name in names.items() if f">{name}<" in page}

    assert shown() == set(names) == shown(forward="false")
    for kind in names:
        assert shown(**{kind: "true"}) == {kind}
    assert shown(forward="true", forwarder="true") == {"forward", "forwarder"}
    dns.zones.pop("partner.lan")
    _read(ready)
    assert "No zones of this kind." in _panel(ready, "zones", forwarder="true")


def test_the_name_of_the_zone_is_in_the_title(ready: TestClient) -> None:
    def title(zone: str) -> str:
        page = ready.get("/plugins/msft_dns/pages/zone", params={"host": "dns1", "zone": zone}).text
        assert f"<title>Zone {html.escape(zone)} · " in page
        return _text(page.split('<h1 class="crumbs">')[1].split("</h1>")[0])

    assert title("example.lan") == "Windows DNS \u203a Zone example.lan"
    assert title("<b>x</b>") == "Windows DNS \u203a Zone <b>x</b>"
    assert "<h3>" not in _entries(ready)


def test_ping_can_be_off_for_an_entry(ready: TestClient, dns: Dns) -> None:
    assert _press(ready, "entries", "ping_off", **HERE, entry=_id("db", "A", DOWN))["ok"]
    _ping(ready)
    page = _entries(ready)
    assert _power(_row(page, "db", "A")) == ("off", "Ping db A")
    assert _power(_row(page, "web", "A"))[0] == "on" and "1 of 1" in _row(
        _panel(ready, "zones"), "example.lan"
    )
    assert _plugin(ready)._checks.get(DOWN).reply is None

    # DHCP gives it another address: the choice stays.
    del dns.zones["example.lan"]["db", "A", DOWN]
    dns.zones["example.lan"]["db", "A", "192.0.2.77"] = 600
    _read(ready)
    assert _power(_row(_entries(ready), "db", "192.0.2.77"))[0] == "off"
    # Another entry with that name is not the same one.
    dns.zones["example.lan"]["db", "A", "192.0.2.78"] = 600
    _read(ready)
    assert _power(_row(_entries(ready), "db", "192.0.2.78"))[0] != "off"

    assert _press(ready, "entries", "ping_on", **HERE, entry=_id("db", "A", "192.0.2.77"))["ok"]
    assert _power(_row(_entries(ready), "db", "192.0.2.77"))[0] != "off"


def test_ping_of_several_entries(ready: TestClient) -> None:
    assert "Don&#39;t ping the selected" in _entries(ready)
    both = f"web A {UP}\ndb A {DOWN}\nwww CNAME web.example.lan."
    body = _press(ready, "entries", "ping_off", **HERE, selected=both)
    text = "2 entries will not be pinged. 1 of the selected cannot be pinged."
    assert body["ok"] and body["toast"]["message"] == text
    page = _entries(ready)
    assert _power(_row(page, "web", "A"))[0] == _power(_row(page, "db", "A"))[0] == "off"
    assert _press(ready, "entries", "ping_on", **HERE, selected=f"web A {UP}")["ok"]
    page = _entries(ready)
    assert _power(_row(page, "web", "A"))[0] != "off" and _power(_row(page, "db", "A"))[0] == "off"
    for wrong in ("www CNAME web.example.lan.", "gone A 192.0.2.1", ""):
        assert not _press(ready, "entries", "ping_on", **HERE, selected=wrong)["ok"]
    _press(ready, "zones", "ping_off", **HERE)
    assert "ping the selected" not in _entries(ready)


def test_ping_can_be_off_for_a_zone(ready: TestClient) -> None:
    body = _press(ready, "zones", "ping_off", **HERE)
    assert body["toast"]["message"] == "example.lan will not be pinged."
    _ping(ready)
    assert ">off<" in _row(_panel(ready, "zones"), "example.lan")
    page = _entries(ready)
    assert "Its entries are not pinged." in page
    assert "Ping it" not in _panel(ready, "add_entry", **HERE)
    assert _power(_row(page, "web", "A")) == ("disabled", "Pings are off for this zone")
    body = _press(ready, "entries", "ping_on", **HERE, entry=_id("web", "A", UP))
    assert not body["ok"] and "off for example.lan" in body["toast"]["message"]

    async def saved() -> Any:  # as after a restart
        other = MsftDnsPlugin(_plugin(ready).ctx)
        await other.setup()
        await other.teardown()
        return other._off["dns1"].zones

    assert _call(ready, saved) == {"example.lan"}
    assert _press(ready, "zones", "ping_on", **HERE)["ok"]
    assert ">off<" not in _panel(ready, "zones")


def test_ping_can_be_off_for_the_plugin(ready: TestClient, reader_client: TestClient) -> None:
    c = ready
    _login_admin(c)
    page = c.get("/plugins/msft_dns/settings").text
    assert re.search(r'name="option-ping"[^>]* checked>', page)
    assert "<h2>Zones and entries</h2>" in page
    menu = re.sub(r"\s+", " ", page.split('aria-label="Categories">')[1].split("</nav>")[0])
    assert re.findall(r"<hr>|>([^<]+)</a>", menu) == [
        "Summary",
        "Hosts and Refresh",
        "Actions Available",
        "Data Enrichment",
        "",  # the line
        "Zones and entries",
    ]
    data = {"csrf": csrf_from(c, "/hosts"), "options": "yes", "tag": "msft-dns", "refresh": ""}
    assert c.post("/plugins/msft_dns/settings", data=data).status_code == 200
    assert not re.search(
        r'name="option-ping"[^>]* checked', c.get("/plugins/msft_dns/settings").text
    )
    _ping(c)
    assert _plugin(c)._checks.get(UP).reply is None
    page = _entries(c)
    assert "Last reply" not in page and 'class="dot' not in page and "ping_off" not in page
    assert "ping_off" not in _panel(c, "zones")
    assert "Ping it" not in _panel(c, "add_entry", **HERE)
    entry = c.get("/api/audit", params={"area": "settings"}).json()["entries"][0]
    assert entry["subject"] == "Settings of plugin msft-dns"
    data["option-ping"] = "on"
    c.post("/plugins/msft_dns/settings", data=data)
    _ping(c)
    assert _power(_row(_entries(c), "web", "A"))[0] == "on"
    assert "Ping it" in _panel(c, "add_entry", **HERE)


def test_the_ping_interval_is_a_setting(client: TestClient) -> None:
    url = "/plugins/msft_dns/settings"
    page = client.get(url).text
    assert re.search(r'type="number" id="f-option-ping_interval"[^>]* value="60"', page)
    links = re.findall(r'data-fill="f-option-ping_interval" value="(\d+)">(\w+)<', page)
    assert links == [("60", "1m"), ("3600", "1h"), ("21600", "6h"), ("86400", "24h")]
    data = {"csrf": csrf_from(client, "/hosts"), "options": "yes", "option-ping": "on"}
    client.post(url, data={**data, "option-ping_interval": "3600"})
    assert _plugin(client)._interval() == 3600
    for wrong in ("5", "x", "9999999"):
        r = client.post(url, data={**data, "option-ping_interval": wrong})
        assert r.status_code == 400 and f'value="{wrong}"' in r.text
    assert _plugin(client)._interval() == 3600


def test_rounds_of_pings(ready: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Between rounds only new addresses are pinged, and a changed interval counts at once."""
    plugin, pinged = _plugin(ready), []
    url = "/api/plugins/msft_dns/settings"
    monkeypatch.setattr("majakka.plugins.msft_dns.TICK", 0.01)

    async def ping(address: str) -> tuple[float | None, str]:
        pinged.append(address)
        return 1.0, ""

    async def ticks() -> list[str]:
        plugin._wake.set()  # it may still be in a wait from before
        await asyncio.sleep(0.3)
        found = sorted(pinged)
        pinged.clear()
        return found

    monkeypatch.setattr("majakka.core.ping.ping", ping)
    ready.put(url, json={"settings": {"ping_interval": 86400}})
    _call(ready, ticks)
    assert _call(ready, ticks) == []
    del plugin._checks._results[UP]  # as for a new entry
    assert _call(ready, ticks) == [UP]
    ready.put(url, json={"settings": {"ping": False, "ping_interval": 86400}})
    assert _call(ready, ticks) == []
    ready.put(url, json={"settings": {"ping_interval": 86400}})
    assert _call(ready, ticks) == [UP, DOWN]
    monkeypatch.setattr(plugin, "_interval", lambda: 0)
    assert len(_call(ready, ticks)) > 2


def test_presets_need_a_field_that_allows_them() -> None:
    for given in ({"type": "bool"}, {"type": "number", "max": 5}, {"type": "number", "min": 90}):
        with pytest.raises(ValueError, match="preset"):
            InputField(name="x", label="X", presets={"1m": 60}, **given)


def _login_admin(client: TestClient) -> None:
    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)


def test_only_a_entries_are_pinged(ready: TestClient) -> None:
    given = [
        ("web", "A", "192.0.2.1", "192.0.2.1"),
        ("local", "A", "127.0.0.1", None),  # that would be Majakka itself
        ("none", "A", "0.0.0.0", None),
        ("six", "AAAA", "2001:db8::1", None),
        ("www", "CNAME", "web.example.lan.", None),
        ("@", "TXT", "192.0.2.1", None),
    ]
    entries = [Entry(name=n, type=t, value=v, ttl=60) for n, t, v, _ in given]
    zone = Zone(name="example.lan", kind="Primary", entries=entries)
    state = ServerState(address="x", read_at=datetime.now(UTC), zones=[zone])
    found = checks.addresses(state)
    assert [found.get(_id(n, t, v)) for n, t, v, _ in given] == [x for *_, x in given]

    reverse = "2.0.192.in-addr.arpa"
    page = _entries(ready, reverse)
    assert "Last reply" not in page
    assert _power(_row(page, "PTR")) == ("disabled", "Only A entries can be pinged")
    assert "Ping it" not in _panel(ready, "add_entry", host="dns1", zone=reverse)
    for panel, params in (
        ("zones", {"host": "dns1", "zone": reverse}),
        ("entries", {**HERE, "entry": _id("www", "CNAME", "web.example.lan.")}),
    ):
        body = _press(ready, panel, "ping_off", **params)
        assert not body["ok"] and "A entries" in body["toast"]["message"]


def test_system_zones_and_entries_are_hidden(ready: TestClient, dns: Dns) -> None:
    dns.zones["_msdcs.example.lan"] = {("gc", "A", "192.0.2.90"): 600}
    dns.zones["DomainDnsZones.example.lan"] = {("@", "A", "192.0.2.91"): 600}
    dns.zones["example.lan"] |= {
        ("DomainDnsZones", "A", "192.0.2.92"): 600,
        ("x.ForestDnsZones", "A", "192.0.2.93"): 600,
        ("gc._msdcs", "A", "192.0.2.94"): 600,
    }
    _read(ready)
    assert "_msdcs.example.lan" in _panel(ready, "zones") and "are hidden" not in _entries(ready)

    ready.put("/api/plugins/msft_dns/settings", json={"settings": {}})  # the defaults
    assert _plugin(ready).ctx.settings() == {"ping": True, "ping_interval": 60, "hide_system": True}
    zones = _panel(ready, "zones")
    assert "_msdcs" not in zones and "DomainDnsZones" not in zones
    assert "2 system zones are hidden." in zones
    delete = _panel(ready, "zone", **HERE)
    assert "example.lan from dns1, with 8 entries?" in delete  # what it would really remove
    assert _text(_row(_panel(ready, "servers"), "dns1")).startswith("dns1 2 3")
    page = _entries(ready)
    assert "6 system entries are hidden." in page
    assert UP in page and DOWN in page
    assert not any(x in page for x in ("CNAME", "SOA", "TXT", "DnsZones", "_msdcs"))
    assert "PTR" in _entries(ready, "2.0.192.in-addr.arpa")
    assert "is a system zone, and hidden" in _entries(ready, "_msdcs.example.lan")
    assert "hidden once they are added" in _panel(ready, "add_entry", **HERE)
    _ping(ready)
    assert _plugin(ready)._checks._results.keys() == {UP, DOWN}


# ------------------------------------------------------------------ changes
def test_add_an_entry(ready: TestClient, dns: Dns) -> None:
    form = _panel(ready, "add_entry", **HERE)
    assert 'data-field="ping" checked' in form
    given = {"hostname": "new.example.lan", "type": "A", "value": " 192.0.2.20 ", "ttl": "120"}
    done = _job(ready, _press(ready, "add_entry", "add_entry", **HERE, **given, ping="true"))
    assert done["ok"] and done["message"] == "Added new A 192.0.2.20 to example.lan."
    assert dns.zones["example.lan"]["new", "A", "192.0.2.20"] == 120
    assert "192.0.2.20" in _entries(ready)  # read again at once
    given = {"hostname": "", "type": "MX", "value": "10 web", "ttl": ""}
    done = _job(ready, _press(ready, "add_entry", "add_entry", **HERE, **given, ping="false"))
    assert dns.orders[-1]["ttl"] is None and dns.orders[-1]["name"] == "@"
    given = {"hostname": "off", "type": "A", "value": "192.0.2.21", "ttl": ""}
    assert _job(ready, _press(ready, "add_entry", "add_entry", **HERE, **given, ping="false"))["ok"]
    assert _power(_row(_entries(ready), "off", "A"))[0] == "off"
    log = ready.get("/api/activity", params={"area": "msft-dns"}).json()["entries"]
    added = [x for x in log if x["action"] == "msft-dns.add_entry"]
    assert len(added) == 3 and "192.0.2.20" in json.dumps(added)


def test_edit_an_entry(ready: TestClient, dns: Dns) -> None:
    old = _id("db", "A", DOWN)
    form = _panel(ready, "entry", **HERE, entry=old)
    assert f'value="{DOWN}"' in form and 'value="600"' in form and "registers this entry" in form
    _press(ready, "entries", "ping_off", **HERE, entry=_id("db", "A", DOWN))
    assert 'data-field="ping">' in _panel(ready, "entry", **HERE, entry=old)

    given = {"hostname": "db2", "value": "192.0.2.30", "ttl": "60", "ping": "false"}
    body = _press(ready, "entry", "edit_entry", **HERE, entry=old, **given)
    done = _job(ready, body)
    assert done["ok"], done
    assert dns.orders[-1]["old"] == {"name": "db", "type": "A", "value": DOWN}
    assert ("db", "A", DOWN) not in dns.zones["example.lan"]
    assert dns.zones["example.lan"]["db2", "A", "192.0.2.30"] == 60
    assert _power(_row(_entries(ready), "db2", "A"))[0] == "off"  # still

    # Without a change for the server, only the ping is saved.
    new, before = _id("db2", "A", "192.0.2.30"), len(dns.orders)
    given["ping"] = "true"
    assert _press(ready, "entry", "edit_entry", **HERE, entry=new, **given)["ok"]
    assert len(dns.orders) == before
    assert _power(_row(_entries(ready), "db2", "A"))[0] != "off"


def test_remove_entries(ready: TestClient, dns: Dns) -> None:
    one = _press(ready, "entries", "remove_entries", **HERE, entry=_id("web", "A", UP))
    assert _job(ready, one)["message"] == "Removed web A."
    _press(ready, "entries", "ping_off", **HERE, entry=_id("db", "A", DOWN))
    chosen = f"db A {DOWN}\nnote TXT <b>hi</b>"
    del dns.zones["example.lan"]["note", "TXT", "<b>hi</b>"]  # by someone else
    done = _job(ready, _press(ready, "entries", "remove_entries", **HERE, selected=chosen))
    assert not done["ok"] and "Removed 1 of 2 entries. note TXT was not removed" in done["message"]
    assert "note TXT was not removed: gone." in _entries(ready)
    assert not _plugin(ready)._off["dns1"].entries
    soa = "@ SOA dc1.example.lan. admin.example.lan. 7"
    body = _press(ready, "entries", "remove_entries", **HERE, selected=soa)
    assert not body["ok"] and "cannot be removed" in body["toast"]["message"]
    left = [e[1] for e in dns.zones["example.lan"]]
    assert left == ["SOA", "CNAME"]


def test_add_and_remove_zones(ready: TestClient, dns: Dns) -> None:
    given = {"host": "dns1", "domain": "198.51.100.0/24", "storage": "domain", "updates": "secure"}
    assert _job(ready, _press(ready, "add_zone", "add_zone", **given))["ok"]
    zone = "100.51.198.in-addr.arpa"
    assert dns.orders[-1] == {
        "do": "add_zone",
        "zone": zone,
        "scope": "Domain",
        "updates": "Secure",
    }
    page = _panel(ready, "zones")
    assert f"{zone}<" in page and "remove_zone" not in page
    page = _panel(ready, "zone", host="dns1", zone=zone)
    assert f"Delete the zone {zone} from dns1" in page and "cannot undo this" in page
    assert "will sync the deletion to the other DNS servers" in page.split("data-confirm")[1]
    assert "Ping its A entries" not in page  # a reverse zone has none
    body = _press(ready, "add_zone", "add_zone", **given)
    assert body["errors"] == {"domain": "dns1 has this zone already."}
    body = _press(ready, "add_zone", "add_zone", **{**given, "storage": "file"})
    assert (
        not body["ok"] and "file" not in _panel(ready, "add_zone").lower().split("<fieldset>", 1)[1]
    )

    given |= {"domain": "new.lan", "updates": "none"}
    assert _job(ready, _press(ready, "add_zone", "add_zone", **given))["ok"]
    zone = "new.lan"
    assert _press(ready, "zones", "ping_off", host="dns1", zone=zone)["ok"]
    assert _plugin(ready)._off["dns1"].zones == {zone}
    body = _press(ready, "zone", "remove_zone", host="dns1", zone=zone)
    assert body["href"] == "/plugins/msft_dns"
    assert _job(ready, body)["ok"]
    assert zone not in dns.zones and zone not in _panel(ready, "zones")
    assert not _plugin(ready)._off["dns1"].zones


def test_edit_a_zone(ready: TestClient, dns: Dns) -> None:
    form = _drawer(ready, "zone", **HERE)
    assert '<span class="name">example.lan</span>' in form
    assert '<option value="domain" selected>' in form and '<option value="secure" selected>' in form
    same = {**HERE, "storage": "domain", "updates": "secure", "ping": "no"}
    body = _press(ready, "zone", "edit_zone", **same)  # the ping needs no job
    assert body["ok"] and body["toast"]["job"] is None and dns.orders == []
    assert _plugin(ready)._off["dns1"].zones == {"example.lan"}
    assert 'value="no" data-field="ping" checked' in _drawer(ready, "zone", **HERE)

    body = _press(ready, "zone", "edit_zone", **{**same, "storage": "forest", "ping": "yes"})
    assert _job(ready, body)["message"] == "Changed the zone example.lan."
    assert dns.orders[-1] == {"do": "edit_zone", "zone": "example.lan", "scope": "Forest"}
    assert not _plugin(ready)._off["dns1"].zones
    row = _row(_panel(ready, "zones"), "example.lan")
    assert ">Forest<" in row and "Edit example.lan" in row
    # Someone changed it to what Majakka cannot choose: it stays, unless the user chooses.
    dns.scopes["example.lan"] = "Custom"
    _read(ready)
    assert '<option value="" selected>Custom partition' in _drawer(ready, "zone", **HERE)
    _job(ready, _press(ready, "zone", "edit_zone", **{**same, "storage": "", "updates": "any"}))
    assert dns.orders[-1] == {
        "do": "edit_zone",
        "zone": "example.lan",
        "updates": "NonsecureAndSecure",
    }


def test_zones_that_are_not_in_active_directory(ready: TestClient, dns: Dns) -> None:
    dns.integrated = False
    _read(ready)
    form = _drawer(ready, "zone", **HERE)
    assert 'data-field="storage"' not in form and "Only on this server" in form
    assert '<option value="secure"' not in form
    body = _press(ready, "zone", "edit_zone", **HERE, storage="forest", updates="none")
    assert _job(ready, body)["ok"]
    assert dns.orders[-1] == {"do": "edit_zone", "zone": "example.lan", "updates": "None"}
    body = _press(ready, "zone", "edit_zone", **HERE, updates="secure")
    assert list(body["errors"]) == ["updates"]


def test_rings(ready: TestClient, dns: Dns) -> None:
    def ring(panel: str) -> dict[str, int]:
        found = re.search(r'data-chart="([^"]*)"', _panel(ready, panel))
        assert found
        chart = json.loads(html.unescape(found[1]))
        if panel == "ping_ring":
            assert chart["colors"] == ["green", "red"]
        return dict(zip(chart["labels"], chart["series"][0]["values"], strict=True))

    assert ring("ping_ring") == {"Answers": 1, "No answer": 1}
    assert ring("types_ring") == {"A": 2, "CNAME": 1, "PTR": 1, "SOA": 1, "TXT": 1}
    assert ring("zones_ring") == {"example.lan": 5}
    assert ring("reverse_zones_ring") == {"2.0.192.in-addr.arpa": 1}


def test_only_primary_zones_can_be_changed(ready: TestClient, dns: Dns) -> None:
    dns.kinds["example.lan"] = "Secondary"
    _read(ready)
    page = _entries(ready)
    assert "read-only here" in page and "remove_entries" not in page and "Edit web" not in page
    assert "cannot be added" in _panel(ready, "add_entry", **HERE)
    form = _drawer(ready, "zone", **HERE)
    assert 'data-field="storage"' not in form and "on its primary server" in form
    body = _press(ready, "entries", "remove_entries", **HERE, entry=_id("web", "A", UP))
    assert not body["ok"] and dns.orders == []


def test_workflows(ready: TestClient, dns: Dns) -> None:
    offered = {
        a["short_name"] for a in ready.get("/api/actions").json() if a["plugin"] == "msft_dns"
    }
    looks = {"read_zone", "check_zone", "check_entry", "compare_zone"}
    assert offered == {"list", "add_entry", "remove_entry", "add_zone"} | looks
    given = {"domain": "example.lan", "hostname": "app", "type": "CNAME", "value": "web"}
    assert _run(ready, "add_entry", **given).ok
    assert ("app", "CNAME", "web.example.lan.") in dns.zones["example.lan"]
    assert _run(ready, "remove_entry", **given).ok
    assert ("app", "CNAME", "web.example.lan.") not in dns.zones["example.lan"]


def test_looking_at_a_zone(ready: TestClient, dns: Dns) -> None:
    here = {"domain": "example.lan"}
    dns.zones["example.lan"][("new", "MX", "10 Mail.example.lan.")] = 60  # not read before
    r = _run(ready, "read_zone", **here)
    assert r.ok and r.output.splitlines() == [
        "db A 192.0.2.11",
        "new MX 10 mail.example.lan",
        "note TXT <b>hi</b>",
        "web A 192.0.2.10",
        "www CNAME web.example.lan",
    ]
    web = here | {"type": "A", "hostname": "Web.example.lan"}
    for value in ("", UP):
        assert _run(ready, "check_entry", **web, value=value).output == "present"
    r = _run(ready, "check_entry", **web, value="192.0.2.99")
    assert not r.ok and r.output == "missing" and f"It has {UP}." in r.message
    assert _run(ready, "check_entry", **web, value="192.0.2.99", must=False).ok
    assert not _run(ready, "check_entry", **here, type="A", hostname="nope").ok

    for more, answer in (({"value": UP}, True), ({"value": "192.0.2.99"}, False)):
        assert _run(ready, "check_entry", **web, **more).answer is answer
    wanted = "# ours\nweb A 192.0.2.10\nwww.example.lan. cname web\n"
    assert _run(ready, "compare_zone", **here, records=wanted).output == "same"
    r = _run(ready, "compare_zone", **here, records=wanted + "db A 192.0.2.99", must=False)
    assert r.ok and r.output == "Missing: db A 192.0.2.99 (there is 192.0.2.11)"
    r = _run(ready, "compare_zone", **here, records=wanted, exact=True)
    assert r.answer is False
    assert not r.ok and "Not in the list: db A 192.0.2.11" in r.output and "SOA" not in r.output
    assert "Line 1" in _run(ready, "compare_zone", **here, records="web A").message
    assert dns.orders == []


def test_whether_a_zone_is_there(ready: TestClient, dns: Dns) -> None:
    dns.zones["later.lan"] = {}  # not read before
    dns.kinds["later.lan"] = "Forwarder"
    dns.unreadable = "example.lan"  # but it is there
    for name in ("later.lan", "Example.lan.", "2.0.192.in-addr.arpa"):
        r = _run(ready, "check_zone", domain=name)
        assert r.ok and r.answer is True and r.output == "present", name
    assert "later.lan (Forwarder)" in _run(ready, "check_zone", domain="later.lan").message
    r = _run(ready, "check_zone", domain="nope.lan")
    assert not r.ok and r.answer is False and r.output == "missing"
    r = _run(ready, "check_zone", domain="nope.lan", must=False)
    assert r.ok and r.answer is False
    del dns.zones["later.lan"]  # it asks the server, not what was read before
    assert _run(ready, "check_zone", domain="later.lan").answer is False
    dns.error = ConnectionError("no route")
    r = _run(ready, "check_zone", domain="example.lan", must=False)
    assert not r.ok and r.answer is None and dns.orders == []


def test_the_example_is_a_list() -> None:
    lines = msft_dns._EXAMPLE
    assert compare.text(compare.listed("example.lan", lines)).splitlines() == sorted(
        lines.splitlines()
    )


def test_no_answer_is_not_the_same_as_missing(ready: TestClient, dns: Dns) -> None:
    given = {"type": "A", "hostname": "web", "must": False}
    r = _run(ready, "check_entry", domain="nope.lan", **given)
    assert not r.ok and "no zone nope.lan" in r.message
    dns.unreadable = "example.lan"
    r = _run(ready, "check_entry", domain="example.lan", **given)
    assert not r.ok and "could not be read" in r.message and not r.output and r.answer is None
    dns.error = ConnectionError("no route")
    assert not _run(ready, "read_zone", domain="example.lan").ok


# ------------------------------------------------------------------ what goes wrong
def test_the_server_refuses(ready: TestClient, dns: Dns) -> None:
    dns.refuses = "Failed to create resource record <x>."
    given = {"hostname": "x", "type": "A", "value": "192.0.2.20", "ttl": ""}
    done = _job(ready, _press(ready, "add_entry", "add_entry", **HERE, **given))
    assert not done["ok"] and done["message"] == dns.refuses
    assert "resource record &lt;x&gt;." in _entries(ready)  # until something else is done
    dns.refuses = ""
    _read(ready)
    assert "resource record" not in _entries(ready)


def test_no_connection(ready: TestClient, dns: Dns) -> None:
    dns.error = LoginRefusedError("The machine refused the username or password.")
    result = _run(ready, "list")
    assert not result.ok
    page = _panel(ready, "zones")
    assert "refused the username" in page and "older" in page and "example.lan" in page
    dns.error = RuntimeError("password=secret")
    assert "secret" not in _run(ready, "list").message


def test_a_zone_that_cannot_be_read(ready: TestClient, dns: Dns) -> None:
    dns.unreadable = "example.lan"
    result = _run(ready, "list")
    assert not result.ok and "example.lan: The zone is not loaded." in result.output
    page = _entries(ready)
    assert "could not be read: The zone is not loaded." in page and UP in page


def test_what_was_read_survives_a_restart(ready: TestClient, settings: Settings) -> None:
    async def again() -> int:
        other = MsftDnsPlugin(_plugin(ready).ctx)
        await other.setup()
        await other.teardown()
        return len(other._states["dns1"].zones)

    assert _call(ready, again) == 2


def test_other_hosts_are_left_alone(ready: TestClient) -> None:
    ready.put("/api/plugins/msft_dns/tag", json={"tag": "apt"})  # t1 is a Linux host
    assert "No DNS servers yet" in _panel(ready, "zones")


@pytest.mark.parametrize(
    ("panel", "action", "params"),
    [
        ("servers", "list", {"host": "t1"}),
        ("servers", "list", {}),
        ("zone", "remove_zone", {"host": "dns1", "zone": "nope.lan"}),
        ("zones", "ping_off", {"host": "dns1", "zone": "nope.lan"}),
        ("zones", "ping_off", {}),
        ("zone", "edit_zone", {"host": "dns1", "zone": "nope.lan"}),
        ("entries", "remove_entries", {**HERE, "selected": "nope A 1"}),
        ("entries", "remove_entries", {**HERE, "selected": ""}),
        ("add_entry", "add_entry", {**HERE, "type": "SOA", "value": "x"}),
        ("add_entry", "add_entry", {**HERE, "type": "A", "value": "web"}),
        ("add_entry", "add_entry", {**HERE, "type": "A", "value": UP, "ttl": "-1"}),
        ("add_entry", "add_entry", {**HERE, "type": "A", "value": UP, "hostname": "a b"}),
        ("add_zone", "add_zone", {"host": "dns1", "domain": "x y"}),
        ("add_zone", "add_zone", {"host": "dns1", "domain": "x.lan", "storage": "?"}),
        ("entry", "edit_entry", {**HERE, "entry": "x", "value": UP, "ttl": "1"}),
    ],
)
def test_what_a_browser_sends_is_checked(
    ready: TestClient, dns: Dns, panel: str, action: str, params: dict[str, str]
) -> None:
    body = _press(ready, panel, action, **params)
    assert not body["ok"] and body["toast"]["message"], body
    assert "didn't work" not in body["toast"]["message"]  # not a crash
    assert dns.orders == []


def test_values() -> None:
    zone = "example.lan"
    assert entry_value("SRV", "0 100 389 dc1", zone)[1] == {
        "Priority": 0,
        "Weight": 100,
        "Port": 389,
        "DomainName": "dc1.example.lan.",
    }
    assert entry_value("CNAME", "other.example.com", zone)[0] == "other.example.com."
    for type_, bad in (
        ("A", "2001:db8::1"),
        ("AAAA", "192.0.2.1"),
        ("AAAA", "fe80::1%eth0"),
        ("MX", "mail"),
        ("MX", "70000 mail"),
        ("SRV", "1 2 mail"),
        ("CNAME", "a..b"),
        ("CNAME", ""),
        ("TXT", " "),
        ("HINFO", "x"),
    ):
        with pytest.raises(ValueError):
            entry_value(type_, bad, zone)
    with pytest.raises(ValueError, match="full name"):
        entry_value("PTR", "web", "2.0.192.in-addr.arpa")


def test_names() -> None:
    for given, expected in {
        "": "@",
        "Example.lan.": "@",
        "web.EXAMPLE.lan": "web",
        "a.b": "a.b",
        "*": "*",
        "*.dev": "*.dev",
        "_ldap._tcp": "_ldap._tcp",
    }.items():
        assert entry_name(given, "example.lan") == expected
    for bad in ("a b", "a..b", "x" * 64, "a.*", "'"):
        with pytest.raises(ValueError):
            entry_name(bad, "example.lan")


def test_reverse_zones() -> None:
    assert new_zone("example.lan.") == "example.lan"
    assert new_zone("10.0.0.0/8") == "10.in-addr.arpa"
    assert new_zone("192.0.2.0/24") == "2.0.192.in-addr.arpa"
    assert new_zone("2001:db8::/32") == "8.b.d.0.1.0.0.2.ip6.arpa"
    for bad in (
        "192.0.2.0/25",
        "192.0.2.1/24",
        "192.0.2.1/32",
        "0.0.0.0/0",
        "x/24",
        "2001:db8::/33",
    ):
        with pytest.raises(ValueError):
            new_zone(bad)


# ------------------------------------------------------------------ the new parts of the plugin API
def test_the_store_is_never_purged(client: TestClient, settings: Settings) -> None:
    rt, ctx = _rt(client), _plugin(client).ctx

    async def check() -> tuple[Any, Any]:
        await ctx.store.set("k", {"a": 1})
        await ctx.cache.set("k", 2)
        async with rt.db.session() as s:
            for model in (PluginStoreRecord, PluginCacheRecord):
                rec = await s.get(model, ("msft_dns", "k"))
                assert rec
                rec.updated_at = datetime.now(UTC) - timedelta(days=400)
            await s.commit()
        await purge(rt.db)
        return await ctx.store.get("k"), await ctx.cache.get("k")

    kept, gone = _call(client, check)
    assert kept.value == {"a": 1} and gone is None


def test_settings_of_plugins(client: TestClient) -> None:
    url = "/api/plugins/msft_dns/settings"
    assert client.put(url, json={"settings": {"ping": "maybe"}}).status_code == 422
    assert client.put(url, json={"settings": {"nope": True}}).status_code == 422
    none = "/api/plugins/static_inventory/settings"
    assert client.put(none, json={"settings": {}}).status_code == 404
    r = client.put(url, json={"settings": {"ping": False}})
    assert r.json() == {"settings": {"ping": False, "ping_interval": 60, "hide_system": True}}
    assert _plugin(client).ctx.settings() == {
        "ping": False,
        "ping_interval": 60,
        "hide_system": True,
    }
    given = MsftDnsPlugin.manifest.model_dump()
    # Secrets are allowed since plugin API 7.12, in a vault of the plugin's own; SSH keys are not.
    key = {"name": "x", "label": "X", "type": "ssh_key"}
    with pytest.raises(ValueError, match="settings cannot be SSH keys"):
        PluginManifest(**{**given, "settings": [key]})


def test_settings_survive_a_restart(client: TestClient, settings: Settings) -> None:
    client.put("/api/plugins/msft_dns/settings", json={"settings": {"ping": False}})
    with TestClient(create_app(settings)) as other:
        assert _plugin(other).ctx.settings() == {
            "ping": False,
            "ping_interval": 60,
            "hide_system": True,
        }


def test_ping_for_plugins(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _plugin(client).ctx
    assert _call(client, ctx.ping, UP).latency_ms == 1.2
    assert _call(client, ctx.ping, DOWN).ok is False

    async def forbidden(address: str) -> tuple[float | None, str]:
        raise PingUnavailableError("no")

    monkeypatch.setattr("majakka.core.ping.ping", forbidden)
    reply = _call(client, ctx.ping, UP)
    assert reply.ok is None and "not allowed" in reply.message


def test_links_to_odd_names(ready: TestClient, dns: Dns) -> None:
    dns.zones["0/25.2.0.192.in-addr.arpa"] = {("a&b", "A", UP): 60}
    _read(ready)
    assert quote("0/25.2.0.192.in-addr.arpa", safe="") in _panel(ready, "zones")
    assert "a&amp;b" in _entries(ready, "0/25.2.0.192.in-addr.arpa")


def test_cells_that_filter() -> None:
    assert Cell(text="a", filter="host", value="1", chosen=True).chosen
    for wrong in (
        {"filter": "host"},
        {"value": "1"},
        {"chosen": True},
        {"filter": "host", "value": "1", "href": "/"},
    ):
        with pytest.raises(ValueError):
            Cell(text="a", **wrong)


def test_forms_that_follow_a_choice(ready: TestClient) -> None:
    form = _panel(ready, "add_entry", **HERE)
    assert "field select narrow" in form and "MX: 10 mail" not in form
    assert '"SRV": "priority weight port server"' in html.unescape(form)
    assert "Ping it" in form and 'data-when="{"type": "A"}"' in html.unescape(form)

    kind = InputField(name="type", label="T", type="select", choices={"a": "A", "b": "B"})  # type: ignore[arg-type]
    text = InputField(name="x", label="X", when={"type": "a"}, placeholders={"type": {"b": "?"}})
    go = Button(action="go", label="Go")
    assert Form(fields=[kind, text], button=go).fields == [kind, text]
    wrong = InputField(name="x", label="X", placeholders={"type": {"c": "?"}})
    for make in (
        lambda: Form(fields=[kind, wrong], button=go),
        lambda: Form(fields=[text, kind], button=go),
        lambda: Filters(fields=[kind, text]),
        lambda: InputField(name="x", label="X", narrow=True),
        lambda: Button(action="go", label="Go", icon="power", on=False, status="warning"),  # type: ignore[arg-type]
        lambda: Button(action="go", label="Go", note="?"),
    ):
        with pytest.raises(ValueError):
            make()


def test_a_zone_can_be_a_favorite(ready: TestClient) -> None:
    def stars(page: str) -> list[str]:
        return re.findall(r'class="star" data-favorite="([^"]+)" aria-pressed="(\w+)"', page)

    zones = _panel(ready, "zones")
    table = re.findall(r'data-table-id="([^"]+)"', zones)[0]
    last = stars(zones)[-1][0]
    data = {"csrf": csrf_from(ready, "/hosts"), "table": table, "key": last, "on": "1"}
    assert ready.post("/tables/favorite", data=data).status_code == 204
    assert stars(_panel(ready, "zones"))[0] == (last, "true")  # at the top
