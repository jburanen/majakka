"""What else stops when a host restarts: items of plugins, and the hosts among them."""

from __future__ import annotations

import asyncio
import html
import re
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from conftest import IN_DRAWER, csrf_from, drawer_get
from majakka.core.impact import ImpactService
from majakka.core.jobs import JobKind
from majakka.core.lookups import Lookups
from majakka.core.models import Connection, Host
from majakka.core.plugins import ActionSpec, FieldType, InputField, LinkedItem, Place, Plugin
from majakka.core.topology import topology
from majakka.core.workflows import StepSpec, WorkflowSpec
from majakka.plugins.docker.state import Container, HostState, Project
from majakka.plugins.proxmox.api import Guest, NodeState, Setup
from test_apt import FakeHost
from test_apt import host as host
from test_maintenance import _action, _run, _runtime
from test_maintenance import needs_reboot as needs_reboot


def _host(id: str, address: str, name: str = "") -> Host:
    return Host(id=id, name=name or id, connection=Connection(address=address))


class Fake:
    """Stands for a plugin: what it knows by the id of the host."""

    def __init__(self, **items: list[LinkedItem]) -> None:
        self.items = items

    async def linked_items(self, host: Host) -> list[LinkedItem]:
        if host.id == "broken":
            raise RuntimeError("oops")
        return self.items.get(host.id, [])


def _service(hosts: list[Host], **plugins: Fake) -> ImpactService:
    return ImpactService(lambda _: list(plugins), lambda i: cast(Plugin, plugins[i]), lambda: hosts)


def _vm(id: str, **more: Any) -> LinkedItem:
    return LinkedItem(id=id, kind="virtual machine", name=id, **more)


def _container(id: str, **more: Any) -> LinkedItem:
    return LinkedItem(id=id, kind="container", name=id, **more)


async def test_goes_on_with_the_hosts_that_run_on_it() -> None:
    node, db, web = (
        _host("node", "192.0.2.1"),
        _host("db", "192.0.2.2"),
        _host("w1", "web.example.lan", "Web"),
    )
    service = _service(
        [node, db, web],
        vms=Fake(
            node=[
                _vm("one", addresses=("172.17.0.1", "192.0.2.2")),
                _vm("web", names=("web",)),
                _vm("off", names=("db",), running=False),
            ]
        ),
        boxes=Fake(
            db=[
                LinkedItem(id="p", kind="project", name="shop"),
                _container("b", parent="p"),
                _container("a", parent="p"),
                _container("stopped", parent="p", running=False),
                LinkedItem(id="q", kind="project", name="old", running=False),
                _container("ghost", parent="q"),
            ],
            w1=[_container("proxy")],
        ),
    )
    impact = await service.of(node)
    assert impact.lines() == [
        "virtual machine one (host db)",
        "  project shop",
        "    container b",
        "    container a",
        "virtual machine web (host Web)",
        "  container proxy",
    ]
    assert impact.summary == "2 virtual machines, 1 project, 3 containers"
    assert impact.lines(2)[-1] == "and 4 more"
    # The page of the host shows what is stopped too, but not what is on other hosts.
    assert [k.item.id for k in await service.items(node)] == ["one", "web", "off"]
    assert not await service.of(_host("other", "192.0.2.9"))


async def test_the_tree_goes_on_with_what_is_stopped() -> None:
    node, db, web = (_host(i, f"192.0.2.{n}") for n, i in enumerate(("node", "db", "web"), 1))
    service = _service(
        [node, db, web],
        vms=Fake(
            node=[_vm("db", names=("db",)), _vm("web", names=("web",), running=False), _vm("x")],
            web=[_vm("node", names=("node",))],  # a misleading name
        ),
        boxes=Fake(
            db=[
                LinkedItem(id="p", kind="project", name="shop"),
                _container("a", parent="p"),
                _container("b", parent="p", running=False),
            ],
            web=[_container("proxy")],
        ),
    )

    async def tree(*plugins: str) -> list[tuple[int, str, bool]]:
        found = await service.tree(node, lambda i: i in plugins)
        return [(k.depth, k.item.id, k.item.running) for k in found]

    assert await tree("vms", "boxes") == [
        (0, "db", True),
        (1, "p", True),
        (2, "a", True),
        (2, "b", False),
        (0, "web", False),
        (1, "node", False),
        (1, "proxy", False),  # it ran when it was last read, but its host is off
        (0, "x", True),
    ]
    assert await tree("vms") == [
        (0, "db", True),
        (0, "web", False),
        (1, "node", False),
        (0, "x", True),
    ]
    assert await tree("boxes") == []  # not to be seen on what the user cannot read


async def test_misleading_names_and_broken_plugins() -> None:
    a, b = _host("a", "192.0.2.1"), _host("b", "192.0.2.2")
    circle = Fake(a=[_vm("b", names=("b",))], b=[_vm("a", names=("a",))])
    impact = await _service([a, b], vms=circle).of(a)
    assert impact.lines() == ["virtual machine b (host b)", "  virtual machine a (host a)"]
    # Two hosts fit: it is not known which.
    twins = [a, _host("x1", "192.0.2.3", "web.one.lan"), _host("x2", "192.0.2.4", "web.two.lan")]
    found = await _service(twins, vms=Fake(a=[_vm("web", names=("web",))])).of(a)
    assert found.lines() == ["virtual machine web"]
    # An item whose parent is not there, and one that is its own.
    odd = Fake(a=[_container("lost", parent="gone"), _container("self", parent="self")])
    assert (await _service([a], boxes=odd).of(a)).lines() == ["container lost"]
    broken = _host("broken", "192.0.2.5")
    assert not await _service([broken], boxes=Fake()).of(broken)


async def test_items_are_matched_by_dns_and_addresses(no_real_dns: dict[str, set[str]]) -> None:
    node = _host("node", "192.0.2.1")
    hosts = [
        node,
        _host("shop", "shop.example.lan"),  # by its name in DNS
        _host("files", "192.0.2.12"),
        _host("mail", "192.0.2.13"),
    ]
    no_real_dns |= {"shop.example.lan": {"192.0.2.11"}, "vm-nas": {"192.0.2.12"}}
    service = _service(hosts)

    async def match(*names: str, addresses: tuple[str, ...] = ()) -> str:
        return await service.host_of(_vm("x", names=names, addresses=addresses))

    assert await match("vm-107", addresses=("192.0.2.11",)) == "shop"
    assert await match("vm-nas") == "files"  # no address: what its name has in DNS
    assert await match("mail") == "mail"
    # The same name, but another address: it is not that host.
    assert await match("mail", addresses=("192.0.2.99",)) == ""
    # The address counts more than the name.
    assert await match("mail", addresses=("192.0.2.12",)) == "files"
    # Two hosts with one address: the name decides, or nothing does.
    hosts.append(_host("files-admin", "192.0.2.12"))
    assert await match("files-admin", addresses=("192.0.2.12",)) == "files-admin"
    assert await match("other", addresses=("192.0.2.12",)) == ""
    # A domain that has an address for every name.
    every = {"192.0.2.13"}
    no_real_dns |= {"a.wild.lan": every, "majakka-no-such-name.wild.lan": every}
    assert await match("a.wild.lan") == ""


async def test_dns_is_not_waited_for_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = []

    async def slow(name: str) -> frozenset[str]:
        asked.append(name)
        await asyncio.sleep(0.05)
        return frozenset({"192.0.2.7"})

    monkeypatch.setattr("majakka.core.lookups.resolve", slow)
    lookups = Lookups()
    names = ["web.example.lan", "192.0.2.8", "not a name"]
    nothing: frozenset[str] = frozenset()
    found = await lookups.find(names, 0.001)
    assert found == dict(zip(names, [nothing, {"192.0.2.8"}, nothing], strict=True))
    assert (await lookups.find(names, 5))["web.example.lan"] == {"192.0.2.7"}
    assert (await lookups.find(names, 5))["web.example.lan"] == {"192.0.2.7"}
    assert asked == ["web.example.lan"]


def test_restarts_with_needs_a_switch() -> None:
    switch = InputField(name="reboot", label="Restart", type=FieldType.BOOL)
    about: dict[str, Any] = {"short_name": "a", "name": "A", "inputs": [switch]}
    spec = ActionSpec(**about, uses_hosts=True, restarts_with="reboot")
    assert spec.may_restart({"reboot": True}) and not spec.may_restart({})
    with pytest.raises(ValueError, match="restarts_with"):
        ActionSpec(**about, uses_hosts=True, restarts_with="other")
    with pytest.raises(ValueError, match="restarts_with"):
        ActionSpec(**about, restarts_with="reboot")


# ------------------------------------------------------------------ with the real plugins
def _box(name: str, project: str = "", state: str = "running") -> Container:
    return Container(
        id=f"id-{name}", name=name, image="nginx", state=state, status="Up", project=project
    )


@pytest.fixture
def docker(client: TestClient) -> None:
    """Docker on t1, with a project of two containers, one outside, and a stopped project."""
    rt = _runtime(client)
    client.portal.call(rt.host_use.save_tag, "docker", "apt")  # type: ignore[union-attr]
    plugin: Any = rt.plugins.get("docker")
    plugin._states["t1"] = HostState(
        address="192.0.2.1",
        read_at=datetime.now(UTC),
        containers=[
            _box("web-app", "web"),
            _box("web-db", "web"),
            _box("watcher"),
            _box("old-app", "old", "exited"),
        ],
        projects=[
            Project(path="/opt/web/compose.yaml", docker_name="web", name="Shop"),
            Project(path="/opt/new/compose.yaml", name="never ran"),
        ],
    )


STOPPED = [
    "Docker project Shop",
    "  Docker container web-app",
    "  Docker container web-db",
    "Docker container watcher",
]


def test_a_job_says_what_the_restart_stopped(
    client: TestClient, docker: None, needs_reboot: FakeHost
) -> None:
    result = _action(client, "apply", allow_reboot=True)
    assert "Restarting." in result["message"] and result["stopped"] == STOPPED
    job = client.get("/api/jobs").json()[0]["id"]
    page = client.get(f"/jobs/{job}").text
    assert "The restart also stopped 4 items" in page and "Docker project Shop" in page
    outcome = _run_all(client, allow_reboot=True)
    assert outcome["result"]["rebooted"] and outcome["stopped"] == STOPPED
    # Without a restart there is nothing to say.
    assert "stopped" not in _action(client, "apply")
    assert "stopped" not in _run_all(client)
    # The page of the plugin says it before: a restart is needed.
    panel = client.get("/dashboard/panels/apt/pending").text
    assert "It also stops 1 Docker project, 3 Docker containers" in panel


def _run_all(client: TestClient, **params: Any) -> dict[str, Any]:
    return _run(client, JobKind.PATCH_APPLY, **params)


def test_a_workflow_asks_with_what_it_may_stop(client: TestClient, docker: None) -> None:
    rt = _runtime(client)

    def add(name: str, **inputs: Any) -> None:
        step = StepSpec(plugin="apt", action="apply", hosts=["t1"], inputs=inputs)
        spec = WorkflowSpec(name=name, steps=[step])
        client.portal.call(rt.workflows.create, spec)  # type: ignore[union-attr]

    add("Careful")
    add("Simulated", allow_reboot=True, dry_run=True)
    add("Monthly", allow_reboot=True)
    page = html.unescape(client.get("/workflows").text)
    assert 'data-confirm="Run Careful now?"' in page
    assert 'data-confirm="Run Simulated now?"' in page
    question = "Run Monthly now?\n\nIt may restart t1.example.lan, which also stops:\n"
    assert question + "\n".join(STOPPED) + '"' in page


def test_a_run_with_variables_asks_what_it_may_stop(client: TestClient, docker: None) -> None:
    body: dict[str, Any] = {
        "name": "Monthly",
        "variables": [
            {"name": "restart", "type": "bool", "ask": True},
            {"name": "servers", "type": "hosts", "ask": True},
        ],
        "steps": [
            {
                "plugin": "apt",
                "action": "apply",
                "hosts": ["{{servers}}"],
                "inputs": {"allow_reboot": "{{restart}}", "dry_run": False},
            }
        ],
    }
    r = client.post("/api/workflows", json=body)
    assert r.status_code == 201, r.text
    path = f"/workflows/{r.json()['id']}/run"
    form = {"csrf": csrf_from(client, "/workflows"), "v.servers": "t1"}

    def send(**more: str) -> Any:
        return client.post(path, data=form | more, headers=IN_DRAWER)

    asked = send(**{"v.restart": "on"})
    assert asked.status_code == 400
    assert "It may restart t1.example.lan, which also stops:" in asked.text
    assert STOPPED[0] in asked.text and client.get("/api/jobs").json() == []
    confirmed = re.search(r'name="confirmed" value="(\w+)"', asked.text)
    assert confirmed
    assert send(**{"v.restart": "on", "confirmed": "x"}).status_code == 400
    assert send(**{"v.restart": "on", "confirmed": confirmed[1]}).json() == {"done": True}
    assert send().json() == {"done": True}  # without a restart there is nothing to ask


def test_plugins_suggest_what_they_know(client: TestClient, docker: None) -> None:
    rt = _runtime(client)

    def ask(action: str, field: str) -> list[str]:
        found = client.portal.call(  # type: ignore[union-attr]
            rt.workflows.suggestions, "docker", action, field, ["t1"]
        )
        return [s.value for s in found]

    assert ask("restart", "project") == ["/opt/web/compose.yaml", "/opt/new/compose.yaml"]
    assert ask("stop", "containers") == ["old-app", "watcher", "web-app", "web-db"]


def test_guests_of_proxmox_are_hosts_too(client: TestClient, docker: None) -> None:
    rt = _runtime(client)
    settings = {"username": "root", "auth": "password", "password": "a-long-password"}
    body = {"name": "pve1", "address": "192.0.2.50", "os_type": "proxmox", "ping": False}
    r = client.post("/api/hosts", json={**body, "settings": settings})
    assert r.status_code == 201, r.text
    plugin: Any = rt.plugins.get("proxmox")
    plugin._states["pve1"] = NodeState(
        address="192.0.2.50",
        read_at=datetime.now(UTC),
        node="pve1",
        guests=[
            Guest(vmid=101, kind="qemu", name="apps", status="running"),
            Guest(vmid=102, kind="lxc", name="dns", status="running"),
            Guest(vmid=103, kind="qemu", name="spare", status="stopped"),
            Guest(vmid=900, kind="qemu", name="debian", template=True),
        ],
        setups={101: Setup(addresses=["192.0.2.1"])},
    )
    found = client.get("/api/hosts/pve1/impact").json()["items"]
    assert [(i["depth"], i["kind"], i["name"], i["host"]) for i in found] == [
        (0, "virtual machine", "apps", "t1"),
        (1, "Docker project", "Shop", ""),
        (2, "Docker container", "web-app", ""),
        (2, "Docker container", "web-db", ""),
        (1, "Docker container", "watcher", ""),
        (0, "LXC container", "dns", ""),
    ]
    assert client.get("/api/hosts/nope/impact").status_code == 404
    page = drawer_get(client, "/hosts/pve1/edit").text
    linked = page[page.index('id="linked">') :]
    assert "spare" in linked and "debian" not in linked
    assert 'href="/hosts/t1/edit">t1.example.lan' in linked
    details = drawer_get(client, "/hosts/pve1/details").text
    tree = details[details.index("<summary>Contains</summary>") :]
    names = ("apps", "Shop", "web-app", "web-db", "watcher", "dns", "spare")
    at = [tree.index(f"{name}<") for name in names]
    assert at == sorted(at) and "debian" not in tree
    # Projects are folded at first, but not a virtual machine that is a host. What has no project
    # is beside them.
    for page in (details, drawer_get(client, "/hosts/pve1/reboot").text):
        rows = re.findall(r'<tr data-depth="(\d)"( hidden)?>(.*?)</td>', page, re.DOTALL)
        shown = {
            re.sub("<[^>]*>", "", r).strip(): (d, bool(h), "data-fold" in r) for d, h, r in rows
        }
        assert shown["apps"] == ("0", False, False)
        assert shown["Shop"] == ("1", False, True)
        assert shown["web-app"] == shown["web-db"] == ("2", True, False)
        assert shown["watcher"] == ("1", False, False)
        assert shown["dns"] == ("0", False, False)


# ------------------------------------------------------------------ what says only its address
class Server(Fake):
    """Uses no hosts, and knows only where Majakka reaches what it looks after."""

    def __init__(self, place: Place) -> None:
        super().__init__()
        self.place = place

    async def other_items(self) -> list[LinkedItem]:
        return [
            LinkedItem(id="ui", kind="server", name="UI", at=self.place),
            LinkedItem(id="s", kind="site", name="shop", parent="ui"),
            LinkedItem(id="else", kind="switch", name="no place"),
        ]


def _with_server(hosts: list[Host], place: Place, **boxes: list[LinkedItem]) -> ImpactService:
    plugins = {"boxes": Fake(**boxes), "server": Server(place)}
    return ImpactService(
        lambda _: ["boxes"],
        lambda i: cast(Plugin, plugins[i]) if i in plugins else None,
        lambda: hosts,
        lambda: ["server"],
    )


def _in(name: str, port: int = 0, **more: Any) -> LinkedItem:
    return _container(name, ports=(port,) if port else (), aliases=(name,), **more)


async def test_finds_the_container_of_a_server(no_real_dns: dict[str, set[str]]) -> None:
    a, b = _host("a", "192.0.2.1"), _host("b", "box.example.lan")
    no_real_dns |= {"ui.example.lan": {"192.0.2.2"}, "box.example.lan": {"192.0.2.2"}}
    project = LinkedItem(id="p", kind="project", name="ui")  # no container, but the same name
    there = [project, _in("ui", 8443, parent="p"), _in("db", 5432)]

    async def lines(place: Place, **boxes: list[LinkedItem]) -> tuple[list[str], list[str]]:
        service = _with_server([a, b], place, **boxes)
        return (await service.of(a)).lines(), (await service.of(b)).lines()

    inside = ["project ui", "  container ui", "    server UI", "      site shop", "container db"]
    place = Place(address="ui.example.lan", port=8443)
    # The same port on another host says nothing.
    assert await lines(place, a=[_in("other", 8443)], b=there) == (["container other"], inside)
    # Nothing has the port, or it is not known which one: on the host.
    on_host = ["container x", "container y", "server UI", "  site shop"]
    assert (await lines(place, b=[_in("x"), _in("y")]))[1] == on_host
    assert (await lines(place, b=[_in("x", 8443), _in("y", 8443)]))[1] == on_host
    # A name in a network of containers, on any host, but not on two.
    alias = Place(address="ui", port=9000)
    assert (await lines(alias, a=[_in("ui")]))[0] == [
        "container ui",
        "  server UI",
        "    site shop",
    ]
    assert await lines(alias, a=[_in("ui")], b=[_in("ui")]) == (["container ui"], ["container ui"])
    # What the user chose counts, and the port of another proxy does not.
    proxy = [_in("proxy", 443), _in("ui")]
    chosen = Place(address="ui.example.lan", port=443, host="b", item="ui")
    assert (await lines(chosen, b=proxy))[1] == [
        "container proxy",
        "container ui",
        "  server UI",
        "    site shop",
    ]
    elsewhere = Place(address="ui.example.lan", port=443, host="a")
    assert (await lines(elsewhere, a=[_in("proxy", 443)]))[0][1] == "server UI"
    # Nobody has the address.
    assert await lines(Place(address="gone.example.lan", port=443), b=there) == (
        [],
        ["project ui", "  container ui", "container db"],
    )


async def test_what_is_in_a_stopped_container_stopped_too() -> None:
    a = _host("a", "192.0.2.1")
    place = Place(address="192.0.2.1", port=443, host="a", item="ui")
    service = _with_server([a], place, a=[_in("ui", running=False)])
    assert [(k.item.id, k.depth, k.item.running) for k in await service.items(a)] == [
        ("ui", 0, False),
        ("ui", 1, False),
        ("s", 2, False),
    ]
    found = await service.place_of(place)
    assert found and found.host.name == "a" and found.item and found.item.name == "ui"
    assert await service.residents({"a"}) == {"server"} and not await service.residents({"b"})
    # Who cannot see the containers sees it on the host.
    seen = await service.tree(a, lambda p: p == "server")
    assert [(k.item.name, k.depth) for k in seen] == [("UI", 0), ("shop", 1)]
    drawn = await topology(service, [a], lambda _: True)
    parents = {n.id: n.parent for n in drawn.nodes}
    assert parents["item:a/server/ui"] == "item:a/boxes/ui"
    assert parents["item:a/server/s"] == "item:a/server/ui"
    with pytest.raises(ValueError, match="'at'"):
        _vm("x", names=("x",), at=place)
