"""The Windows DHCP plugin, with a DHCP server that answers as the scripts in server.py do.
See test_msft_dhcp_scripts.py for the scripts themselves."""

from __future__ import annotations

import base64
import html
import json
import re
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from conftest import csrf_from, drawer_get
from majakka.core.inventory import HostSpec
from majakka.core.plugins import PluginTier
from majakka.core.runtime import Runtime
from majakka.core.transport import CommandResult, LoginRefusedError
from majakka.plugins.msft_dhcp import MsftDhcpPlugin
from majakka.plugins.msft_dhcp.server import (
    CHANGE,
    Range,
    Scope,
    client_id,
    domain_name,
    exclusions,
    exclusions_text,
    lease_text,
    lease_time,
    new_network,
    new_range,
    search_list,
    search_names,
)

HOST = {
    "id": "dhcp1",
    "name": "dhcp1",
    "address": "192.0.2.67",
    "os_type": "windows",
    "ping": False,
    "tags": ["msft-dhcp"],
    "settings": {"username": "EXAMPLE\\majakka", "password": "windows-password"},
}
UP, DOWN, IDLE, BAD = "192.0.2.10", "192.0.2.11", "192.0.2.100", "192.0.2.12"  # see conftest.py
LAB = "192.0.2.0"
MAC = "00-00-5e-00-53-0"  # and one more digit


def _address(address: str, client: str, name: str, state: str, **more: Any) -> dict[str, Any]:
    reserved = "Reservation" in state
    given = {"address": address, "client": client, "name": name, "state": state}
    return {**given, "description": "", "reserved": reserved, "expires": None, **more}


def _scope(id: str, **more: Any) -> dict[str, Any]:
    net = id.removesuffix(".0")
    return {
        "id": id,
        "mask": "255.255.255.0",
        "name": "Lab",
        "description": "",
        "first": f"{net}.10",
        "last": f"{net}.19",
        "active": True,
        "lease": 8 * 86400,
        "router": [f"{net}.1"],
        "dns": [],
        "domain": "",
        "relation": "",
        "partner": "",
        "excluded": [],
        "addresses": [],
        "problem": "",
        **more,
    }


class Dhcp:
    """The server."""

    def __init__(self, name: str = "dhcp1") -> None:
        self.names = [name.upper(), f"{name}.example.lan"]
        self.scopes: dict[str, dict[str, Any]] = {
            LAB: _scope(
                LAB,
                addresses=[
                    _address(IDLE, MAC + "3", "printer", "InactiveReservation"),
                    _address(UP, MAC + "1", "<b>web</b>", "ActiveReservation"),
                    _address(
                        DOWN, MAC + "2", "laptop", "Active", expires="2026-12-31T12:00:00.0000000Z"
                    ),
                    _address(BAD, "", "BAD_ADDRESS", "Declined"),
                ],
            ),
            "198.51.100.0": _scope("198.51.100.0", name="Guests", active=False, lease=0),
        }
        self.options: dict[str, Any] = {"dns": ["192.0.2.53"], "domain": "example.lan"}
        self.orders: list[dict[str, Any]] = []
        self.error: Exception | None = None  # when it connects
        self.refuses = ""  # changes, with this text
        self.unreadable = ""  # a scope

    async def __aenter__(self) -> Dhcp:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        found = re.match(r"\$given = '([A-Za-z0-9+/=]*)'\n", command)
        assert found, command[:200]
        order = json.loads(base64.b64decode(found[1]))
        if command.endswith(CHANGE):
            answers = self.change(order)
        else:
            shown = [s for s in self.scopes.values() if order["scopes"] in ([], [s["id"]])]
            bad: dict[str, Any] = {"addresses": [], "problem": "Access is denied."}
            answers = [{"names": self.names}, {"options": self.options}]
            answers += [{"scope": s | (bad if s["id"] == self.unreadable else {})} for s in shown]
        done = answers if answers and "error" in answers[-1] else [*answers, {"done": True}]
        return CommandResult(0, "\n".join(json.dumps(a) for a in done), "")

    def change(self, order: dict[str, Any]) -> list[dict[str, Any]]:
        self.orders.append(order)
        if self.refuses:
            return [{"error": self.refuses}]
        do, id = order.pop("do"), order.pop("scope")
        if do == "server_option":
            key = order["option"]
            self.options[key] = order[key]
        elif do == "add_scope":
            self.scopes[id] = _scope(id) | order
        elif do == "remove_scope":
            del self.scopes[id]
        elif do == "edit_scope":
            self.scopes[id] |= order
        elif do in ("enable_scope", "disable_scope"):
            self.scopes[id]["active"] = do == "enable_scope"
        else:
            there = {a["address"]: a for a in self.scopes[id]["addresses"]}
            answers = []
            if do == "remove":
                for a in order["addresses"]:
                    if there.pop(a["address"], None):
                        answers.append({"removed": a["address"]})
                    else:
                        answers.append({"gone": a["address"]})
            else:
                if do == "edit_reservation":
                    del there[order.pop("old")["address"]]
                there[order["address"]] = _address(state="InactiveReservation", **order)
            self.scopes[id]["addresses"] = list(there.values())
            return answers
        return []


def _rt(client: TestClient) -> Runtime:
    return client.app.state.runtime  # type: ignore[attr-defined,no-any-return]


def _plugin(client: TestClient) -> MsftDhcpPlugin:
    plugin = _rt(client).plugins.get("msft_dhcp")
    assert isinstance(plugin, MsftDhcpPlugin)
    return plugin


def _call(client: TestClient, function: Any, *args: Any) -> Any:
    return client.portal.call(function, *args)  # type: ignore[union-attr]


@pytest.fixture
def dhcp(setup_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Dhcp:
    found = Dhcp()

    async def open_(_: Any) -> Dhcp:
        if found.error:
            raise found.error
        return found

    monkeypatch.setattr(_rt(setup_client).transports, "open", open_)
    return found


@pytest.fixture
def ready(client: TestClient, dhcp: Dhcp) -> TestClient:
    """With the host, after it was read and pinged once."""
    r = client.post("/api/hosts", json=HOST)
    assert r.status_code == 201, r.text
    _read(client)
    _ping(client)
    return client


def _run(client: TestClient, action: str, /, **inputs: Any) -> Any:
    host = _rt(client).inventory.get("dhcp1")
    return _call(client, _plugin(client).run_action, action, host, inputs)


def _read(client: TestClient) -> None:
    result = _run(client, "list")
    assert result.ok, result


def _ping(client: TestClient) -> None:
    _call(client, _plugin(client)._ping_once)


DRAWERS = ("add_scope", "scope", "server_option", "add_reservation", "address")


def _drawer(client: TestClient, drawer: str, status: int = 200, **view: str) -> str:
    r = drawer_get(client, f"/drawers/msft_dhcp/{drawer}?{urlencode(view)}")
    assert r.status_code == status, r.text
    return r.text


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/msft_dhcp/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


HERE = {"host": "dhcp1", "scope": LAB}


def _addresses(client: TestClient, **view: str) -> str:
    return _panel(client, "addresses", **HERE, **view)


def _text(page: str) -> str:
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page).split()))


def _rows(page: str) -> list[str]:
    return [r for r in re.findall(r"<tr>.*?</tr>", page, re.DOTALL) if "<td" in r]


def _row(page: str, word: str) -> str:
    """The row of a table with this in a cell of its own."""
    found = [r for r in _rows(page) if f">{word}<" in r]
    assert len(found) == 1, (word, _rows(page))
    return found[0]


def _powers(row: str) -> list[tuple[str, str]]:
    """The power buttons in a row: on, off, failing or disabled, and their tooltips."""
    found = re.findall(r'class="power (\w+) icon-button" title="([^"]*)"([^>]*)', row)
    return [
        ("disabled" if rest.endswith(" disabled") else look, html.unescape(hint))
        for look, hint, rest in found
    ]


def _press(client: TestClient, panel: str, action: str, /, **params: str) -> Any:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    kind = "drawers" if panel in DRAWERS else "dashboard/panels"
    r: Response = client.post(f"/{kind}/msft_dhcp/{panel}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    body = r.json()
    if "message" in body:  # a drawer that stays open says it itself
        body["toast"] = {"message": body["message"] or " ".join(body["errors"].values())}
    return body


def _job(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    assert body["ok"], body

    async def settle() -> None:
        for task in list(_rt(client).jobs._tasks):
            await task

    _call(client, settle)
    (step,) = client.get(f"/api/jobs/{body['toast']['job']}").json()["results"]["steps"]
    return step["hosts"]["dhcp1"]  # type: ignore[no-any-return]


# ------------------------------------------------------------------ what is shown
def test_it_is_a_core_plugin(client: TestClient) -> None:
    loaded = _rt(client).plugins.plugins["msft_dhcp"]
    m = loaded.instance.manifest
    assert loaded.tier is PluginTier.CORE
    assert (m.short_name, m.long_name) == ("msft-dhcp", "Windows DHCP")
    page = client.get("/plugins/msft_dhcp")
    assert page.status_code == 200 and "Windows DHCP" in page.text
    assert "No DHCP servers yet" in _panel(client, "scopes")


def test_scopes(ready: TestClient) -> None:
    page = _panel(ready, "scopes")
    lab, guests = _text(_row(page, f"{LAB}/24")), _text(_row(page, "198.51.100.0/24"))
    # Three of the addresses are in the range; the printer is not.
    assert "Lab" in lab and "3 of 10" in lab and "192.0.2.10 - 192.0.2.19" in lab and "8d" in lab
    assert "1 of 2" in lab  # those that answer
    assert "0 of 10" in guests and "unlimited" in guests
    assert _powers(_row(page, f"{LAB}/24")) == [
        ("on", f"Deactivate {LAB}"),
        ("on", f"Don't ping addresses in {LAB}"),
    ]
    assert _powers(_row(page, "198.51.100.0/24"))[0] == ("off", "Activate 198.51.100.0")
    assert "Scopes on dhcp1" in page
    assert '<span style="width: 30.0%"></span>' in _row(page, f"{LAB}/24")  # the bar of 3 of 10
    assert "198.51.100.1" in guests  # the router
    head = " ".join(re.findall(r"<th[^>]*>(.*?)</th>", page, re.DOTALL))
    assert "DNS servers" in head and "Lease" in head and "Description" in head
    places = dict(re.findall(r'data-column="([^"]+)" data-place="(\d+)"', page))
    hidden = re.search(r'<table [^>]*class="([^"]*)"', page)
    wanted = f"hide-{places['DNS search list']} hide-{places['Failover with']}"
    assert hidden and hidden[1] == wanted  # until they are turned on
    assert re.search(r"dhcp1.*2.*3", _text(_panel(ready, "servers")))


def test_inherited_options_are_grey(ready: TestClient, dhcp: Dhcp) -> None:
    # The scopes have no DNS servers of their own, so they have those of the server.
    inherited = '<span class="muted" title="Inherited from dhcp1">192.0.2.53</span>'
    assert inherited in _row(_panel(ready, "scopes"), f"{LAB}/24")
    dhcp.options["router"] = ["192.0.2.254"]
    dhcp.scopes[LAB]["router"] = []
    dhcp.scopes[LAB]["dns"] = ["192.0.2.5"]
    _read(ready)
    row = _row(_panel(ready, "scopes"), f"{LAB}/24")
    assert '<span class="muted" title="Inherited from dhcp1">192.0.2.254</span>' in row
    assert "<td>192.0.2.5</td>" in row  # its own


def test_addresses(ready: TestClient) -> None:
    page = _addresses(ready)
    assert [a for r in _rows(page) for a in re.findall(r">(192\.0\.2\.\d+)<", r)] == [
        *(UP, DOWN, BAD, IDLE)  # by number, and not letter by letter
    ]
    assert "&lt;b&gt;web&lt;/b&gt;" in page and "<b>web" not in page
    assert "Reservation" in _row(page, UP) and "In use" in _row(page, UP)
    assert "Lease" in _row(page, DOWN) and "2026-12-31" in _row(page, DOWN)
    assert "Conflict" in _row(page, BAD) and "Not in use" in _row(page, IDLE)
    assert "Edit 192.0.2.10" in page and "Reserve 192.0.2.11" in page
    assert "Reserve" not in _row(page, BAD) and "Remove lease" in _row(page, BAD)
    only = _addresses(ready, leases="true")
    assert f">{DOWN}<" in only and f">{UP}<" not in only
    only = _addresses(ready, reservations="true")
    assert f">{DOWN}<" not in only and f">{UP}<" in only


def test_the_panels_of_the_pages(ready: TestClient) -> None:
    for address, wanted, button in (
        ("", ["servers", "options", "scopes"], "Add Scope"),
        (
            f"/pages/scope?host=dhcp1&scope={LAB}",
            ["scope_servers", "scope_options", "addresses"],
            "Add Reservation",
        ),
    ):
        page = ready.get(f"/plugins/msft_dhcp{address}")
        assert page.status_code == 200 and button in page.text
        shown = page.text.split('id="dashboard"')[1]
        assert re.findall(r'data-panel="msft_dhcp/(\w+)"', shown) == wanted
    # What was a page is a drawer.
    for page_id in ("edit_scope", "address", "server_option"):
        assert ready.get(f"/plugins/msft_dhcp/pages/{page_id}").status_code == 404


def test_readers_change_nothing(reader_client: TestClient, dhcp: Dhcp) -> None:
    rt = _rt(reader_client)

    async def add() -> None:
        await rt.inventory.create(HostSpec.model_validate(HOST))

    _call(reader_client, add)
    _read(reader_client)
    for panel in ("scopes", "addresses", "options"):
        page = _panel(reader_client, panel, **HERE)
        assert "data-action" not in page and "<form" not in page and "%2Fdrawers%2F" not in page
    for drawer in DRAWERS:
        _drawer(reader_client, drawer, 403, **HERE)
    data = {"csrf": csrf_from(reader_client, "/hosts"), "params": json.dumps(HERE)}
    url = "/dashboard/panels/msft_dhcp/scopes/actions/disable_scope"
    assert reader_client.post(url, data=data).status_code == 403
    assert dhcp.orders == []


# ------------------------------------------------------------------ ping
def test_ping(ready: TestClient) -> None:
    page = _addresses(ready)
    assert _powers(_row(page, UP)) == [("on", f"{UP}: answers in 1.2 ms. Don't ping {UP}")]
    down = _row(page, DOWN)
    assert _powers(down)[0][0] == "failing" and ">never<" in down
    # What is not in use is not expected to answer.
    for address in (BAD, IDLE):
        assert _powers(_row(page, address)) == [("disabled", "Only addresses in use are pinged")]


def test_ping_of_several_addresses(ready: TestClient, dhcp: Dhcp) -> None:
    assert "Don&#39;t ping the selected" in _addresses(ready)
    chosen = f"{UP}\n{DOWN}\n{IDLE}"
    body = _press(ready, "addresses", "ping_off", **HERE, selected=chosen)
    text = "2 addresses will not be pinged. 1 of the selected is not in use."
    assert body["ok"] and body["toast"]["message"] == text
    page = _addresses(ready)
    assert _powers(_row(page, UP)) == [("off", f"Ping {UP}")]
    assert _powers(_row(page, DOWN)) == [("off", f"Ping {DOWN}")]
    assert _press(ready, "addresses", "ping_on", **HERE, selected=UP)["ok"]
    assert _powers(_row(_addresses(ready), UP)) != [("off", f"Ping {UP}")]
    for wrong in (IDLE, "192.0.2.99", ""):
        assert not _press(ready, "addresses", "ping_on", **HERE, selected=wrong)["ok"]
    _press(ready, "scopes", "ping_off", **HERE)
    assert "ping the selected" not in _addresses(ready)
    assert dhcp.orders == []


def test_ping_can_be_off(ready: TestClient, dhcp: Dhcp) -> None:
    assert _press(ready, "addresses", "ping_off", **HERE, address=DOWN)["ok"]
    assert _powers(_row(_addresses(ready), DOWN)) == [("off", f"Ping {DOWN}")]
    assert "1 of 1" in _text(_row(_panel(ready, "scopes"), f"{LAB}/24"))
    assert _press(ready, "scopes", "ping_off", **HERE)["ok"]
    assert _powers(_row(_addresses(ready), UP)) == [("disabled", "Pings are off for this scope")]
    assert not _press(ready, "addresses", "ping_on", **HERE, address=DOWN)["ok"]
    assert dhcp.orders == []  # only Majakka changed

    async def again() -> Any:
        other = MsftDhcpPlugin(_plugin(ready).ctx)
        await other.setup()
        await other.teardown()
        return other._off["dhcp1"], len(other._states["dhcp1"].scopes)

    off, scopes = _call(ready, again)  # it survives a restart
    assert (off.scopes, off.addresses, scopes) == ({LAB}, {DOWN}, 2)
    url = "/api/plugins/msft_dhcp/settings"
    assert ready.put(url, json={"settings": {"ping": False}}).status_code == 200
    assert "Last reply" not in _addresses(ready)


# ------------------------------------------------------------------ changes
NEW = {
    "name": "New",
    "first": "203.0.113.50",
    "last": "203.0.113.99",
    "router": "203.0.113.1",
    "dns": "192.0.2.53, 192.0.2.54",
    "domain": "example.lan",
    "lease_time": "1d 12h",
    "excluded": "203.0.113.60-203.0.113.69, 203.0.113.80",
    "description": "",
}


def test_add_a_scope(ready: TestClient, dhcp: Dhcp) -> None:
    given = {**NEW, "network": "203.0.113.0/24", "active": "false"}
    done = _job(ready, _press(ready, "add_scope", "add_scope", host="dhcp1", **given))
    assert done["ok"] and done["message"] == "Added the scope 203.0.113.0."
    new = dhcp.scopes["203.0.113.0"]
    assert (new["mask"], new["lease"], new["active"]) == ("255.255.255.0", 129600, False)
    assert new["excluded"] == [
        {"first": "203.0.113.60", "last": "203.0.113.69"},
        {"first": "203.0.113.80", "last": "203.0.113.80"},
    ]
    assert new["dns"] == ["192.0.2.53", "192.0.2.54"] and new["router"] == ["203.0.113.1"]
    assert ">203.0.113.0/24<" in _panel(ready, "scopes")


def test_edit_a_scope(ready: TestClient, dhcp: Dhcp) -> None:
    link = f"scope%3Fhost%3Ddhcp1%26scope%3D{LAB}"
    assert link in _panel(ready, "scope_servers", **HERE) and link in _panel(ready, "scopes")
    form = _drawer(ready, "scope", **HERE)
    assert 'value="8d"' in form and 'value="192.0.2.1"' in form
    given = {**NEW, "first": "192.0.2.10", "last": "192.0.2.50", "router": ""}
    given["excluded"] = "192.0.2.41 - 192.0.2.50"
    body = _press(ready, "scope", "edit_scope", **HERE, **given)
    assert _job(ready, body)["ok"] and body["href"] is None
    changed = dhcp.scopes[LAB]
    assert (changed["name"], changed["last"], changed["router"]) == ("New", "192.0.2.50", [])
    assert 'value="192.0.2.41 - 192.0.2.50"' in _drawer(ready, "scope", **HERE)
    assert "of 31" in _text(_row(_panel(ready, "scopes"), f"{LAB}/24"))


def test_activate_and_delete_a_scope(ready: TestClient, dhcp: Dhcp) -> None:
    assert _job(ready, _press(ready, "scopes", "disable_scope", **HERE))["ok"]
    assert not dhcp.scopes[LAB]["active"] and "not active" in _addresses(ready)
    assert _job(ready, _press(ready, "scopes", "enable_scope", **HERE))["ok"]
    assert dhcp.scopes[LAB]["active"]
    _press(ready, "addresses", "ping_off", **HERE, address=DOWN)
    assert "2 leases and 2 reservations" in _drawer(ready, "scope", **HERE)
    body = _press(ready, "scope", "remove_scope", **HERE)
    assert _job(ready, body)["ok"] and body["href"] == "/plugins/msft_dhcp"
    assert LAB not in dhcp.scopes and "There is no scope" in _addresses(ready)
    assert _plugin(ready)._off["dhcp1"].addresses == set()


def test_reserve_a_lease(ready: TestClient, dhcp: Dhcp) -> None:
    assert f"address%3D{DOWN}" in _row(_addresses(ready), DOWN)
    form = _drawer(ready, "address", **HERE, address=DOWN)
    assert 'value="laptop"' in form and f'value="{MAC}2"' in form and "Reserve" in form
    given = {"address": DOWN, "client": MAC + "2", "hostname": "laptop", "was": DOWN}
    body = _press(ready, "address", "add_reservation", **HERE, **given)
    assert _job(ready, body)["message"] == f"Reserved {DOWN} for laptop ({MAC}2)."
    assert "Reservation" in _row(_addresses(ready), DOWN)


def test_edit_a_reservation(ready: TestClient, dhcp: Dhcp) -> None:
    _press(ready, "addresses", "ping_off", **HERE, address=UP)
    given = {"client": "00:00:5E:00:53:0A", "hostname": "web", "description": "Rack 1"}
    body = _press(
        ready, "address", "edit_reservation", **HERE, **given, was=UP, address="192.0.2.20"
    )
    assert body["href"] is None and _job(ready, body)["ok"]
    assert dhcp.scopes[LAB]["addresses"][-1] == _address(
        "192.0.2.20", MAC + "a", "web", "InactiveReservation", description="Rack 1"
    )
    # The choice not to ping it goes along.
    assert _plugin(ready)._off["dhcp1"].addresses == {"192.0.2.20"}


def test_remove_addresses(ready: TestClient, dhcp: Dhcp) -> None:
    assert _job(ready, _press(ready, "addresses", "remove_addresses", **HERE, address=UP))["ok"]
    assert dhcp.orders[-1]["addresses"] == [{"address": UP, "client": MAC + "1", "reserved": True}]
    dhcp.scopes[LAB]["addresses"].pop()  # elsewhere
    chosen = f"{DOWN}\n{BAD}"
    done = _job(ready, _press(ready, "addresses", "remove_addresses", **HERE, selected=chosen))
    assert done["ok"] and done["message"].startswith("Removed 1 of 2")  # one is gone already


def test_workflows(ready: TestClient, dhcp: Dhcp) -> None:
    offered = {
        a["short_name"] for a in ready.get("/api/actions").json() if a["plugin"] == "msft_dhcp"
    }
    assert offered == {
        *("list", "add_reservation", "remove_reservation"),
        *("add_scope", "enable_scope", "disable_scope"),
    }
    given = {"scope": LAB, "address": "192.0.2.30", "client": "0000.5e00.5309", "hostname": "nas"}
    assert _run(ready, "add_reservation", **given).ok
    assert dhcp.orders[-1]["client"] == MAC + "9"
    assert _run(ready, "remove_reservation", scope=LAB, address="192.0.2.30").ok
    result = _run(ready, "add_reservation", **(given | {"address": "198.51.100.3"}))
    assert not result.ok and "not in the network" in result.message


# ------------------------------------------------------------------ failover
@pytest.fixture
def two(ready: TestClient, dhcp: Dhcp, monkeypatch: pytest.MonkeyPatch) -> tuple[Dhcp, Dhcp]:
    """Two servers with the scope in failover, both known to Majakka."""
    other = Dhcp("dhcp2")
    for server, partner in ((dhcp, "dhcp2.example.lan"), (other, "192.0.2.67")):
        server.scopes[LAB] |= {"relation": "Lab pair", "partner": partner}

    async def open_(host: Any) -> Dhcp:
        found = other if host.id == "dhcp2" else dhcp
        if found.error:
            raise found.error
        return found

    monkeypatch.setattr(_rt(ready).transports, "open", open_)
    host = HOST | {"id": "dhcp2", "name": "dhcp2", "address": "192.0.2.68"}
    assert ready.post("/api/hosts", json=host).status_code == 201
    _read_both(ready)
    return dhcp, other


def _read_both(client: TestClient) -> None:
    for name in ("dhcp1", "dhcp2"):
        host = _rt(client).inventory.get(name)
        assert _call(client, _plugin(client).run_action, "list", host, {}).ok
    _plugin(client)._pressed = -10.0


def _jobs(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    """The results by host."""
    assert body["ok"], body

    async def settle() -> None:
        for task in list(_rt(client).jobs._tasks):
            await task

    _call(client, settle)
    _plugin(client)._pressed = -10.0  # not busy any more
    (step,) = client.get(f"/api/jobs/{body['toast']['job']}").json()["results"]["steps"]
    return step["hosts"]  # type: ignore[no-any-return]


def test_changes_go_to_both_partners(ready: TestClient, two: tuple[Dhcp, Dhcp]) -> None:
    page = _addresses(ready)
    assert "in failover with dhcp2. Changes are made on both servers." in page
    assert "copy_scope" not in page  # they are the same
    assert "on dhcp1 and dhcp2" in _drawer(ready, "add_reservation", **HERE)
    assert "Delete scope" not in _drawer(ready, "scope", **HERE)  # Windows would refuse
    assert "on dhcp1 and dhcp2?" in _panel(ready, "scopes")
    settings = {**NEW, "first": "192.0.2.10", "last": "192.0.2.50", "excluded": "192.0.2.20"}
    for panel, action, params in (
        ("add_reservation", "add_reservation", RESERVATION),
        ("address", "edit_reservation", {**RESERVATION, "hostname": "x", "was": UP}),
        ("addresses", "remove_addresses", {"address": DOWN}),
        ("scopes", "disable_scope", {}),
        ("scope", "edit_scope", settings),
    ):
        if action == "edit_reservation":
            params = params | {"address": "192.0.2.31", "client": MAC + "8"}
        done = _jobs(ready, _press(ready, panel, action, **HERE, **params))
        assert set(done) == {"dhcp1", "dhcp2"} and all(d["ok"] for d in done.values()), done
    assert len(two[0].orders) == 5 and two[0].orders == two[1].orders
    assert "copy_scope" not in _addresses(ready)


def test_only_one_partner_if_chosen(ready: TestClient, two: tuple[Dhcp, Dhcp]) -> None:
    url = "/api/plugins/msft_dhcp/settings"
    assert ready.put(url, json={"settings": {"both": False}}).status_code == 200
    assert "Changes are only made on dhcp1, as chosen" in _addresses(ready)
    done = _jobs(ready, _press(ready, "scopes", "disable_scope", **HERE))
    assert set(done) == {"dhcp1"} and two[1].orders == []
    assert "not the same on dhcp2: whether it is active." in _addresses(ready)


def test_the_other_scopes_have_no_partner(ready: TestClient, two: tuple[Dhcp, Dhcp]) -> None:
    done = _jobs(ready, _press(ready, "scopes", "enable_scope", **HERE | {"scope": OTHER}))
    assert set(done) == {"dhcp1"} and two[1].orders == []


OTHER = "198.51.100.0"


@pytest.mark.parametrize("what", ["name", "relation", "gone", "two"])
def test_a_partner_that_is_not_known(ready: TestClient, two: tuple[Dhcp, Dhcp], what: str) -> None:
    """If it is not certain which server it is, nothing is changed there."""
    one, other = two
    if what == "name":  # neither says that the other is its partner
        one.scopes[LAB]["partner"] = "dhcp3.example.lan"
        other.scopes[LAB]["partner"] = "dhcp4.example.lan"
    elif what == "relation":
        other.scopes[LAB]["relation"] = "Another pair"
    elif what == "gone":
        del other.scopes[LAB]
    else:  # the same server is there twice
        host = HOST | {"id": "dhcp3", "name": "dhcp3", "address": "192.0.2.69"}
        assert ready.post("/api/hosts", json=host).status_code == 201
        found = _rt(ready).inventory.get("dhcp3")
        state = _plugin(ready)._states["dhcp2"].model_copy(update={"address": "192.0.2.69"})
        _plugin(ready)._states[found.id] = state
    _read_both(ready)
    assert "Majakka does not know that server" in _addresses(ready)
    done = _jobs(ready, _press(ready, "scopes", "disable_scope", **HERE))
    assert set(done) == {"dhcp1"} and other.orders == []
    assert not _press(ready, "addresses", "copy_scope", **HERE)["ok"]


def test_copy_a_scope_to_the_partner(ready: TestClient, two: tuple[Dhcp, Dhcp]) -> None:
    one, other = two
    theirs = other.scopes[LAB]
    theirs |= {"name": "Old", "last": "192.0.2.15", "active": False}
    theirs["addresses"] = [
        _address(UP, MAC + "1", "old name", "ActiveReservation"),
        _address(IDLE, MAC + "7", "another device", "InactiveReservation"),
        _address("192.0.2.77", MAC + "6", "extra", "InactiveReservation"),
    ]
    one.scopes[LAB]["excluded"] = [{"first": "192.0.2.12", "last": "192.0.2.13"}]
    _read_both(ready)
    what = "name, range, excluded addresses, whether it is active, 3 reservations"
    page = _addresses(ready)
    assert f"This scope is not the same on dhcp2: {what}." in page and "Copy to dhcp2" in page
    assert "(differs)" in _panel(ready, "scopes")
    before = json.dumps(one.scopes)
    done = _jobs(ready, _press(ready, "addresses", "copy_scope", **HERE))
    assert done["dhcp2"]["message"] == f"Copied the scope {LAB} from dhcp1: {what}."
    assert one.orders == [] and json.dumps(one.scopes) == before  # it is only read
    for key in ("name", "first", "last", "active", "excluded"):
        assert other.scopes[LAB][key] == one.scopes[LAB][key]
    reserved = {(a["address"], a["client"], a["name"]) for a in theirs["addresses"]}
    assert {a["address"] for a in other.orders[1]["addresses"]} == {IDLE, "192.0.2.77"}
    assert (IDLE, MAC + "3", "printer") in {
        (a["address"], a["client"], a["name"]) for a in other.scopes[LAB]["addresses"]
    }
    assert reserved and "copy_scope" not in _addresses(ready)


def test_a_partner_that_fails(ready: TestClient, two: tuple[Dhcp, Dhcp]) -> None:
    two[1].refuses = "Access is denied."
    done = _jobs(ready, _press(ready, "scopes", "disable_scope", **HERE))
    assert done["dhcp1"]["ok"] and not done["dhcp2"]["ok"]
    page = _addresses(ready)
    assert "dhcp2: Access is denied." in page and "Copy to dhcp2" in page
    # Nothing is copied from a server that cannot be read.
    two[0].unreadable = LAB
    orders = len(two[1].orders)
    done = _jobs(ready, _press(ready, "addresses", "copy_scope", **HERE))
    assert not done["dhcp2"]["ok"] and "could not be read" in done["dhcp2"]["message"]
    assert len(two[1].orders) == orders


# ------------------------------------------------------------------ what goes wrong
def test_the_server_refuses(ready: TestClient, dhcp: Dhcp) -> None:
    dhcp.refuses = "Failed <x>."
    done = _job(ready, _press(ready, "scopes", "disable_scope", **HERE))
    assert not done["ok"] and done["message"] == dhcp.refuses
    assert "Failed &lt;x&gt;." in _panel(ready, "scopes")
    _read(ready)
    assert "Failed" not in _panel(ready, "scopes")


def test_no_connection(ready: TestClient, dhcp: Dhcp) -> None:
    dhcp.error = LoginRefusedError("The machine refused the username or password.")
    assert not _run(ready, "list").ok
    page = _panel(ready, "scopes")
    assert "refused the username" in page and "older" in page and LAB in page
    dhcp.error = RuntimeError("password=secret")
    assert "secret" not in _run(ready, "list").message


def test_a_scope_that_cannot_be_read(ready: TestClient, dhcp: Dhcp) -> None:
    dhcp.unreadable = LAB
    result = _run(ready, "list")
    assert not result.ok and f"{LAB}: Access is denied." in result.output
    page = _addresses(ready)
    assert "could not be read: Access is denied." in page and UP in page


RESERVATION = {"address": "192.0.2.30", "client": MAC + "9", "hostname": "nas"}
SCOPE = {**NEW, "network": "203.0.113.0/24"}


@pytest.mark.parametrize(
    ("panel", "action", "params"),
    [
        ("servers", "list", {"host": "t1"}),
        ("servers", "list", {}),
        ("scopes", "disable_scope", {"host": "dhcp1", "scope": "203.0.113.0"}),
        ("scopes", "ping_off", {}),
        ("scope", "remove_scope", {"host": "dhcp1"}),
        ("addresses", "ping_off", {**HERE, "address": IDLE}),
        ("addresses", "remove_addresses", {**HERE, "selected": "192.0.2.99"}),
        ("addresses", "remove_addresses", {**HERE, "selected": ""}),
        ("add_reservation", "add_reservation", {**HERE, **RESERVATION, "client": "nas"}),
        ("add_reservation", "add_reservation", {**HERE, **RESERVATION, "hostname": " "}),
        ("add_reservation", "add_reservation", {**HERE, **RESERVATION, "address": "192.0.2.255"}),
        ("add_reservation", "add_reservation", {**HERE, **RESERVATION, "address": "198.51.100.9"}),
        ("address", "edit_reservation", {**HERE, **RESERVATION, "was": DOWN}),
        ("add_scope", "add_scope", {"host": "dhcp1"}),
        ("add_scope", "add_scope", {"host": "dhcp1", **SCOPE, "network": "203.0.113.0"}),
        ("add_scope", "add_scope", {"host": "dhcp1", **SCOPE, "first": "203.0.113.100"}),
        ("add_scope", "add_scope", {"host": "dhcp1", **SCOPE, "router": "gateway"}),
        ("add_scope", "add_scope", {"host": "dhcp1", **SCOPE, "excluded": "203.0.113.1"}),
        ("scope", "edit_scope", {**HERE, **NEW}),  # another network
        ("addresses", "copy_scope", HERE),  # not in failover
    ],
)
def test_what_a_browser_sends_is_checked(
    ready: TestClient, dhcp: Dhcp, panel: str, action: str, params: dict[str, str]
) -> None:
    body = _press(ready, panel, action, **params)
    assert not body["ok"] and body["toast"]["message"], body
    assert "didn't work" not in body["toast"]["message"]  # not a crash
    assert dhcp.orders == []


def test_what_is_wrong_is_said_at_the_field(ready: TestClient) -> None:
    for drawer, action, given, field in (
        ("add_scope", "add_scope", {**SCOPE, "network": "203.0.113.0"}, "network"),
        ("add_scope", "add_scope", {**SCOPE, "last": "x"}, "last"),
        ("add_scope", "add_scope", {**SCOPE, "last": "203.0.113.40"}, "first"),
        ("add_scope", "add_scope", {**SCOPE, "lease_time": "x"}, "lease_time"),
        ("add_reservation", "add_reservation", {**RESERVATION, "client": "nas"}, "client"),
        ("add_reservation", "add_reservation", {**RESERVATION, "hostname": ""}, "hostname"),
        ("server_option", "server_option", {"option": "dns", "dns": "nope"}, "dns"),
    ):
        assert field in _press(ready, drawer, action, **{**HERE, **given})["errors"], given


def test_lease_times() -> None:
    for text, seconds in {"8d": 691200, "1D 12h": 129600, "90m": 5400, "Unlimited": 0}.items():
        assert lease_time(text) == seconds
        assert lease_time(lease_text(seconds)) == seconds
    assert lease_text(5430) == "1h 30m 30s"
    for bad in ("", "8", "0d", "59s", "1000d", "d", "8 days", "12h 1d"):
        with pytest.raises(ValueError):
            lease_time(bad)


def test_client_ids() -> None:
    for text in ("00:00:5E:00:53:01", "00005e005301", "0000.5e00.5301", " 00-00-5e-00-53-01 "):
        assert client_id(text) == MAC + "1"
    assert client_id("ff-" + MAC + "1") == "ff-" + MAC + "1"
    for bad in ("", "00:00:5e", "00:00:5e:00:53:0", "00:00:5e:00:53:zz"):
        with pytest.raises(ValueError):
            client_id(bad)


def test_networks_and_names() -> None:
    network = new_network("192.0.2.0/29")
    assert new_range("192.0.2.1", " 192.0.2.6", network) == ("192.0.2.1", "192.0.2.6")
    for bad in ("192.0.2.1/24", "192.0.2.0", "192.0.2.0/31", "0.0.0.0/0", "2001:db8::/64", ""):
        with pytest.raises(ValueError):
            new_network(bad)
    for first, last in (("192.0.2.0", "192.0.2.3"), ("192.0.2.3", "192.0.2.2")):
        with pytest.raises(ValueError):
            new_range(first, last, network)
    assert domain_name("example.lan.") == "example.lan" and domain_name("") == ""
    with pytest.raises(ValueError):
        domain_name("a b")


def test_exclusions() -> None:
    ends = ("192.0.2.10", "192.0.2.99")
    text = "192.0.2.20 - 192.0.2.29, 192.0.2.35"
    found = exclusions("192.0.2.35;192.0.2.20-192.0.2.29,", *ends)
    assert exclusions_text(Range.model_validate(r) for r in found) == text
    assert exclusions("", *ends) == [] and exclusions(text, *ends) == found
    for bad in (
        *("192.0.2.9", "192.0.2.90-192.0.2.100", "192.0.2.30-192.0.2.20", "x", "192.0.2.20-"),
        *("192.0.2.20-192.0.2.30, 192.0.2.30", "192.0.2.20-192.0.2.21-192.0.2.22"),
    ):
        with pytest.raises(ValueError):
            exclusions(bad, *ends)


def test_how_full_a_scope_is() -> None:
    scope = Scope.model_validate(
        _scope(LAB, addresses=[_address(UP, "", "", "Active"), _address(IDLE, "", "", "Active")])
    )
    assert scope.usage == (1, 10)
    scope.excluded = [Range(first="192.0.2.1", last="192.0.2.12")]  # partly in the range
    assert scope.usage == (0, 7)


def test_options(ready: TestClient, dhcp: Dhcp) -> None:
    server = _text(_panel(ready, "options"))
    assert "DNS servers (6) 192.0.2.53" in server and "DNS domain (15) example.lan" in server
    dhcp.scopes[LAB] |= {"dns": ["192.0.2.54"], "search": ["lab.example.lan", "example.lan"]}
    assert _run(ready, "list").ok
    scope = _text(_panel(ready, "scope_options", **HERE))
    assert "DNS servers (6) 192.0.2.54 scope" in scope
    assert "DNS domain (15) example.lan server" in scope
    assert "DNS search list (119) lab.example.lan, example.lan scope" in scope
    assert "lab.example.lan, example.lan" in _panel(ready, "scopes")


def test_search_lists() -> None:
    # example.lan, then lab. and a pointer to example.lan, as RFC 1035 packs them
    packed = [7, *b"example", 3, *b"lan", 0, 3, *b"lab", 0xC0, 0]
    assert search_names([str(b) for b in packed]) == ["example.lan", "lab.example.lan"]
    assert search_names(["0x3", "0x61", "0x62", "0x63", "0x0"]) == ["abc"]
    assert search_names(["a.lan b.lan"]) == ["a.lan", "b.lan"]
    assert search_names(["192", "168"]) == []  # bytes without sense end the list
    assert search_list("a.example.lan, b.example.lan a.example.lan") == [
        "a.example.lan",
        "b.example.lan",
    ]
    with pytest.raises(ValueError):
        search_list("not a_domain!")
    with pytest.raises(ValueError):
        search_list(" ".join(f"{'x' * 60}{n}.example.lan" for n in range(4)))


def test_change_a_server_option(ready: TestClient, dhcp: Dhcp) -> None:
    assert "Change DNS servers (6) on dhcp1" in _panel(ready, "options")
    form = _drawer(ready, "server_option", host="dhcp1", option="dns")
    assert 'value="192.0.2.53"' in form and "DNS servers (6)" in form and "On dhcp1" in form
    body = _press(
        ready,
        "server_option",
        "server_option",
        host="dhcp1",
        option="search",
        search="a.example.lan b.example.lan",
    )
    assert body["href"] is None
    _job(ready, body)
    assert dhcp.options["search"] == ["a.example.lan", "b.example.lan"]
    assert "a.example.lan, b.example.lan" in _panel(ready, "options")
    # Checked before a job starts.
    wrong = _press(ready, "server_option", "server_option", host="dhcp1", option="dns", dns="nope")
    assert not wrong["ok"] and "nope" in json.dumps(wrong)
    assert not _press(ready, "server_option", "server_option", host="dhcp1", option="router")["ok"]
    assert "no such option" in _drawer(ready, "server_option", 404, host="dhcp1", option="router")
