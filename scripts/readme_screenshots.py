"""The screenshots in the README, from a made-up lab: hosts in example.lan and 192.0.2.0/24 that
answer as the fakes of the tests do, and a Proxmox VE of the tests on this machine. Nothing goes to
the network, and nothing of a real Majakka is used. Microsoft Edge takes the pictures.

    pip install -e ".[dev,screenshots]"
    pytest scripts/readme_screenshots.py

They go to docs/screenshots, or to the folder in SHOTS.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))  # its fixtures and fakes

import pytest  # noqa: E402
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from conftest import (  # noqa: E402, F401 - fixtures
    ADMIN_PASSWORD,
    csrf_from,
    fresh_client,
    login,
    scan_only_this_machine,
    setup_client,
)
from majakka.config import PluginSettings, Settings  # noqa: E402
from majakka.core.host_keys import HostKey  # noqa: E402
from majakka.core.transport.base import CommandResult  # noqa: E402
from majakka.plugins.apt import cves  # noqa: E402
from test_apt import LOOKED, FakeApi  # noqa: E402
from test_proxmox import GB, KEY, Pve, _add, _rt, pve  # noqa: E402, F401 - pve is a fixture

SHOTS = Path(os.environ.get("SHOTS", ROOT / "docs" / "screenshots"))
PAGES = {
    "dashboard": "/",
    "hosts": "/hosts",
    "plugins": "/plugins",
    "apt": "/plugins/apt",
    "proxmox": "/plugins/proxmox",
}
DAY = 86400

# address -> name, tags, OS (NAME, VERSION_ID, codename), uptime in days, updates
HOSTS: dict[str, tuple[str, list[str], tuple[str, str, str], float, list[str]]] = {
    "192.0.2.11": (
        "web01.example.lan",
        ["apt", "web"],
        ("Ubuntu", "24.04", "noble"),
        41.2,
        ["openssl", "libssl3", "curl", "nginx", "tzdata", "vim"],
    ),
    "192.0.2.12": (
        "web02.example.lan",
        ["apt", "web"],
        ("Ubuntu", "24.04", "noble"),
        12.5,
        ["openssl", "libssl3", "nginx"],
    ),
    "192.0.2.21": (
        "db01.example.lan",
        ["apt", "db"],
        ("Debian GNU/Linux", "13", "trixie"),
        88.0,
        ["postgresql-16", "openssl", "libssl3", "systemd", "tzdata"],
    ),
    "192.0.2.22": (
        "db02.example.lan",
        ["apt", "db"],
        ("Debian GNU/Linux", "13", "trixie"),
        88.1,
        [],
    ),
    "192.0.2.31": (
        "ci01.example.lan",
        ["apt", "ci"],
        ("Ubuntu", "22.04", "jammy"),
        3.4,
        ["git", "python3.12", "curl", "vim", "bash", "systemd", "tzdata"],
    ),
    "192.0.2.41": (
        "monitor01.example.lan",
        ["apt"],
        ("Ubuntu", "24.04", "noble"),
        160.7,
        ["curl", "tzdata"],
    ),
}
SECURITY = {"openssl", "libssl3", "curl", "nginx", "postgresql-16"}
PACKAGES = [  # name, version, size in KiB, description, installed as a dependency
    ("bash", "5.2.21-2", 1800, "GNU Bourne Again SHell", False),
    ("curl", "8.5.0-2", 500, "command line tool for transferring data with URL syntax", False),
    ("git", "2.43.0-1", 38000, "fast, scalable, distributed revision control system", False),
    ("libssl3", "3.0.13-0.4", 6000, "Secure Sockets Layer toolkit - shared libraries", True),
    ("nginx", "1.24.0-2", 1400, "small, powerful, scalable web/proxy server", False),
    ("openssl", "3.0.13-0.4", 2100, "Secure Sockets Layer toolkit - cryptographic utility", False),
    ("postgresql-16", "16.4-0.2", 52000, "The World's Most Advanced Open Source Database", False),
    ("python3.12", "3.12.3-1.1", 600, "Interactive high-level object-oriented language", True),
    ("systemd", "255.4-1.4", 25000, "system and service manager", True),
    ("tzdata", "2024a-3", 3100, "time zone and daylight-saving time data", True),
    ("vim", "2:9.1.0016-1.3", 4000, "Vi IMproved - enhanced vi editor", False),
    ("libfuse2", "2.9.9-8", 300, "Filesystem in Userspace (library)", True),
]


def _newer(version: str) -> str:
    head, _, last = version.rpartition(".")
    return f"{head}.{int(last) + 1}" if last.isdigit() else version + ".1"


def _state(address: str) -> str:
    _, _, (_, _, code), _, updates = HOSTS[address]
    lines = ["@@arch", "amd64", "@@packages"]
    lines += [f"{n}\tamd64\t{v}\tinstalled\t{s}\t{d}" for n, v, s, d, _ in PACKAGES]
    lines += ["@@auto", *(n for n, *_, auto in PACKAGES if auto), "@@updates", "Listing..."]
    versions = {n: v for n, v, *_ in PACKAGES}
    for name in updates:
        origin = f"{code}-updates,{code}-security" if name in SECURITY else f"{code}-updates"
        old = versions[name]
        lines.append(f"{name}/{origin} {_newer(old)} amd64 [upgradable from: {old}]")
    lines += ["@@unneeded"]
    if address in ("192.0.2.31", "192.0.2.21"):
        lines.append("Remv libfuse2 [2.9.9-8]")
    lines += ["@@reboot", *(["/var/run/reboot-required"] if address == "192.0.2.21" else [])]
    return "\n".join([*lines, "@@end", ""])


class DemoHost:
    """Answers as a Debian or Ubuntu host does, for the commands Majakka sends."""

    def __init__(self, address: str) -> None:
        self.address = address

    async def __aenter__(self) -> DemoHost:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def close(self) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        _, _, (os_name, version, code), days, _ = HOSTS[self.address]
        if "/proc/uptime" in command:
            release = (
                f'{days * DAY:.2f} 0.00\nNAME="{os_name}"\nVERSION_ID="{version}"\n'
                f'PRETTY_NAME="{os_name} {version}"\nVERSION_CODENAME={code}\n'
            )
            return CommandResult(0, release, "")
        if "@@packages" in command:
            return CommandResult(0, _state(self.address), "")
        if "apt-get changelog" in command:
            return CommandResult(0, LOOKED, "")
        if command.strip() == "id -u" and sudo:
            return CommandResult(0, "0\n", "")
        if "pkgnames" in command:
            return CommandResult(0, "curl\nhtop\n", "")
        return CommandResult(0, "", "")


INVENTORY = "hosts: []\n"
LOGIN = {"username": "majakka", "auth": "password", "password": "demo"}
GUESTS: dict[int, dict[str, Any]] = {
    101: {
        "kind": "qemu",
        "name": "web01",
        "status": "running",
        "cpus": 4,
        "maxmem": 8 * GB,
        "uptime": 41 * DAY,
    },
    102: {
        "kind": "qemu",
        "name": "web02",
        "status": "running",
        "cpus": 4,
        "maxmem": 8 * GB,
        "uptime": 12 * DAY,
    },
    103: {
        "kind": "qemu",
        "name": "db01",
        "status": "running",
        "cpus": 8,
        "maxmem": 32 * GB,
        "uptime": 88 * DAY,
    },
    104: {
        "kind": "qemu",
        "name": "ci01",
        "status": "running",
        "cpus": 12,
        "maxmem": 16 * GB,
        "uptime": 3 * DAY,
    },
    105: {
        "kind": "lxc",
        "vmid": "105",
        "name": "monitor01",
        "status": "running",
        "cpus": "2",
        "maxmem": str(2 * GB),
        "uptime": 160 * DAY,
    },
    106: {
        "kind": "lxc",
        "vmid": "106",
        "name": "dns",
        "status": "running",
        "cpus": "1",
        "maxmem": str(GB),
        "uptime": 160 * DAY,
    },
    107: {"kind": "qemu", "name": "win11-test", "status": "stopped", "cpus": 4, "maxmem": 8 * GB},
    900: {"kind": "qemu", "name": "debian-13-template", "status": "stopped", "template": 1},
}
NETS = {
    101: {
        "net0": "virtio=02:00:00:00:01:01,bridge=vmbr0,tag=10",
        "agent": "enabled=1",
        "ide2": "none,media=cdrom",
        "scsi0": "local-lvm:vm-101-disk-0,size=32G",
    },
    102: {
        "net0": "virtio=02:00:00:00:01:02,bridge=vmbr0,tag=10",
        "agent": "enabled=1",
        "ide2": "none,media=cdrom",
    },
    103: {
        "net0": "virtio=02:00:00:00:01:03,bridge=vmbr0,tag=20",
        "agent": "enabled=1",
        "ide2": "none,media=cdrom",
    },
    104: {
        "net0": "virtio=02:00:00:00:01:04,bridge=vmbr0,tag=30",
        "agent": "enabled=1",
        "ide2": "local:iso/debian-13.iso,media=cdrom,size=700M",
    },
    105: {"net0": "name=eth0,bridge=vmbr0,hwaddr=02:00:00:00:01:05,ip=dhcp,type=veth"},
    106: {"net0": "name=eth0,bridge=vmbr0,hwaddr=02:00:00:00:01:06,ip=dhcp,type=veth"},
    107: {"net0": "virtio=02:00:00:00:01:07,bridge=vmbr0", "ide2": "none,media=cdrom"},
}


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("MAJAKKA_CONFIG_FILE", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("MAJAKKA_SECRET_KEY", "demo-master-key-" + "x" * 32)
    monkeypatch.setenv("MAJAKKA_SETUP_TOKEN", "demo-setup-token")
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text(INVENTORY, encoding="utf-8")
    return Settings(
        env="development",
        data_dir=tmp_path,
        secrets_dir=tmp_path / "secrets",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'demo.db'}",
        ssh_known_hosts=tmp_path / "known_hosts",
        plugins=PluginSettings(
            directory=None, config={"static_inventory": {"path": str(inventory)}}
        ),
    )


@pytest.fixture(autouse=True)
def no_real_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    async def ping(address: str) -> tuple[float | None, str]:
        return (0.4 + int(address.rsplit(".", 1)[-1]) % 7 / 10, "")

    monkeypatch.setattr("majakka.core.ping.ping", ping)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_readme_screenshots(
    setup_client: TestClient,  # noqa: F811 - the fixtures imported above
    pve: Pve,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = setup_client
    rt = _rt(c)
    with_pve = rt.transports.open  # the fake Proxmox VE, patched by the fixture
    real_api = rt.transports.open_api

    async def open_(host: Any) -> Any:
        address = host.connection.address
        rt.transports.observe(host)(None)  # as the real one does: the login works
        if address not in HOSTS:
            return await with_pve(host)
        return DemoHost(address)

    def open_api(host: Any, **kw: Any) -> Any:
        if host.connection.address == "127.0.0.1":
            return real_api(host, **kw)
        return FakeApi(host, **kw)  # cve.org and the NVD, made up

    monkeypatch.setattr(rt.transports, "open", open_)
    monkeypatch.setattr(rt.transports, "open_api", open_api)
    monkeypatch.setattr(cves, "NVD_PAUSE", 0)

    login(c, "admin", ADMIN_PASSWORD)
    pve.guests, pve.nets = GUESTS, NETS
    _add(c, pve, name="pve01", ping=True)
    for address, (name, tags, *_) in HOSTS.items():
        body = {
            "name": name,
            "address": address,
            "os_type": "linux",
            "tags": tags,
            "ping": True,
            "settings": LOGIN,
        }
        r = c.post("/api/hosts", json=body)
        assert r.status_code == 201, r.text

    async def settle() -> None:
        for task in list(rt.jobs._tasks):
            await task

    async def facts() -> None:
        for address in [*HOSTS, "127.0.0.1"]:
            key = HostKey("ssh-ed25519", "SHA256:demo-" + address, KEY)
            await rt.host_keys.trust(address, 22, [key])
        await rt.inventory.refresh()
        await rt.pings.check_all()
        await rt.access.test_all()

    c.portal.call(facts)  # type: ignore[union-attr]
    token = csrf_from(c, "/hosts")
    for host in rt.inventory.all():
        if host.connection.address in HOSTS:
            data = {"csrf": token, "params": json.dumps({"host": host.id})}
            r = c.post("/dashboard/panels/apt/pending/actions/check", data=data)
            assert r.status_code == 200 and r.json()["ok"], r.text
            c.portal.call(settle)  # type: ignore[union-attr]
    proxmox = rt.plugins.get("proxmox")
    node = next(h for h in rt.inventory.all() if h.connection.address == "127.0.0.1")
    result = c.portal.call(proxmox.run_action, "list", node, {})  # type: ignore[union-attr]
    assert result.ok, result.message
    c.portal.call(facts)  # type: ignore[union-attr]

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(c.app, host="127.0.0.1", port=port, lifespan="off", log_level="warning")
    )
    c.portal.start_task_soon(server.serve)  # type: ignore[union-attr]
    while not server.started:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    SHOTS.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge")
            # In UTC, and not in the time zone of whoever runs it.
            size = {"width": 1600, "height": 1000}
            page = browser.new_page(viewport=size, timezone_id="UTC", locale="en-US")
            page.route("**/live", lambda route: route.abort())  # the network would never be idle
            page.goto(f"{base}/login")
            page.fill("input[name=username]", "admin")
            page.fill("input[name=password]", ADMIN_PASSWORD)
            page.click("button[type=submit]")
            page.wait_for_url(f"{base}/")
            for name, path in PAGES.items():
                page.goto(base + path)
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(1000)
                page.reload()  # panels that fit their content measure it with the data there
                page.wait_for_load_state("networkidle")
                # Not "set up LDAP or SAML": not what the pictures are about.
                page.add_style_tag(content=".banner.warn { display: none !important; }")
                page.wait_for_timeout(1500)  # panels load, rings draw
                page.screenshot(path=str(SHOTS / f"{name}.png"))
            browser.close()
    finally:
        server.should_exit = True
        time.sleep(0.5)
