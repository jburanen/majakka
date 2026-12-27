"""What else stops when a host restarts: items of plugins, and the hosts among them."""

from __future__ import annotations

import asyncio
import html
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from majakka.core.impact import ImpactService
from majakka.core.jobs import JobKind
from majakka.core.lookups import Lookups
from majakka.core.models import Connection, Host
from majakka.core.plugins import ActionSpec, FieldType, InputField, LinkedItem, Plugin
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
    page = client.get("/hosts/pve1/edit").text
    linked = page[page.index('<section id="linked">') :]
    assert "spare" in linked and "debian" not in linked
    assert 'href="/hosts/t1/edit#linked">t1.example.lan' in linked


async def test_what_is_only_looked_after_does_not_run_there() -> None:
    server, switch = _host("server", "192.0.2.1"), _host("sw1", "192.0.2.2")
    node = LinkedItem(
        id="sw1", kind="node", name="sw1", addresses=("192.0.2.2",), backups=1, runs_here=False
    )
    service = _service([server, switch], configs=Fake(server=[node]))
    assert not await service.of(server)
    assert await service.places_of(switch) == []
    assert [b.count for b in await service.backups()] == [1]
    assert [k.host and k.host.id for k in await service.items(server)] == ["sw1"]
