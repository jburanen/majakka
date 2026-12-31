"""The Topology page: hosts, what runs on them, and their networks, as the plugins know them."""

from __future__ import annotations

import asyncio
import json
from typing import Any, cast

from fastapi.testclient import TestClient

from conftest import READER_PASSWORD, csrf_from, login
from majakka.core.impact import ImpactService
from majakka.core.models import Connection, Host
from majakka.core.plugins import LinkedInterface, LinkedItem, Plugin
from majakka.core.topology import Topology, topology

EMPTY = {
    "arrange": "groups",
    "moved": {},
    "moved_groups": {},
    "moved_rows": {},
    "folds": {},
    "hidden": [],
    "arranged": None,
    "arranged_columns": None,
    "arranged_rows": None,
    "groups": [],
}


class Fake:
    """Stands for a plugin."""

    def __init__(
        self,
        items: dict[str, list[LinkedItem]],
        interfaces: dict[str, list[LinkedInterface]] | None = None,
    ) -> None:
        self.items = items
        self.cards = interfaces or {}

    async def linked_items(self, host: Host) -> list[LinkedItem]:
        return self.items.get(host.id, [])

    async def interfaces(self, host: Host) -> list[LinkedInterface]:
        if host.id == "broken":
            raise RuntimeError("no")
        return self.cards.get(host.id, [])


def _host(id: str, address: str) -> Host:
    return Host(id=id, name=id, connection=Connection(address=address))


def _vm(name: str, **more: Any) -> LinkedItem:
    return LinkedItem(id=name, kind="virtual machine", name=name, names=(name,), **more)


def _found(plugins: dict[str, Fake], hosts: list[Host], hidden: str = "") -> Topology:
    impact = ImpactService(
        lambda _: list(plugins), lambda i: cast(Plugin, plugins[i]), lambda: hosts
    )
    return asyncio.run(topology(impact, hosts, lambda p: p != hidden))


def test_what_runs_on_what() -> None:
    hosts = [_host("pve", "192.0.2.1"), _host("web", "192.0.2.2"), _host("broken", "192.0.2.3")]
    project = LinkedItem(id="p", kind="Docker project", name="shop")
    inside = LinkedItem(id="c", kind="Docker container", name="app", parent="p", running=False)
    cards = [
        LinkedInterface(id="vmbr0", kind="network bridge", name="vmbr0", on=("eno1", "gone")),
        LinkedInterface(id="eno1", kind="network interface", name="eno1", active=False),
    ]
    pve = Fake(
        {"pve": [_vm("web", networks=("vmbr0",)), _vm("other", networks=("vmbr0", "gone"))]},
        {"pve": cards},
    )
    plugins = {"proxmox": pve, "docker": Fake({"web": [project, inside]})}
    found = _found(plugins, hosts)
    by = {n.name: n for n in found.nodes}
    assert len(by) == len(found.nodes) == 8  # the guest "web" is the host "web"
    assert by["web"].parent == "host:pve" and by["web"].group == "host"
    assert by["web"].kind == "Host, virtual machine" and by["web"].status == "up"
    assert by["other"].parent == "host:pve" and by["shop"].parent == "host:web"
    assert by["app"].parent == by["shop"].id and by["app"].status == "down"
    assert by["pve"].parent == by["broken"].parent == "" and by["eno1"].status == "down"
    links = {(x.source, x.target) for x in found.links}
    bridge = by["vmbr0"].id
    wanted = {(bridge, by["eno1"].id), ("host:web", bridge), (by["other"].id, bridge)}
    assert links == wanted
    # Without access to a plugin, nothing that only it knows is there.
    less = _found(plugins, hosts, hidden="proxmox")
    assert {n.name for n in less.nodes} == {"pve", "web", "broken", "shop", "app"}
    assert not less.links and all(n.parent == "" for n in less.nodes if n.group == "host")


def test_hosts_are_never_on_each_other_in_a_circle() -> None:
    hosts = [_host("a", "192.0.2.1"), _host("b", "192.0.2.2")]
    found = _found({"proxmox": Fake({"a": [_vm("b")], "b": [_vm("a")]})}, hosts)
    assert {n.name: n.parent for n in found.nodes} == {"a": "", "b": "host:a"}


def test_the_page_and_the_arrangement_of_each_user(client: TestClient) -> None:
    page = client.get("/topology")
    assert "/static/topology.js" in page.text and "data-csrf=" in page.text
    assert 'href="/topology"' in client.get("/").text  # shown at first, in the sidebar
    data = client.get("/topology/data").json()
    assert data["nodes"] and data["view"] == EMPTY
    host = data["nodes"][0]
    assert host["group"] == "host" and host["href"].endswith("%2Fdetails")
    csrf = csrf_from(client, "/")

    def save(view: Any, token: str = csrf) -> int:
        sent = {"csrf": token, "view": json.dumps(view)}
        return client.post("/topology/view", data=sent).status_code

    mine = {"moved": {host["id"]: [10, -5.5]}, "folds": {host["id"]: False}, "hidden": ["Network"]}
    mine = EMPTY | mine | {"arrange": "columns", "moved_groups": {host["id"]: [1, 2]}}
    assert save(mine) == 204
    assert client.get("/topology/data").json()["view"] == mine
    shop = {"name": "Web <shop>", "nodes": [host["id"], "item:gone"]}  # may come back
    more = {"arranged": {"folds": {host["id"]: True}, "hidden": []}, "groups": [shop]}
    more["arranged_columns"] = more["arranged_rows"] = more["arranged"]
    mine |= more | {"arrange": "rows", "moved_rows": {host["id"]: [3, 4]}}
    assert save(mine) == 204
    assert client.get("/topology/data").json()["view"] == mine
    for wrong in ({"name": "", "nodes": ["x"]}, {"name": "x", "nodes": []}, {"name": "x"}):
        assert save({"groups": [wrong]}) == 400
    assert save({"groups": [shop | {"name": "x" * 81}]}) == 400
    assert save({"moved": {"x": [1e9, 0]}}) == 400 and save({"other": 1}) == 400
    assert save({"arrange": "circle"}) == 400
    assert save(mine, "wrong") == 400
    client.cookies.clear()
    assert client.get("/topology/data", follow_redirects=False).status_code in (303, 401)
    login(client, "reader", READER_PASSWORD)
    assert client.get("/topology/data").json()["view"] == EMPTY
