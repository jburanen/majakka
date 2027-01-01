"""The Proxmox plugin, with a host that answers over SSH as pveum does, and a real HTTPS server
that answers as the API of Proxmox VE does. The shapes of the answers are from its source code."""

from __future__ import annotations

import asyncio
import html
import json
import re
import ssl
import urllib.parse
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from httpx import Response

from conftest import csrf_from, drawer_get, drawer_post
from majakka.config import Settings
from majakka.core.access import READ_FACTS
from majakka.core.plugins import (
    LINUX,
    ActionResult,
    Button,
    Buttons,
    CertificateError,
    OSTypeSpec,
    PanelContent,
    reboot_href,
)
from majakka.core.runtime import Runtime
from majakka.core.transport import CommandResult
from majakka.core.transport.https import HttpsApi
from majakka.core.workflows import StepSpec, WorkflowSpec
from majakka.plugins import proxmox
from majakka.plugins.proxmox import ProxmoxPlugin, api, guest_ids

SECRET = "11111111-2222-3333-4444-555555555555"
GB = 1024**3


def _certificate(directory: Path, name: str) -> tuple[str, Path]:
    """Signed by an authority that nobody knows, for another name: as on a new Proxmox VE."""
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)

    def named(text: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, text)])

    cert = (
        x509.CertificateBuilder()
        .subject_name(named(name))
        .issuer_name(named("Proxmox Virtual Environment"))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    path = directory / f"{name}.pem"
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    path.write_text(private + pem, encoding="ascii")
    return pem, path


class Pve:
    """A Proxmox VE host: its API over HTTPS, and pveum and openssl over SSH."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.port = 0
        self.pem = ""
        self.token = ""  # what the API accepts
        self.scripts: list[str] = []  # ran as root over SSH
        self.commands: list[str] = []
        self.requests: list[str] = []
        self.sudo_error = ""
        self.os = CommandResult(0, 'NAME="Proxmox VE"\nVERSION_ID="9.1.2"\n', "")
        self.task_result = "OK"
        self.privileges = {"Sys.Audit", "SDN.Audit", "VM.Config.CDROM", "VM.GuestAgent.Audit"}
        self.snapshots: dict[int, list[str]] = {101: ["mine", "majakka-manual-20200101-000000"]}
        self.no_snapshots: set[int] = set()
        self.jobs: list[dict[str, Any]] | None = None  # backup jobs, each with its "guests"
        self.realms = {"pam": "pam", "pve": "pve"}  # name -> type
        self.form: dict[str, str] = {}  # what the last request sent
        self.images = [
            {"volid": "local:iso/debian-13.iso", "size": 700 * 1024**2, "format": "iso"},
            {"volid": "local:iso/alpine.iso", "size": 60 * 1024**2, "format": "iso"},
        ]
        self.nets: dict[int, dict[str, str]] = {
            101: {
                "net0": "virtio=02:00:00:00:00:01,bridge=vmbr0,firewall=1,tag=10",
                "net1": "virtio=02:00:00:00:00:02,bridge=vmbr0,tag=20",
                "ide2": "local:iso/debian-13.iso,media=cdrom,size=700M",
                "scsi0": "local-lvm:vm-101-disk-0,size=32G",
                "agent": "enabled=1,fstrim_cloned_disks=1",
                "sockets": "2",
                "cores": "6",
            },
            103: {"net0": "name=eth0,bridge=vmbr0,hwaddr=02:00:00:00:00:03,ip=dhcp,type=veth"},
            900: {
                "net0": "virtio=02:00:00:00:00:04,bridge=vmbr0",
                "ide2": "none,media=cdrom",
            },  # 102 cannot be read
        }
        self.guests: dict[int, dict[str, Any]] = {
            101: {
                "kind": "qemu",
                "name": "web<b>",
                "status": "running",
                "cpu": 0.25,
                "cpus": 12,
                "maxmem": 8 * GB,
            },
            102: {"kind": "qemu", "name": "db", "status": "stopped", "tags": "prod;sql"},
            900: {"kind": "qemu", "name": "golden", "status": "stopped", "template": 1},
            # Containers have some numbers as text.
            103: {
                "kind": "lxc",
                "vmid": "103",
                "name": "dns",
                "status": "running",
                "cpus": "2",
                "maxmem": str(GB * 3 // 2),
            },
        }

    # -------------------------------------------------------------- SSH
    async def __aenter__(self) -> Pve:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        self.commands.append(command)
        if command == READ_FACTS["ssh"]:
            return CommandResult(0, '900.1 1.0\nNAME="Debian GNU/Linux"\nVERSION_ID="13"\n', "")
        if command == proxmox.READ_OS:
            return self.os
        if "openssl s_client" in command:
            return CommandResult(0, self.pem, "")
        assert sudo and "pveum user token add" in command
        if self.sudo_error:
            return CommandResult(1, "", self.sudo_error)
        self.scripts.append(command)
        role = re.search(r"^privileges='(.+)'$", command, re.MULTILINE)
        assert role
        agent = re.search(r"^agent='?([\w.]+)'?$", command, re.MULTILINE)
        assert agent
        self.privileges = set(role[1].split()) | {agent[1]}
        name = re.search(r"^token=(\S+)$", command, re.MULTILINE)
        assert name
        full = f"majakka@pve!{name[1]}"
        self.token = f"{full}={SECRET[:-2]}{len(self.scripts):02}"
        made = {"full-tokenid": full, "info": {"privsep": "1"}, "value": self.token.split("=")[1]}
        return CommandResult(0, json.dumps(made) + "\n", "")

    # -------------------------------------------------------------- HTTPS
    def answer(self, method: str, path: str) -> tuple[int, str, Any]:
        node = "/api2/json/nodes/pve-a"
        fixed: dict[str, Any] = {
            "/api2/json/version": {"version": "9.1.2", "release": "9.1"},
            "/api2/json/cluster/status": [
                {"type": "cluster", "name": "lab", "nodes": 2},
                {"type": "node", "name": "pve-b", "local": 0},
                {"type": "node", "name": "pve-a", "local": 1},
            ],
            f"{node}/status": {
                "uptime": 3 * 86400 + 7200,
                "cpu": 0.0712,
                "memory": {"used": 8 * GB, "total": 32 * GB},
                "cpuinfo": {"cpus": 8, "cores": 4, "sockets": 1},
            },
            f"{node}/storage": [
                {
                    "storage": "local",
                    "type": "dir",
                    "content": "vztmpl,iso",
                    "total": 100 * GB,
                    "used": 95 * GB,
                    "active": 1,
                    "enabled": 1,
                    "shared": 0,
                },
                {"storage": "nas", "type": "nfs", "content": "images", "active": 0, "enabled": 1},
                {"storage": "old", "type": "dir", "active": 0, "enabled": 0},
            ],
            f"{node}/network": [
                {
                    "iface": "vmbr0",
                    "type": "bridge",
                    "active": 1,
                    "autostart": 1,
                    "cidr": "192.0.2.5/24",
                    "gateway": "192.0.2.1",
                    "bridge_ports": "eno1",
                    "comments": None,
                },
                {"iface": "eno2", "type": "eth", "active": None},
                {"iface": "vmbr0.10", "type": "vlan", "active": 1},
                {
                    "iface": "guests",
                    "type": "vlan",
                    "active": 1,
                    "vlan-id": 20,
                    "vlan-raw-device": "vmbr0",
                },
                {"iface": "vmbr0.30", "type": "vlan", "active": 1},
            ],
            "/api2/json/access/permissions": {"/": dict.fromkeys(self.privileges, 1)},
        }
        if "SDN.Audit" not in self.privileges:  # Proxmox VE does not say that it does this
            networks = fixed[f"{node}/network"]
            fixed[f"{node}/network"] = [i for i in networks if i["type"] != "bridge"]
        if method == "GET" and path in fixed:
            return 200, "OK", fixed[path]
        if path == "/api2/json/access/domains":
            return 200, "OK", [{"realm": r, "type": t} for r, t in self.realms.items()]
        if method == "POST" and path == "/api2/json/access/openid/auth-url":
            return 200, "OK", f"https://idp.example.lan/?{urllib.parse.urlencode(self.form)}"
        if path == "/api2/json/cluster/backup" and self.jobs is not None:
            return 200, "OK", [{k: v for k, v in j.items() if k != "guests"} for j in self.jobs]
        if m := re.fullmatch(r"/api2/json/cluster/backup/([^/]+)/included_volumes", path):
            job = next(j for j in self.jobs or [] if j["id"] == urllib.parse.unquote(m[1]))
            guests = [
                {"id": i, "type": "qemu", "children": [{"id": "scsi0", "included": disk}]}
                for i, disk in job["guests"].items()
            ]
            return 200, "OK", {"id": "root", "children": guests}
        for kind in ("qemu", "lxc"):
            if path == f"{node}/{kind}":
                found = [{"vmid": i, **g} for i, g in self.guests.items() if g["kind"] == kind]
                return 200, "OK", found
        if path == f"{node}/storage/local/content?content=iso":
            return 200, "OK", self.images
        if path == f"{node}/qemu/101/agent/network-get-interfaces":
            if "VM.GuestAgent.Audit" not in self.privileges:
                return 403, "Permission check failed", None
            cards = [
                {"name": "lo", "ip-addresses": [{"ip-address": "127.0.0.1"}]},
                {
                    "name": "eth0",
                    "ip-addresses": [{"ip-address": "192.0.2.21"}, {"ip-address": "fe80::1"}],
                },
                {"name": "docker0", "ip-addresses": [{"ip-address": "172.17.0.1"}]},
            ]
            return 200, "OK", {"result": cards}
        if path == f"{node}/lxc/103/interfaces":
            return (
                200,
                "OK",
                [
                    {"name": "lo", "inet": "127.0.0.1/8"},
                    {"name": "eth0", "inet": "192.0.2.23/24", "inet6": "2001:db8::23/64"},
                ],
            )
        if method == "PUT" and (m := re.fullmatch(f"{node}/(qemu|lxc)/(\\d+)/config", path)):
            for key in (*self.form, self.form.get("delete", "")):
                need = {"onboot": "VM.Config.Options", "startup": "VM.Config.Options"}
                need |= {"vga": "VM.Config.HWType", "digest": ""}
                if (
                    key not in ("delete", "digest")
                    and key
                    and need.get(key, "VM.Config.CDROM") not in (self.privileges)
                ):
                    return 403, "Permission check failed", None
                if key == "startup" and m[1] == "qemu" and "Sys.Modify" not in self.privileges:
                    return 403, "Permission check failed", None
            config = self.nets[int(m[2])]
            config.update({k: v for k, v in self.form.items() if k not in ("delete", "digest")})
            config.pop(self.form.get("delete", ""), None)
            return 200, "OK", None
        if m := re.fullmatch(f"{node}/(qemu|lxc)/(\\d+)/config", path):
            if int(m[2]) not in self.nets:
                return 500, "Configuration file does not exist", None
            return 200, "OK", {"description": "private", **self.nets[int(m[2])]}
        if method == "POST" and (
            m := re.fullmatch(f"{node}/(qemu|lxc)/(\\d+)/status/(\\w+)", path)
        ):
            guest = self.guests[int(m[2])]
            assert guest["kind"] == m[1]
            if self.task_result == "OK":
                guest["status"] = "running" if m[3] in ("start", "reboot") else "stopped"
            return 200, "OK", f"UPID:pve-a:0001:0002:0003:{m[3]}:{m[2]}:majakka@pve!majakka-pve1:"
        if m := re.fullmatch(f"{node}/(?:qemu|lxc)/(\\d+)/(feature|snapshot)(.*)", path):
            vmid = int(m[1])
            if m[2] == "feature":
                return 200, "OK", {"hasFeature": 0 if vmid in self.no_snapshots else 1}
            if "VM.Snapshot" not in self.privileges:
                return 403, "Permission check failed", None
            names = self.snapshots.setdefault(vmid, [])
            if method == "GET":
                return 200, "OK", [{"name": n} for n in [*names, "current"]]
            if self.task_result == "OK" and method == "POST":
                names.append(self.form["snapname"])
            elif self.task_result == "OK":
                names.remove(m[3].removeprefix("/"))
            return 200, "OK", f"UPID:pve-a:0001:0002:0003:qmsnapshot:{vmid}:majakka@pve!m:"
        if m := re.fullmatch(f"{node}/tasks/UPID:.+/status", path):
            return 200, "OK", {"status": "stopped", "exitstatus": self.task_result}
        return 501, "Method not implemented", None

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while head := (await reader.readuntil(b"\r\n\r\n")).decode():
                line, *rest = head.split("\r\n")
                headers = {k.lower(): v for k, _, v in (h.partition(": ") for h in rest)}
                sent = await reader.readexactly(int(headers.get("content-length", 0)))
                self.form = dict(urllib.parse.parse_qsl(sent.decode()))
                method, path, _ = line.split(" ")
                if headers.get("authorization") == f"PVEAPIToken={self.token}":
                    self.requests.append(f"{method} {path}")
                    status, reason, data = self.answer(method, path)
                else:
                    status, reason, data = 401, "invalid token value!", None
                body = json.dumps({"data": data})
                head = f"HTTP/1.1 {status} {reason}\r\nContent-Length: {len(body)}"
                writer.write(f"{head}\r\n\r\n{body}".encode())
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def start(self, name: str) -> asyncio.Server:
        self.pem, path = _certificate(self.directory, name)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(path)
        server = await asyncio.start_server(self.serve, "127.0.0.1", self.port, ssl=tls)
        self.port = server.sockets[0].getsockname()[1]
        return server


KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGkYqUeZSDAvTotbm9JsATaoRfrEQLHo8aMbg4VmBMfj"  # nobody's
HOST = {
    "name": "pve1",
    "address": "127.0.0.1",
    "os_type": "proxmox",
    "ping": False,
    "tags": [],
    "settings": {"username": "majakka", "auth": "password", "password": "pw"},
}


def _rt(client: TestClient) -> Runtime:
    return client.app.state.runtime  # type: ignore[attr-defined, no-any-return]


def _plugin(client: TestClient) -> ProxmoxPlugin:
    plugin = _rt(client).plugins.get("proxmox")
    assert isinstance(plugin, ProxmoxPlugin)
    return plugin


def _call(client: TestClient, function: Any, *args: Any) -> Any:
    return client.portal.call(function, *args)  # type: ignore[union-attr]


@pytest.fixture
def pve(setup_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Pve]:
    """A saved host "pve1" with the plugin's OS type. Its API is only set up later."""
    found = Pve(tmp_path)
    server = _call(setup_client, found.start, "first")

    async def open_(_: Any) -> Pve:
        return found

    monkeypatch.setattr(_rt(setup_client).transports, "open", open_)
    monkeypatch.setattr(api, "POLL", 0.01)
    found.server = server  # type: ignore[attr-defined]
    yield found
    _call(setup_client, _close, found)


async def _close(pve: Pve) -> None:
    pve.server.close()  # type: ignore[attr-defined]


def _add(client: TestClient, pve: Pve, **change: Any) -> dict[str, Any]:
    settings = {**HOST["settings"], "api_port": pve.port}  # type: ignore[dict-item]
    r = client.post("/api/hosts", json={**HOST, "settings": settings, **change})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def _run(client: TestClient, action: str, **inputs: Any) -> Any:
    host = _rt(client).inventory.get("pve1")
    return _call(client, _plugin(client).run_action, action, host, inputs)


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/proxmox/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _ring(client: TestClient, panel: str) -> list[float]:
    """How many are running and stopped."""
    found = re.search(r'data-chart="([^"]*)"', _panel(client, panel))
    assert found
    chart = json.loads(html.unescape(found[1]))
    assert chart["kind"] == "ring" and chart["filter"] == panel
    assert chart["keys"] == ["running", "stopped"]
    return chart["series"][0]["values"]  # type: ignore[no-any-return]


def _press(client: TestClient, panel: str, action: str, **params: str) -> Response:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    return client.post(f"/dashboard/panels/proxmox/{panel}/actions/{action}", data=data)


def _job(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    assert body["ok"], body

    async def settle() -> None:
        for task in list(_rt(client).jobs._tasks):
            await task

    _call(client, settle)
    (step,) = client.get(f"/api/jobs/{body['toast']['job']}").json()["results"]["steps"]
    return step["hosts"]["pve1"]  # type: ignore[no-any-return]


def _text(page: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


# ------------------------------------------------------------------ setting it up
def test_creates_and_stores_a_token(
    client: TestClient, pve: Pve, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    c = client
    made = _add(c, pve)
    assert made["used_by"] == ["proxmox"]  # by its OS type
    assert "api_token" not in made["secret_refs"]
    assert "not read yet" in _panel(c, "nodes")
    assert pve.requests == pve.commands == []  # looking at the page sets nothing up

    result = _run(c, "list")
    assert (result.ok, result.message) == (True, "4 guest(s), 2 running, 3 storage(s).")
    (script,) = pve.scripts
    privileges = "Datastore.Audit SDN.Audit Sys.Audit Sys.Modify VM.Audit VM.Config.CDROM"
    privileges += " VM.Config.HWType VM.Config.Options VM.Console VM.PowerMgmt VM.Snapshot"
    assert f"privileges='{privileges}'\n" in script
    assert "agent=VM.GuestAgent.Audit\nagent_before=VM.Monitor\n" in script
    assert "token=majakka-pve1\n" in script and "--privsep 1" in script
    saved = c.get("/api/hosts/pve1").json()
    assert _rt(c).secrets.get(saved["secret_refs"]["api_token"]).reveal() == pve.token
    assert saved["secret_refs"].keys() == {"password", "api_token"}
    # It is not what SSH signs in with.
    host = _rt(c).inventory.get("pve1")
    assert host and host.connection.credential_ref == saved["secret_refs"]["password"]

    # Once is enough, and the certificate is known too.
    before = len(pve.commands)
    assert _run(c, "list").ok and len(pve.commands) == before

    # The token is only in the vault, encrypted.
    secret = pve.token.split("=")[1]
    logs = c.get("/api/audit").text + c.get("/api/activity").text + capsys.readouterr().out
    assert secret not in logs
    files = [f for f in settings.data_dir.rglob("*") if f.is_file()]
    assert files and not any(secret.encode() in f.read_bytes() for f in files)
    entries = c.get("/api/activity", params={"area": "pve"}).json()["entries"]
    assert [(e["action"], e["outcome"]) for e in entries] == [("pve.connect", "success")]


def test_no_sudo(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    pve.sudo_error = "sudo: a password is required"
    result = _run(client, "list")
    assert not result.ok
    assert result.message == "Cannot create an API token: sudo: a password is required"
    assert "sudo: a password is required" in _panel(client, "nodes")
    assert pve.requests == []


def test_a_token_that_was_refused_is_not_replaced_without_asking(
    client: TestClient, pve: Pve
) -> None:
    _add(client, pve)
    assert _run(client, "list").ok
    pve.token = "deleted"
    result = _run(client, "list")
    assert not result.ok and "refused the API token" in result.message
    assert len(pve.scripts) == 1
    page = _panel(client, "nodes")
    assert "refused the API token" in page and "3d 2h" in page  # what was read before stays

    done = _job(client, _press(client, "nodes", "connect", host="pve1").json())
    assert done["ok"] and done["message"].startswith("Created an API token for majakka@pve.")
    assert len(pve.scripts) == 2
    assert "refused" not in _panel(client, "nodes")


def test_an_own_token(client: TestClient, pve: Pve) -> None:
    own = {**HOST["settings"], "api_port": pve.port, "api_token": "me@pam!lab=abc-123"}  # type: ignore[dict-item]
    pve.token = "me@pam!lab=abc-123"
    _add(client, pve, settings=own)
    assert _run(client, "list").ok and pve.scripts == []
    client.delete("/api/hosts/pve1")
    _add(client, pve, settings={**own, "api_token": "just-the-secret"})
    result = _run(client, "list")
    assert "must look like" in result.message and "just-the-secret" not in result.message


def test_a_renewed_certificate(client: TestClient, pve: Pve) -> None:
    """The page does not trust another certificate. A job asks the host over SSH which it is."""
    _add(client, pve)
    assert _run(client, "list").ok

    async def renew() -> None:
        await _close(pve)
        pve.server = await pve.start("second")  # type: ignore[attr-defined]

    _call(client, renew)
    plugin, host = _plugin(client), _rt(client).inventory.get("pve1")
    seen = len(pve.requests)
    _call(client, plugin._read_quietly, host)
    assert "another certificate" in _panel(client, "nodes") and len(pve.requests) == seen
    result = _run(client, "start", guests="102")
    assert (result.ok, result.message) == (True, "db (102): started")
    assert sum("status/start" in r for r in pve.requests) == 1
    assert "another certificate" not in _panel(client, "nodes")


def test_https_only_trusts_the_given_certificate(client: TestClient, pve: Pve) -> None:
    other, _ = _certificate(pve.directory, "other")

    async def get(certificate: str | None) -> int:
        async with HttpsApi("127.0.0.1", pve.port, certificate=certificate) as http:
            return (await http.request("GET", "/api2/json/version")).status

    assert _call(client, get, pve.pem) == 401  # it got an answer
    for wrong in (other, None):
        with pytest.raises(CertificateError):
            _call(client, get, wrong)


# ------------------------------------------------------------------ the page
def test_the_page(client: TestClient, pve: Pve) -> None:
    c = client
    assert "No hosts to show" in _panel(c, "guests")
    _add(c, pve)
    assert _run(c, "list").ok
    page = c.get("/plugins/proxmox").text
    order = re.findall(r'data-panel="proxmox/(\w+)', page) or re.findall(r"proxmox/(\w+)", page)
    assert list(dict.fromkeys(order))[:4] == ["vms", "containers", "nodes", "guests"]

    assert _ring(c, "vms") == [1, 1]  # without the template
    assert _ring(c, "containers") == [1, 0]
    nodes = _text(_panel(c, "nodes"))
    assert "pve1 - 3d 2h 1 (of 2) 1 (of 1)" in nodes  # core has not read the OS yet

    guests = _panel(c, "guests")
    assert "web&lt;b&gt;" in guests and "web<b>" not in guests
    rows = re.findall(r"<tr>.*?</tr>", guests, re.DOTALL)
    by_id = {
        i: next(r for r in rows if f'data-key="{i} on pve1"' in r) for i in (101, 102, 103, 900)
    }
    assert 'aria-label="Restart"' in by_id[101] and 'aria-label="Shut down"' in by_id[103]
    assert 'aria-label="Force stop"' in by_id[101] and "Force stop" not in by_id[102]
    assert guests.index('data-column="State"') < guests.index('data-column="Name"')
    assert 'aria-label="Start"' in by_id[102] and 'aria-label="Restart"' not in by_id[102]
    assert 'class="status ok" role="img" title="running"' in by_id[101]
    assert 'class="status critical" role="img" title="stopped"' in by_id[102]
    assert "running" not in _text(by_id[101]) and "stopped" not in _text(by_id[102])
    assert "102" in _panel(c, "guests", **{"search.0": "stopped"})  # the text still counts
    assert ">12(2,6)</td>" in by_id[101] and ">2</td>" in by_id[103]  # CPUs: all (sockets, cores)
    assert ">8 GB</td>" in by_id[101] and ">2 GB</td>" in by_id[103]  # 1.5 GB
    assert _text(by_id[102]).startswith("102 db VM")
    assert "template" in by_id[900] and "data-action" not in by_id[900]
    assert ">LXC</td>" in by_id[103] and "prod, sql" in by_id[102]

    # From the configurations of the guests.
    assert "vmbr0 (VLAN 10, 20)" in by_id[101] and "<td>vmbr0</td>" in by_id[103]
    assert 'aria-label="debian-13.iso. Eject"' in by_id[101]  # a click ejects it
    assert 'class="status" role="img" title="no ISO image"' in by_id[900]  # a template
    assert "ISO" not in by_id[102] and "ISO" not in by_id[103]  # not known, and a container
    assert guests.index('data-column="ISO"') < guests.index('data-column="Network"')
    # The QEMU guest agent, and the addresses that it and Proxmox VE say.
    assert ">yes</td>" in by_id[101] and ">no</td>" in by_id[900]
    assert "<td>192.0.2.21</td>" in by_id[101] and "<td>192.0.2.23</td>" in by_id[103]
    assert "172.17" not in guests and "fe80" not in guests and "2001:db8::23" not in guests
    for column, shown in (
        *(("Network", False), ("IP address", True), ("Agent", True)),
        *(("ISO", True), ("RAM", True), ("CPUs", False)),
    ):
        th = re.search(rf'<th[^>]*data-column="{re.escape(column)}"[^>]*>', guests)
        assert th and ("data-usual" in th[0]) is shown
    fixed = re.findall(r'<th class="[^"]*fixed"[^>]*data-column="([^"]+)"', guests)
    usual = ["ID", "State", "Name", "Type", "Uptime", "CPUs", "RAM", "ISO", "Agent"]
    assert fixed == [*usual, "Start at boot"]

    # The console, in a window of its own.
    console = re.search(r'<a [^>]*href="(/consoles/[^"]+)"[^>]*>', by_id[101])
    assert console and "data-window" in console[0] and 'target="_blank"' in console[0]
    assert html.unescape(console[1]) == "/consoles/proxmox?host=pve1&guest=101"
    assert "/consoles/" in by_id[103]
    assert "/consoles/" not in by_id[102] and "/consoles/" not in by_id[900]  # stopped, a template

    # Majakka does not monitor performance.
    assert 'data-column="CPU"' not in guests and 'data-column="Memory"' not in guests

    storage = _text(_panel(c, "storage", host="pve1"))
    assert "95%" in storage and "iso, vztmpl" in storage
    assert "95 GB" in storage and "100 GB" in storage and "(GB)" not in storage
    assert 'class="meter' in _panel(c, "storage", host="pve1")
    assert "nas nfs not active" in storage and "old dir disabled" in storage


def test_cd_drives() -> None:
    def iso(**config: str) -> str:
        return api.setup_of(config).iso

    found = api.setup_of({"ide2": "none,media=cdrom", "sata1": "local:iso/a.iso,media=cdrom"})
    assert found.cd_drives == {"ide2": "none", "sata1": "local:iso/a.iso"}
    assert api.setup_of({"agent": "1"}).agent and not api.setup_of({"agent": "0"}).agent
    assert (api.setup_of({"cores": "4"}).sockets, api.setup_of({}).sockets) == (1, 0)

    assert (
        iso(sata0="nas:iso/a.iso,media=cdrom", ide2="file=b:iso/b.iso,media=cdrom")
        == "b.iso, a.iso"
    )
    assert iso(ide2="cdrom,media=cdrom") == "CD drive of the host"
    assert iso(ide2="none,media=cdrom") == iso(ide2="lvm:vm-1-cloudinit,media=cdrom") == ""
    assert iso(scsi0="local:iso/a.iso,size=1G", description="ide2: x.iso,media=cdrom") == ""


def test_what_is_configured_for_guests(client: TestClient, pve: Pve) -> None:
    c = client
    _add(c, pve)

    def shown() -> list[tuple[str, str]]:
        """The colour and the text of RAM and CPU cores."""
        assert _run(c, "list").ok
        page = _panel(c, "nodes")
        cells = re.findall(r"<td[^>]*>((?:(?!</td>).)*\d%(?:(?!</td>).)*)</td>", page, re.DOTALL)
        colour = [re.search(r'class="text-(\w+)"', x) for x in cells]
        return [(m[1] if m else "", _text(x)) for m, x in zip(colour, cells, strict=True)]

    # 9.5 of 32 GB, and 12 + 2 of 8 CPUs.
    assert shown() == [("", "30%"), ("red", "175%")]
    assert "for guests that are running" in _panel(c, "nodes")
    pve.guests[102] |= {"maxmem": 16 * GB}  # stopped, but it counts
    pve.guests[900] |= {"maxmem": 99 * GB, "cpus": 99}  # a template does not
    pve.guests[101]["cpus"] = 10
    assert shown() == [("yellow", "80%"), ("yellow", "150%")]
    # Proxmox VE says that a container without a limit has all CPUs of the host.
    pve.guests[103]["cpus"] = "8"
    assert shown()[1] == ("", "125%")
    assert "Not counted: 1 container" in _panel(c, "nodes")

    limits = {"ram_yellow": 50, "ram_red": 75, "cpu_yellow": 120, "cpu_red": 200}
    _call(c, _plugin(c).ctx.save_settings, limits)
    assert shown() == [("red", "80%"), ("yellow", "125%")]


def test_start_at_boot_in_a_configuration() -> None:
    def boot(**config: str) -> api.Boot:
        return api.setup_of(config).boot

    assert boot() == api.Boot() and not boot(onboot="0").on
    assert boot(onboot="1", startup="order=2,up=30,down=60") == api.Boot(
        on=True, order=2, up=30, down=60
    )
    assert boot(startup="3").order == 3  # the short form
    assert boot(startup="up=5") == api.Boot(up=5)
    for text in ("order=0,up=30", "down=60", ""):
        assert boot(startup=text).startup == text


def test_changing_the_start_at_boot(client: TestClient, pve: Pve) -> None:
    c = client
    pve.nets[101] |= {"onboot": "1", "startup": "order=2"}
    pve.nets[102] = {"onboot": "1"}
    pve.nets[103] |= {"onboot": "1", "startup": "order=1,up=30"}
    pve.nets[900] |= {"onboot": "1"}  # a template never starts
    _add(c, pve)
    assert _run(c, "list").ok

    def sequence() -> list[str]:
        page = _panel(c, "boot", host="pve1")
        return [html.unescape(x) for x in re.findall(r"<span>([^<]+)</span></div>", page)]

    assert sequence() == [
        "pve1 boots",
        "Order 1",
        "dns (103) · then wait 30 s",
        "Order 2",
        "web<b> (101)",
        "No order",
        "db (102)",
    ]
    assert "yes, order 2" in _panel(c, "guests")
    page = drawer_get(c, "/hosts/pve1/details?plugin=proxmox").text
    titles = ("Boot sequence", "Storage", "Networking")
    assert [page.index(f"<summary>{t}<") for t in titles] == sorted(
        page.index(f"<summary>{t}<") for t in titles
    )

    drawer = drawer_get(c, "/drawers/proxmox/boot?host=pve1&guest=103").text
    assert "dns (103)" in drawer and 'data-field="order"' in drawer

    def save(guest: str, **params: str) -> dict[str, Any]:
        about = {"host": "pve1", "guest": guest, **params}
        data = {"csrf": csrf_from(c, "/hosts"), "params": json.dumps(about)}
        found = c.post("/drawers/proxmox/boot/actions/boot", data=data).json()
        return found  # type: ignore[no-any-return]

    assert _job(c, save("101", on="true", order="0", up="", down="90"))["ok"]
    assert pve.nets[101]["startup"] == "order=0,down=90"
    assert sequence()[1:3] == ["Order 0", "web<b> (101)"]
    assert _job(c, save("103", on="true", order="0", up="", down=""))["ok"]
    assert sequence()[1:4] == ["Order 0", "web<b> (101)", "dns (103)"]  # together in one box
    assert _job(c, save("103", on="false", order="", up="", down=""))["ok"]
    assert pve.nets[103]["onboot"] == "0" and "startup" not in pve.nets[103]

    assert "order" in save("101", on="true", order="first")["errors"]
    assert not save("900", on="true")["ok"]  # a template

    # On and off does not need the privilege that the order of a virtual machine does.
    pve.privileges.discard("Sys.Modify")
    assert _job(c, save("102", on="false", order="", up="", down=""))["ok"]
    refused = _job(c, save("102", on="false", order="5", up="", down=""))
    assert not refused["ok"] and "Create a new API token" in refused["message"]


def test_the_shared_clipboard(client: TestClient, pve: Pve) -> None:
    c = client
    pve.nets[101] |= {"vga": "virtio,memory=64", "digest": "abc"}
    pve.nets[102] = {"vga": "serial0"}
    _add(c, pve)
    assert _run(c, "list").ok

    def drawer(guest: str) -> str:
        return drawer_get(c, f"/drawers/proxmox/boot?host=pve1&guest={guest}").text

    def save(**params: str) -> dict[str, Any]:
        about = {"host": "pve1", "guest": "101", "on": "false", **params}
        data = {"csrf": csrf_from(c, "/hosts"), "params": json.dumps(about)}
        r = c.post("/drawers/proxmox/boot/actions/boot", data=data)
        return _job(c, r.json())

    field = 'data-field="clipboard"'
    assert field in drawer("101")
    assert field not in drawer("102") and field not in drawer("103")  # no display, a container

    done = save(clipboard="true")
    assert done["ok"] and "restarted by Proxmox VE" in done["message"]
    assert pve.nets[101]["vga"] == "virtio,memory=64,clipboard=vnc"
    assert pve.nets[101].get("onboot") is None  # only what is different
    assert save(clipboard="true", on="true")["ok"] and pve.nets[101]["onboot"] == "1"
    assert save(clipboard="false", on="false")["ok"]
    assert pve.nets[101]["vga"] == "virtio,memory=64" and pve.nets[101]["onboot"] == "0"

    del pve.nets[101]["vga"]  # the usual display
    assert _run(c, "clipboard", guest="101", on=True).ok
    assert pve.nets[101]["vga"] == "clipboard=vnc"
    assert _run(c, "clipboard", guest="101", on=False).ok and "vga" not in pve.nets[101]
    assert "nothing to change" in _run(c, "clipboard", guest="101", on=False).message
    assert not _run(c, "clipboard", guest="103", on=True).ok

    pve.privileges.discard("VM.Config.HWType")
    refused = _run(c, "clipboard", guest="101", on=True)
    assert not refused.ok and "Create a new API token" in refused.message


def test_consoles_in_proxmox(client: TestClient, pve: Pve) -> None:
    c = client
    _add(c, pve)
    assert _run(c, "list").ok
    usual = f"https://127.0.0.1:{pve.port}"

    def save(**params: str) -> dict[str, Any]:
        about = {"host": "pve1", **params}
        data = {"csrf": csrf_from(c, "/hosts"), "params": json.dumps(about)}
        r = c.post("/drawers/proxmox/host/actions/host_settings", data=data)
        return r.json()  # type: ignore[no-any-return]

    def go(where: str, guest: str) -> str:
        address = f"/consoles/proxmox{where}?host=pve1&guest={guest}"
        r = c.get(address, follow_redirects=False)
        assert r.status_code == 303, r.text
        return r.headers["location"]

    page = "/consoles/proxmox?host=pve1&guest=101"
    assert "data-socket" in c.get(page).text  # the usual choice
    assert "no realm" in save(consoles="native")["errors"]["realm"]
    pve.realms["sso"] = "openid"
    assert "sso" in save(consoles="native", realm="pam")["errors"]["realm"]
    assert "web" in save(consoles="native", web="http://pve.example.lan")["errors"]
    assert save(consoles="native")["ok"]  # there is only one realm
    drawer = drawer_get(c, "/hosts/pve1/details?plugin=proxmox").text
    assert 'value="sso"' in drawer and usual in drawer

    assert 'data-then="sign-in"' in c.get(page).text
    sent = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(go("/sign-in", "101")).query))
    assert sent == {"realm": "sso", "redirect-url": usual}
    address = urllib.parse.urlsplit(go("/open", "101"))
    assert f"{address.scheme}://{address.netloc}" == usual
    about = dict(urllib.parse.parse_qsl(address.query))
    expected = {"console": "kvm", "novnc": "1", "vmid": "101", "vmname": "web<b>", "node": "pve-a"}
    assert about == {**expected, "resize": "scale"}

    assert save(consoles="native", realm="sso", web="https://PVE.example.lan:443/")["ok"]
    assert go("/open", "103").startswith("https://pve.example.lan/?console=lxc&xtermjs=1&vmid=103")
    assert "no such virtual machine" in c.get(page.replace("101", "900")).text  # a template
    assert save(consoles="majakka")["ok"]
    assert "data-socket" in c.get(page).text


def test_only_administrators_choose_where_consoles_open(
    operator_client: TestClient, pve: Pve
) -> None:
    c = operator_client
    data = {"csrf": csrf_from(c, "/hosts"), "params": json.dumps({"host": "pve1"})}
    r = c.post("/drawers/proxmox/host/actions/host_settings", data=data)
    assert r.status_code == 403


@pytest.mark.parametrize(
    "text",
    ["", "pve.example.lan", "https://", "https://a@b", "https://a/b", "https://a?b", "https://a:x"],
)
def test_wrong_addresses_of_the_web_interface(text: str) -> None:
    with pytest.raises(ValueError, match="such as https"):
        api.web_address(text)


def test_addresses_of_the_web_interface() -> None:
    assert api.web_address(" https://[2001:DB8::1]:8006/ ") == "https://[2001:db8::1]:8006"


def test_changing_the_iso_image(client: TestClient, pve: Pve) -> None:
    c = client
    _add(c, pve)
    assert _run(c, "list").ok

    def done(body: dict[str, Any]) -> str:
        found = _job(c, body)
        assert found["ok"], found
        return found["message"]  # type: ignore[no-any-return]

    # Eject: the button asks first, in the browser.
    assert done(_press(c, "guests", "iso", host="pve1", guest="101", image="").json()) == (
        "web<b> (101): ejected debian-13.iso."
    )
    assert pve.nets[101]["ide2"] == "none,media=cdrom"
    row = next(r for r in _panel(c, "guests").split("<tr>") if 'data-key="101 on pve1"' in r)
    assert 'aria-label="No ISO image. Choose one"' in row

    # Choose one in a modal, with what is on the storages that hold ISO images.
    body = _press(c, "guests", "images", host="pve1", guest="101").json()
    assert body["ask"]["text"] == "Put an ISO image in the CD drive of web<b> (101)?"
    choices = body["ask"]["choices"]
    assert [x["label"] for x in choices] == ["alpine.iso", "debian-13.iso"]
    assert choices[0]["hint"] == "local · 1 GB"  # 60 MB: never 0 GB
    assert pve.nets[101]["ide2"] == "none,media=cdrom"  # nothing was done yet
    chosen = {"chosen": choices[0]["value"], "confirmed": "true"}
    body = _press(c, "guests", "images", host="pve1", guest="101", **chosen).json()
    assert done(body) == "web<b> (101): put alpine.iso in its CD drive (ide2)."
    assert pve.nets[101]["ide2"] == "local:iso/alpine.iso,media=cdrom"

    # What a browser sends is checked.
    body = _press(c, "guests", "images", host="pve1", guest="103").json()
    assert not body["ok"] and "No such virtual machine" in body["toast"]["message"]
    for wrong in ("nas:iso/other.iso", "local:iso/a.iso,media=disk", "local:images/x.qcow2"):
        result = _run(c, "iso", guest="101", image=wrong)
        assert not result.ok and "no such ISO image" in result.message
    assert not _run(c, "iso", guest="103", image="").ok  # a container
    assert pve.nets[101]["ide2"] == "local:iso/alpine.iso,media=cdrom"

    # A token from an older version lacks the privilege.
    pve.privileges -= {"VM.Config.CDROM"}
    result = _run(c, "iso", guest="101", image="")
    assert not result.ok and "Create a new API token" in result.message


def test_a_token_that_may_not_ask_guest_agents(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    assert _run(client, "list").ok
    pve.privileges -= {"VM.GuestAgent.Audit"}
    assert _run(client, "list").ok  # the rest is still read
    guests = _panel(client, "guests")
    assert "may not ask guest agents" in guests and "192.0.2.21" not in guests
    assert "192.0.2.23" in guests  # containers need no agent


def test_networking(client: TestClient, pve: Pve) -> None:
    c = client
    _add(c, pve)
    assert _run(c, "list").ok

    def shown(**view: str) -> list[str]:
        return re.findall(r"<tr><td>([\w.]+)</td>", _panel(c, "networks", host="pve1", **view))

    page = _panel(c, "networks", host="pve1")
    bridge = "vmbr0 bridge active web&lt;b&gt;, dns 192.0.2.5/24 192.0.2.1 eno1"
    assert bridge in _text(page)  # without the template
    for column, usual in (("VMs/LXCs", True), ("Address", False), ("Gateway", False)):
        th = re.search(f'<th[^>]*data-column="{column}"[^>]*>', page)
        assert th and ("data-usual" in th[0]) is usual
    assert re.findall(r'data-filter="(\w+)"( checked)?', page) == [
        ("active", " checked"),
        ("ip", ""),
        ("assigned", ""),
    ]
    assert shown() == ["guests", "vmbr0", "vmbr0.10", "vmbr0.30"]
    assert shown(active="false") == ["eno2", *shown()]
    assert shown(ip="true") == shown(active="false", ip="true") == ["vmbr0"]
    used = ["guests", "vmbr0", "vmbr0.10"]
    assert shown(assigned="true") == shown(active="false", assigned="true") == used
    vlans = _text(_panel(c, "networks", host="pve1", assigned="true"))
    assert "guests vlan active web&lt;b&gt; no" in vlans
    assert "vmbr0.10 vlan active web&lt;b&gt; no" in vlans
    assert "SDN.Audit" not in page

    # The configurations of the guests are not read each time.
    plugin = _plugin(c)

    def configs() -> int:
        return sum(r.endswith("/config") for r in pve.requests)

    async def read_again() -> None:
        plugin._tried.clear()
        plugin._freshen(plugin._hosts())
        await asyncio.gather(*plugin._reading.values())

    assert configs() == 4
    _call(c, read_again)
    assert configs() == 4
    pve.guests[104] = {"kind": "lxc", "name": "new", "status": "running"}
    pve.nets[104] = {"net0": "name=eth0,bridge=vmbr0"}
    _call(c, read_again)
    assert configs() == 5 and "dns, new" in _panel(c, "networks", host="pve1")
    state = plugin._states["pve1"]
    assert state.setups_at
    state.setups_at -= api.SETUPS_FRESH
    _call(c, read_again)
    assert configs() == 10
    assert _run(c, "list").ok and configs() == 15  # someone asked for it
    assert "private" not in state.model_dump_json()


def test_a_token_that_may_not_see_bridges(client: TestClient, pve: Pve) -> None:
    """Such as those that Majakka created before."""
    _add(client, pve)
    assert _run(client, "list").ok
    pve.privileges.remove("SDN.Audit")
    assert _run(client, "list").ok
    page = _panel(client, "networks", host="pve1")
    assert "privilege SDN.Audit" in page and "vmbr0.10" in page and "<td>vmbr0</td>" not in page
    assert _run(client, "connect").ok
    page = _panel(client, "networks", host="pve1")
    assert "privilege SDN.Audit" not in page and "<td>vmbr0</td>" in page


def test_the_other_panels_are_about_the_chosen_host(client: TestClient, pve: Pve) -> None:
    def shown(panel: str) -> bool:
        title = re.search(r'<th[^>]*data-column="Host"[^>]*>', _panel(client, panel))
        assert title  # users can always turn it on
        return "data-usual" in title[0]

    def chosen(**view: str) -> list[str]:
        page = _panel(client, "nodes", **view)
        return re.findall(r'data-choose="host" value="([^"]+)" aria-pressed="true"', page)

    _add(client, pve)
    _add(client, pve, id="pve2", name="pve2")
    assert _run(client, "list").ok
    # The first one at first, as in the other plugins.
    assert chosen() == chosen(host="gone") == ["pve1"] and chosen(host="pve2") == ["pve2"]
    assert 'data-choose="host" value="pve2" aria-pressed="false"' in _panel(client, "nodes")
    assert re.search(r'data-key="\d+ on pve1"', _panel(client, "guests"))
    assert not re.search(r'data-key="\d+ on pve1"', _panel(client, "guests", host="pve2"))
    # All rows are about one host.
    assert not any([shown("guests")]) and shown("nodes")


def test_the_rings_filter_the_guests(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    assert _run(client, "list").ok

    def shown(**view: str) -> list[int]:
        return sorted(map(int, re.findall(r'data-key="(\d+) on', _panel(client, "guests", **view))))

    assert shown() == shown(vms="", containers="other") == [101, 102, 103, 900]
    assert shown(vms="running") == [101]
    assert shown(vms="stopped") == [102]  # not the template
    assert shown(containers="running") == [103]
    assert shown(vms="stopped", containers="running") == [102, 103]
    assert shown(containers="stopped") == []
    assert "Click the chosen part" in _panel(client, "guests", containers="stopped")


def test_the_page_reads_the_api_again(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    assert _run(client, "list").ok
    plugin = _plugin(client)
    seen = len(pve.requests)
    _panel(client, "guests")
    assert not plugin._reading and len(pve.requests) == seen  # that was just read
    pve.guests[102]["status"] = "running"
    plugin._tried.clear()
    _panel(client, "guests")

    async def settle() -> None:
        await asyncio.gather(*plugin._reading.values())

    _call(client, settle)
    assert _ring(client, "vms") == [2, 0]
    assert len(pve.scripts) == 1


def test_read_only_users_have_no_buttons(reader_client: TestClient, pve: Pve) -> None:
    guests = _panel(reader_client, "guests")
    assert "data-action" not in guests and "/consoles/" not in guests
    assert _press(reader_client, "guests", "stop", host="pve1", guests="101").status_code == 403


def test_what_was_read_survives_a_restart(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    assert _run(client, "list").ok
    again = ProxmoxPlugin(_plugin(client).ctx)
    _call(client, again.setup)
    assert again._states["pve1"].node == "pve-a"


# ------------------------------------------------------------------ start, stop, restart
def test_buttons_change_guests(client: TestClient, pve: Pve) -> None:
    c = client
    _add(c, pve)
    assert _run(c, "list").ok

    def press(action: str, **params: str) -> str:
        done = _job(c, _press(c, "guests", action, **params).json())
        assert done["ok"], done
        return done["message"]  # type: ignore[no-any-return]

    one = {"host": "pve1", "guests": "101"}
    assert press("stop", **one) == "web<b> (101): stopped"
    assert press("start", **one) == "web<b> (101): started"
    assert press("restart", host="pve1", guests="103") == "dns (103): restarted"
    changes = [r.rpartition("pve-a/")[2] for r in pve.requests if r.startswith("POST")]
    assert changes == [
        "qemu/101/status/shutdown",
        "qemu/101/status/start",
        "lxc/103/status/reboot",
    ]
    # Several rows, some of which are already stopped.
    selected = "101 on pve1\n102 on pve1\n103 on pve1"
    assert press("stop", selected=selected, force="true") == "3 of 3 done."
    changes = sorted(r.rpartition("pve-a/")[2] for r in pve.requests[-20:] if "/status/stop" in r)
    assert changes == ["lxc/103/status/stop", "qemu/101/status/stop"]
    assert _ring(c, "vms") == [0, 2]


def test_the_page_follows_what_is_going_on(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    assert _run(client, "list").ok
    plugin = _plugin(client)
    assert "data-reload" not in _panel(client, "guests")
    started = _press(client, "guests", "start", host="pve1", guests="102").json()
    assert "data-reload" in _panel(client, "guests")  # also before the job has begun
    _job(client, started)  # wait for it: it is done with that guest at the end
    plugin._pressed = 0
    plugin._doing["pve1", 101] = "shutting down"
    page = _panel(client, "guests")
    row = next(r for r in page.split("<tr>") if 'data-key="101 on pve1"' in r)
    assert "shutting down" in row and not re.search(r"data-action=\"(start|stop|restart)\"", row)
    result = _run(client, "stop", guests="101")
    assert result.message == "web<b> (101): it is shutting down already"
    assert plugin._doing == {("pve1", 101): "shutting down"}  # that of the other one


def test_what_goes_wrong_with_a_guest(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    assert "Nothing was done" in _run(client, "start", guests="102, 555").message
    assert "555" in _run(client, "start", guests="102, 555").message
    assert not _run(client, "stop", guests="900").ok  # a template
    assert not any(r.startswith("POST") for r in pve.requests)
    result = _run(client, "restart", guests="102")
    assert (result.ok, result.message) == (False, "db (102): it is not running")
    pve.task_result = "VM quit/powerdown failed - got timeout"
    result = _run(client, "stop", guests="101,102")
    assert (result.ok, result.message) == (False, "1 of 2 done.")
    assert "web<b> (101): VM quit/powerdown failed - got timeout" in result.output
    assert _plugin(client)._doing == {}


def test_what_a_browser_sends_is_checked(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    for params in (
        {"host": "nope", "guests": "101"},
        {"host": "pve1", "guests": "101/../../x"},
        {"selected": ""},
        {"selected": "101 on nope"},
        {"selected": "x on pve1"},
    ):
        body = _press(client, "guests", "stop", **params).json()
        if body["ok"]:  # found out in the job
            assert not _job(client, body)["ok"]
    assert pve.requests == [] or not any("status/shutdown" in r for r in pve.requests)
    assert guest_ids("101, 102 101") == [101, 102]
    with pytest.raises(ValueError, match="at once"):
        guest_ids(",".join(map(str, range(100, 700))))


def test_other_types_of_hosts_are_left_alone(client: TestClient, pve: Pve) -> None:
    body = {**HOST, "name": "box", "os_type": "linux", "plugins": ["proxmox"]}
    assert client.post("/api/hosts", json=body).status_code == 201
    assert "No hosts to show" in _panel(client, "guests")
    host = _rt(client).inventory.get("box")
    result = _call(client, _plugin(client).run_action, "list", host, {})
    assert not result.ok and pve.commands == []


# ------------------------------------------------------------------ the OS type
def test_a_new_service_account_is_used_at_once(client: TestClient, pve: Pve) -> None:
    c, rt = client, _rt(client)
    later = {**HOST, "settings": {"api_port": pve.port}, "credentials_later": True}
    assert c.post("/api/hosts", json=later).json()["needs_credentials"] is True
    assert "First" in drawer_get(c, "/hosts/pve1/bootstrap").text  # the host key
    c.put("/api/hosts/pve1/host-keys", json={"keys": [KEY]})
    page = drawer_get(c, "/hosts/pve1/bootstrap").text
    assert 'name="install_sudo"' in page and 'name="admin_ssh_key"' in page
    assert re.search(r'name="administrator"\s+checked', page)

    account = {**HOST["settings"], "api_port": pve.port}  # type: ignore[dict-item]
    saved = _call(c, rt.inventory.set_account, "pve1", "127.0.0.1", account)
    _call(c, rt.bootstrap.on_created, saved)

    async def settle() -> None:
        for task in list(rt.jobs._tasks):
            await task

    _call(c, settle)
    assert len(pve.scripts) == 1 and _ring(c, "vms") == [1, 1]


def test_apt_can_use_a_proxmox_host(client: TestClient, pve: Pve) -> None:
    made = _add(client, pve, plugins=["apt"])
    assert set(made["used_by"]) == {"apt", "proxmox"}
    rt = _rt(client)
    provider = _call(client, rt.jobs._provider_for, rt.inventory.get("pve1"))
    assert provider is rt.plugins.get("apt")
    assert "pve1" in client.get("/dashboard/panels/apt/pending").text


def test_majakka_reads_the_os_for_everyone(client: TestClient, pve: Pve) -> None:
    c, rt = client, _rt(client)
    c.post("/api/hosts", json={**HOST, "os_type": "linux", "plugins": ["apt"]})

    def read() -> str:
        host = rt.inventory.get("pve1")

        async def sign_in() -> None:
            rt.access.verified(host, sudo=True)
            await rt.access.read_facts(host)

        _call(c, sign_in)
        return rt.access.os(host)

    assert read() == "Debian 13"
    assert proxmox.READ_OS not in pve.commands
    # Another OS type: what was read before does not count.
    settings = {"username": "majakka", "auth": "password", "api_port": pve.port}
    r = c.put("/api/hosts/pve1", json={**HOST, "settings": settings, "plugins": ["apt"]})
    assert r.status_code == 200 and r.json()["os"] is None
    assert read() == "Proxmox VE 9.1.2"
    assert c.get("/api/hosts/pve1").json()["os"] == "Proxmox VE 9.1.2"
    assert "Proxmox VE 9.1.2" in c.get("/hosts").text
    for plugin in ("apt", "proxmox"):
        (host,) = (h for h in rt.plugins.get(plugin).ctx.hosts() if h.id == "pve1")
        assert host.facts["os"] == "Proxmox VE 9.1.2"
    assert _run(c, "list").ok
    assert "pve1 Proxmox VE 9.1.2 3d 2h" in _text(_panel(c, "nodes"))
    pve.os = CommandResult(1, "", "no packages found")
    assert read() == "Debian 13"  # it is not Proxmox VE

    # From before Majakka kept how it was read: not known for this type.
    known = rt.access._known["pve1"]
    rt.access._known["pve1"] = known.model_copy(update={"os_type": ""})
    assert rt.access.os(rt.inventory.get("pve1")) == ""


def test_a_linux_host_can_become_a_proxmox_host(client: TestClient, pve: Pve) -> None:
    c, rt = client, _rt(client)
    c.post("/api/hosts", json={**HOST, "os_type": "linux"})
    form = drawer_get(c, "/hosts/pve1/edit").text
    proxmox_part = form.split('data-os-type="proxmox"')[1]
    assert 'name="proxmox.username" value="majakka"' in proxmox_part
    assert "(saved: leave empty to keep)" in proxmox_part
    assert "proxmox.credentials" not in form and 'data-claims-types="proxmox"' in form
    # With the login that is there.
    settings = {"username": "majakka", "auth": "password", "api_port": pve.port}
    r = c.put("/api/hosts/pve1", json={**HOST, "settings": settings})
    assert r.status_code == 200, r.text
    assert rt.secrets.get(r.json()["secret_refs"]["password"]).reveal() == "pw"
    assert _run(c, "list").ok
    # And back: the API token is not for Linux.
    ref = c.get("/api/hosts/pve1").json()["secret_refs"]["api_token"]
    r = c.put("/api/hosts/pve1", json={**HOST, "os_type": "linux", "settings": {**settings}})
    assert r.status_code == 422  # api_port is not a setting of Linux
    del settings["api_port"]
    r = c.put("/api/hosts/pve1", json={**HOST, "os_type": "linux", "settings": settings})
    assert r.json()["secret_refs"].keys() == {"password"} and not rt.secrets.exists(ref)
    # Windows has another kind of login.
    windows = {"username": "majakka"}
    r = c.put("/api/hosts/pve1", json={**HOST, "os_type": "windows", "settings": windows})
    assert r.status_code == 422 and "Password: enter a value" in r.text


def test_secrets_are_only_for_optional_fields_of_own_hosts(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    client.post("/api/hosts", json={**HOST, "name": "box", "os_type": "linux"})
    rt, save = _rt(client), _plugin(client).ctx.save_secret
    ours, other = rt.inventory.get("pve1"), rt.inventory.get("box")
    for host, name in ((ours, "password"), (ours, "username"), (ours, "x"), (other, "password")):
        with pytest.raises(ValueError, match=r"optional secret|own OS types"):
            _call(client, save, host, name, "value")
    assert ours
    moved = ours.model_copy(
        update={"connection": ours.connection.model_copy(update={"address": "192.0.2.9"})}
    )
    with pytest.raises(ValueError, match="changed meanwhile"):
        _call(client, save, moved, "api_token", "value")


def test_a_service_account_needs_the_fields_of_a_login() -> None:
    kind = proxmox.ProxmoxPlugin.manifest.os_types[0]
    assert kind.service_account == "linux"
    with pytest.raises(ValueError, match="service_account=linux needs"):
        OSTypeSpec(id="x", label="X", transport="ssh", service_account="linux")
    with pytest.raises(ValueError, match="service_account=linux needs"):
        OSTypeSpec(id="x", label="X", service_account="linux", fields=LINUX.fields)
    with pytest.raises(ValueError, match="read_os needs"):
        OSTypeSpec(id="x", label="X", read_os="true")


# ------------------------------------------------------------------ guests that are hosts
def _guest_host(client: TestClient, address: str = "192.0.2.21") -> None:
    settings = {"username": "root", "auth": "password", "password": "pw"}
    body = {"name": "web", "address": address, "os_type": "linux", "ping": False}
    r = client.post("/api/hosts", json={**body, "plugins": ["apt"], "settings": settings})
    assert r.status_code == 201, r.text


def _patch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, backup: Any = "", **inputs: Any
) -> dict[str, Any]:
    """Install updates on the host web with a workflow of two steps that do so."""
    rt = _rt(client)
    apt: Any = rt.plugins.get("apt")

    async def run_action(action: str, host: Any, inputs: dict[str, Any]) -> ActionResult:
        installed.append(host.id)
        return ActionResult(message="Installed.")

    installed: list[str] = []
    monkeypatch.setattr(apt, "run_action", run_action)
    step = StepSpec(plugin="apt", action="apply", hosts=["web"], inputs=inputs, backup=backup)
    name = f"Patch {datetime.now(UTC).timestamp()}"
    workflow = _call(client, rt.workflows.create, WorkflowSpec(name=name, steps=[step, step]))
    job = _call(client, rt.jobs.run_workflow, workflow, "admin")

    async def settle() -> None:
        for task in list(rt.jobs._tasks):
            await task

    _call(client, settle)
    steps = client.get(f"/api/jobs/{job}").json()["results"]["steps"]
    return {"installed": installed, "steps": steps, "job": job}


def test_a_snapshot_before_updates(
    client: TestClient, pve: Pve, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client
    _add(c, pve)
    assert _run(c, "list").ok
    _guest_host(c)
    before = list(pve.snapshots[101])
    # Off at first.
    done = _patch(c, monkeypatch)
    assert len(done["installed"]) == 2 and pve.snapshots[101] == before
    save = _plugin(c).ctx.save_settings
    _call(c, save, {"snapshot_before_updates": True, "snapshots_kept": 2})
    _patch(c, monkeypatch, dry_run=True)
    assert pve.snapshots[101] == before  # nothing is installed

    old = ["majakka-20200101-000000", "majakka-20200102-000000", "majakka-20200103-000000"]
    pve.snapshots[101] += old
    done = _patch(c, monkeypatch)
    assert len(done["installed"]) == 2
    # One for the whole job. Only those from before updates are deleted, and the newest stay.
    *kept, new = pve.snapshots[101]
    assert kept == [*before, old[2]] and re.fullmatch(r"majakka-\d{8}-\d{6}", new)
    first, second = (s["hosts"]["web"] for s in done["steps"])
    assert first["backup"] == f"web<b> (101): took the snapshot {new}." and "backup" not in second
    assert f"took the snapshot {new}" in c.get(f"/jobs/{done['job']}").text
    assert "pve.backup" in c.get("/api/activity").text

    # Each step can have its own choice, whatever the setting is.
    count = len(pve.snapshots[101])
    done = _patch(c, monkeypatch, backup="no")
    assert len(done["installed"]) == 2 and pve.snapshots[101][-1] == new
    _call(c, save, {"snapshot_before_updates": False})
    pve.snapshots[101].remove(new)
    done = _patch(c, monkeypatch, backup="yes")
    assert "took the snapshot" in done["steps"][0]["hosts"]["web"]["backup"]
    assert len(pve.snapshots[101]) == count
    _call(c, save, {"snapshot_before_updates": True})

    # Where there cannot be one, updates go on, and the job says so.
    pve.no_snapshots.add(101)
    done = _patch(c, monkeypatch)
    assert (
        len(done["installed"]) == 2 and "no snapshot" in done["steps"][0]["hosts"]["web"]["backup"]
    )
    pve.no_snapshots.clear()

    # If it fails, nothing is installed.
    pve.task_result = "snapshot feature is locked"
    done = _patch(c, monkeypatch)
    said = done["steps"][0]["hosts"]["web"]["message"]
    assert not done["installed"] and "Nothing was installed" in said and "is locked" in said
    pve.task_result = "OK"
    pve.privileges.discard("VM.Snapshot")
    done = _patch(c, monkeypatch)
    assert not done["installed"]
    assert "Create a new API token" in done["steps"][0]["hosts"]["web"]["message"]


def test_snapshots_as_an_action(client: TestClient, pve: Pve) -> None:
    _add(client, pve)
    result = _run(client, "snapshot", guests="101, 103")
    assert result.ok and result.message == "2 of 2 done."
    assert pve.snapshots[103][0].startswith("majakka-manual-")
    assert not _run(client, "snapshot", guests="900").ok  # a template
    pve.no_snapshots.add(103)
    assert not _run(client, "snapshot", guests="103").ok  # asked for, so it is a problem


def test_a_guest_can_be_added_as_a_host(client: TestClient, pve: Pve) -> None:
    c = client
    pve.nets[101]["ostype"] = "win11"
    pve.guests[101]["tags"] = "prod;web"
    _add(c, pve)
    assert _run(c, "list").ok

    def offered() -> set[str]:
        rows = _panel(c, "guests").split("<tr>")
        found = (re.search(r'data-key="(\d+) on', r) for r in rows if "Add as host" in r)
        return {m[1] for m in found if m}

    assert offered() == {"101", "102", "103"}  # not the template
    body = _press(c, "guests", "add_host", host="pve1", guest="101").json()
    assert body["ok"], body
    href = next(v for v in _strings(body) if v.startswith("/hosts/new?"))
    page = drawer_get(c, href).text
    assert 'value="web&lt;b&gt;"' in page and 'value="192.0.2.21"' in page
    assert 'value="prod, web"' in page
    assert re.search(r'<option value="windows" selected', page)
    assert not _press(c, "guests", "add_host", host="pve1", guest="900").json()["ok"]
    _guest_host(c)
    assert offered() == {"102", "103"}
    host_id = _rt(c).inventory.all()[-1].id
    details = f"/hosts/{host_id}/details"
    assert f'<a href="{details}">web</a>' in _panel(c, "guests")  # the host that it is
    assert drawer_get(c, details).status_code == 200

    # Majakka restarts that one itself, after it showed what else stops.
    rows = {
        m[1]: r
        for r in _panel(c, "guests").split("<tr>")
        if (m := re.search(r'data-key="(\d+) on', r))
    }
    href = reboot_href("proxmox", _rt(c).inventory.all()[-1].id)
    assert f'href="{href}"' in rows["101"] and 'data-action="restart"' not in rows["101"]
    assert "%2Freboot%3F" not in rows["103"] and 'data-confirm="Restart dns (103)?"' in rows["103"]
    assert 'data-confirm="Start ' in rows["102"]
    drawer = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)["drawer"][0]
    page = drawer_get(c, drawer).text
    assert "Host reboot" in page and "Reboot via Proxmox VE</button>" in page
    assert "Reboot via" not in drawer_get(c, "/hosts/pve1/reboot").text
    for wrong in (drawer.replace("proxmox", "docker"), "/hosts/pve1/reboot?plugin=docker"):
        assert drawer_get(c, wrong).status_code == 404
    # What a link fills in is checked.
    assert re.search(
        r'<option value="linux" selected', drawer_get(c, "/hosts/new?os_type=nope").text
    )


def test_the_question_before_updates_asks_about_a_backup(
    client: TestClient, pve: Pve, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client
    rt = _rt(c)
    assert rt.jobs.backs_up() is None  # no Proxmox host: nothing to choose
    _add(c, pve)
    assert rt.jobs.backs_up() is False
    _guest_host(c)
    apt: Any = rt.plugins.get("apt")

    async def view(*_: Any) -> PanelContent:
        def button(action: str, **params: str) -> Button:
            return Button(action=action, label="Go", confirm="Sure?", params=params)

        buttons = [button("apply"), button("apply", dry_run="true"), button("autoremove")]
        return PanelContent(blocks=[Buttons(items=buttons)])

    async def panel_action(*_: Any) -> ActionResult:
        host = rt.inventory.get("web")
        return ActionResult(message="", job_id=await apt.ctx.start_job("apply", [host], {}))

    started: list[Any] = []

    async def steps(job_id: str, kind: str, steps: Any) -> None:
        started.extend(s.backup for s in steps)

    monkeypatch.setattr(apt, "panel_view", view)
    monkeypatch.setattr(apt, "panel_action", panel_action)
    monkeypatch.setattr(rt.jobs, "_run_steps", steps)
    url = "/dashboard/panels/apt/updates"
    assert re.findall(r'data-backup="(\w+)"', c.get(url).text) == ["no"]
    _call(c, _plugin(c).ctx.save_settings, {"snapshot_before_updates": True})
    assert re.findall(r'data-backup="(\w+)"', c.get(url).text) == ["yes"]
    for chosen in ("no", "yes", ""):
        data = {"csrf": csrf_from(c, "/hosts"), "params": "{}", "backup": chosen}
        assert c.post(f"{url}/actions/apply", data=data).json()["ok"]
    data["backup"] = "maybe"
    assert c.post(f"{url}/actions/apply", data=data).status_code == 400
    assert started == ["no", "yes", ""]
    assert '"backs_up": true' in c.get("/workflows/new").text


def test_addresses_that_are_set_in_proxmox() -> None:
    found = api.setup_of({"net0": "name=eth0,bridge=vmbr0,ip=192.0.2.5/24", "ostype": "debian"})
    assert found.fixed == ["192.0.2.5"] and found.os == "debian"
    found = api.setup_of({"ipconfig0": "ip=192.0.2.6/24,gw=192.0.2.1", "ipconfig1": "ip=dhcp"})
    assert found.fixed == ["192.0.2.6"]


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def test_backup_jobs_count_for_the_hosts_that_guests_are(client: TestClient, pve: Pve) -> None:
    rt = _rt(client)
    _add(client, pve)
    # Guest 101 by the address its agent says, and 102 by name. The plugin does not use them.
    for name, address in (("shop", "192.0.2.21"), ("db", "192.0.2.22")):
        _add(
            client,
            pve,
            name=name,
            address=address,
            os_type="linux",
            settings={"username": "majakka", "auth": "password", "password": "pw"},
        )

    def backups() -> list[int | None]:
        assert _run(
            client,
            "list",
        ).ok
        _plugin(client)._states["pve1"].setups_at = None  # read all of it the next time
        _call(client, rt.host_data.look)
        hosts = [rt.inventory.get(i) for i in ("shop", "db", "pve1")]
        return [h.facts.get("data", {}).get("backups") if h else None for h in hosts]

    assert backups() == [None, None, None]  # the jobs could not be read: nothing is known
    pve.jobs = [
        {"id": "backup-1", "guests": {101: 1, 103: 1}},
        {"id": "old:1", "enabled": "1", "guests": {101: 1, 102: 0}},  # none of the disks of 102
        {"id": "off", "enabled": 0, "guests": {102: 1}},
    ]
    assert backups() == [2, 0, None]
    page = client.get("/hosts").text
    assert "2 scheduled backups, from Proxmox VE." in page
    assert "0 scheduled backups, from Proxmox VE." in page
    shop = rt.inventory.get("shop")
    assert shop and "proxmox" not in rt.host_use.plugins_for(shop)
    assert "<code>backups</code>" in drawer_get(client, "/hosts/shop/edit").text
    # Turned off in the settings of the plugin.
    _call(client, rt.host_data.save_used, "proxmox", True, set())
    assert backups() == [None, None, None]


def test_a_host_can_be_rebooted_via_proxmox(client: TestClient, pve: Pve) -> None:
    c, rt = client, _rt(client)
    _add(c, pve)
    assert _run(c, "list").ok
    _guest_host(c)
    web = next(h for h in rt.inventory.all() if h.name == "web")
    url = f"/hosts/{web.id}/reboot?plugin=proxmox"

    def press(via: str = "proxmox") -> Response:
        r = drawer_post(c, url, {"csrf": csrf_from(c, "/hosts"), "via": via})

        async def wait() -> None:
            for task in list(rt.jobs._tasks):
                await task

        c.portal.call(wait)  # type: ignore[union-attr]
        return r

    def reboots() -> int:
        return sum(r.startswith("POST") and "/101/status/reboot" in r for r in pve.requests)

    assert press().status_code == 200 and reboots() == 1
    job = c.get("/api/jobs").json()[0]
    assert job["kind"] == "host.reboot" and job["params"]["via"] == "proxmox"
    assert job["results"][web.id] == {"ok": True, "rebooted": "web<b> (101): restarted"}
    assert "web&lt;b&gt; (101): restarted" in c.get(f"/jobs/{job['id']}").text

    # One that cannot, and one that is not there.
    for other in ("apt", "nope"):
        r = press(other)
        assert r.status_code == 400 and "cannot reboot this host" in r.text
    # What Proxmox VE says is in the job.
    pve.task_result = "VM quit/powerdown failed - got timeout"
    press()
    result = c.get("/api/jobs").json()[0]["results"][web.id]
    assert not result["ok"] and "got timeout" in result["error"]
    pve.task_result = "OK"

    # Without a login, Proxmox VE still can. Outside the maintenance window, nothing can.
    tried = reboots()
    with pytest.MonkeyPatch.context() as m:
        m.setattr(rt.reboots, "possible", lambda host: False)
        page = drawer_get(c, url).text
        assert "cannot sign in to web" in page
        assert re.findall(r"<button type=\"submit\"[^>]*>", page)[0].endswith(" disabled>")
        assert not re.findall(r"<button type=\"submit\"[^>]*>", page)[1].endswith(" disabled>")
        assert press("").status_code == 400
        assert press().status_code == 200 and reboots() == tried + 1
    with pytest.MonkeyPatch.context() as m:
        m.setattr(rt.maintenance, "reboot_refusal", lambda host: "Outside the window.")
        assert drawer_get(c, url).text.count(" disabled>") == 2
        assert press().status_code == 400 and reboots() == tried + 1
    with pytest.MonkeyPatch.context() as m:  # that of the hypervisor, for all jobs
        m.setattr(rt.maintenance, "refusal", lambda host: f"Not now on {host.name}.")
        press()
        assert c.get("/api/jobs").json()[0]["results"][web.id]["error"] == "Not now on pve1."
    assert reboots() == tried + 1
