"""SSH host keys, against a real SSH server on this machine."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from collections.abc import Iterator
from typing import Any

import asyncssh
import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.config import Settings
from majakka.core.host_keys import HostKeyError

PASSWORD = "target-password"


class _Auth(asyncssh.SSHServer):
    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return password == PASSWORD


class Sshd:
    """A server whose host key can be replaced."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.port = 0
        self.server: Any = None
        self.start("ssh-ed25519")

    def call(self, fn: Any, *args: Any) -> Any:
        return self.client.portal.call(fn, *args)  # type: ignore[union-attr]

    def start(self, algorithm: str) -> None:
        self.stop()
        self.key = asyncssh.generate_private_key(algorithm)

        async def listen() -> Any:
            return await asyncssh.listen(
                "127.0.0.1",
                self.port,
                server_factory=_Auth,
                server_host_keys=[self.key],
                process_factory=lambda p: (p.stdout.write("hello"), p.exit(0)),
            )

        self.server = self.call(listen)
        self.port = self.server.get_port()

    def stop(self) -> None:
        async def close() -> None:
            self.server.close()
            await self.server.wait_closed()

        if self.server is not None:
            self.call(close)
            self.server = None

    @property
    def public(self) -> str:
        return " ".join(self.key.export_public_key().decode().split()[:2])

    @property
    def name(self) -> str:
        return f"[127.0.0.1]:{self.port}"

    def run(self) -> str:
        """Connect the way a plugin does."""
        rt = self.client.app.state.runtime  # type: ignore[attr-defined]

        async def connect() -> str:
            async with await rt.transports.open(rt.inventory.get("box")) as ssh:
                return str((await ssh.run("x")).stdout)

        return str(self.call(connect))


@pytest.fixture
def sshd(client: TestClient, settings: Settings) -> Iterator[Sshd]:
    settings.secrets_dir.mkdir()
    (settings.secrets_dir / "box_password").write_text(PASSWORD, encoding="utf-8")
    server = Sshd(client)
    assert client.post("/api/targets", json=_target(server)).status_code == 201
    yield server
    server.stop()


def _target(sshd: Sshd, **settings: Any) -> dict[str, Any]:
    return {
        "id": "box",
        "name": "box",
        "address": "127.0.0.1",
        "kind": "linux",
        "ping": False,
        "settings": {
            "port": sshd.port,
            "username": "majakka",
            "auth": "password",
            "password": "secret:box_password",
            **settings,
        },
    }


def _post(c: TestClient, path: str, **data: Any) -> Any:
    return c.post(path, data={**data, "csrf": csrf_from(c, "/targets/new")})


def _accept(c: TestClient, page: str) -> Any:
    keys = re.findall(r'name="key" value="([^"]+)"', page)
    address = re.search(r'name="address" value="([^"]+)"', page)
    assert keys and address
    return _post(c, "/targets/box/host-keys/trust", key=keys, address=address[1])


def _import(c: TestClient, text: str) -> dict[str, Any]:
    r = c.post("/api/host-keys/import", json={"known_hosts": text})
    assert r.status_code == 200
    return r.json()  # type: ignore[no-any-return]


def test_accept_a_key_and_later_a_changed_one(client: TestClient, sshd: Sshd) -> None:
    c = client
    with pytest.raises(HostKeyError, match="No host key is trusted"):
        sshd.run()
    assert "none trusted" in c.get("/targets").text
    page = _post(c, "/targets/box/host-keys/scan").text
    assert sshd.key.get_fingerprint() in page and "has changed" not in page
    assert c.get("/api/host-keys").json() == []  # looking does not trust
    assert "is trusted." in _accept(c, page).text
    assert sshd.run() == "hello"
    assert "already trusted" in _post(c, "/targets/box/host-keys/scan").text

    old = sshd.key.get_fingerprint()
    sshd.start("ssh-ed25519")
    with pytest.raises(HostKeyError, match="not the trusted one"):
        sshd.run()
    page = _post(c, "/targets/box/host-keys/scan").text
    assert "The host key has changed." in page
    _accept(c, page)
    assert sshd.run() == "hello"
    assert [k["fingerprint"] for k in c.get("/api/host-keys").json()] == [
        sshd.key.get_fingerprint()
    ]
    entry = c.get("/api/audit", params={"category": "host_key"}).json()["entries"][0]
    assert entry["subject"] == sshd.name and entry["detail"]["replaced"] == [old]


def test_a_key_of_another_type_counts_as_changed(client: TestClient, sshd: Sshd) -> None:
    _import(client, f"{sshd.name} {sshd.public}")
    sshd.start("ecdsa-sha2-nistp256")
    with pytest.raises(HostKeyError, match="did not offer the trusted host key"):
        sshd.run()
    assert "The host key has changed." in _post(client, "/targets/box/host-keys/scan").text


def test_checking_can_be_turned_off_per_target(client: TestClient, sshd: Sshd) -> None:
    c = client
    c.put("/api/targets/box", json=_target(sshd, skip_host_key_check=True))
    assert sshd.run() == "hello"
    assert "not checked" in c.get("/targets").text
    assert "sends it the password" in c.get("/targets/box/host-keys").text
    entry = c.get("/api/audit", params={"category": "target"}).json()["entries"][0]
    assert entry["detail"]["host_key_checking"] == "off"
    # The form shows it. A form without the field turns checking on again.
    assert re.search(r'name="linux.skip_host_key_check" checked', c.get("/targets/box/edit").text)
    form = {"name": "box", "kind": "linux", "address": "127.0.0.1", "ping": "no"}
    form |= {"linux.port": str(sshd.port), "linux.username": "majakka", "linux.auth": "password"}
    page = _post(c, "/targets/box/edit", **form)
    assert str(page.url).endswith("/targets/box/host-keys")  # no key yet: accept it next
    assert c.get("/api/targets/box").json()["connection"]["verify_host_key"] is True


def test_known_hosts_file_and_precedence(
    client: TestClient, sshd: Sshd, settings: Settings
) -> None:
    file = settings.ssh_known_hosts
    file.write_text(f"{sshd.name} {sshd.public}\n", encoding="utf-8")  # no restart needed
    assert sshd.run() == "hello"
    assert "From the <code>known_hosts</code> file" in client.get("/targets/box/host-keys").text
    # A stored key is used instead of the file's.
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    assert client.put("/api/targets/box/host-keys", json={"keys": [other]}).status_code == 204
    with pytest.raises(HostKeyError, match="not the trusted one"):
        sshd.run()
    # A key the file revokes is refused even if it is stored.
    client.put("/api/targets/box/host-keys", json={"keys": [sshd.public]})
    assert sshd.run() == "hello"
    file.write_text(f"@revoked {sshd.name} {sshd.public}\n", encoding="utf-8")
    with pytest.raises(HostKeyError):
        sshd.run()


def test_import(client: TestClient, sshd: Sshd) -> None:
    salt = b"0123456789abcdefghij"
    digest = hmac.new(salt, sshd.name.encode(), hashlib.sha1).digest()
    hashed = f"|1|{base64.b64encode(salt).decode()}|{base64.b64encode(digest).decode()}"
    key = sshd.public
    done = _import(
        client,
        "\n".join(
            [
                "# a comment",
                f"Web01.example.lan,192.0.2.10 {key} comment",
                f"{hashed} {key}",
                f"|1|AAAA|AAAA {key}",
                f"*.example.lan {key}",
                f"@cert-authority web02.example.lan {key}",
                "web03.example.lan ssh-ed25519 nonsense",
                "nonsense",
            ]
        ),
    )
    assert (done["added"], done["replaced"], len(done["skipped"])) == (3, 0, 5)
    assert {(k["host"], k["port"]) for k in client.get("/api/host-keys").json()} == {
        ("web01.example.lan", 22),
        ("192.0.2.10", 22),
        ("127.0.0.1", sshd.port),
    }
    assert sshd.run() == "hello"
    assert _import(client, f"{sshd.name} {key}")["unchanged"] == 1
    sshd.start("ssh-ed25519")
    again = _import(client, f"{sshd.name} {sshd.public}")
    assert (again["added"], again["replaced"]) == (1, 1)
    assert sshd.run() == "hello"


def test_import_and_delete_on_the_page(client: TestClient) -> None:
    c = client
    key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    token = csrf_from(c, "/settings/host-keys")
    files = {"file": ("known_hosts", f"t1.example.lan {key}")}
    page = c.post("/settings/host-keys/import", data={"csrf": token}, files=files).text
    assert "Imported 1 host key(s)." in page and "t1.example.lan" in page
    assert "Skipped line 1" in _post(c, "/settings/host-keys/import", known_hosts="junk").text
    assert "Paste host keys" in _post(c, "/settings/host-keys/import").text
    key_id = c.get("/api/host-keys").json()[0]["id"]
    assert "Host key deleted." in _post(c, f"/settings/host-keys/{key_id}/delete").text
    assert c.get("/api/host-keys").json() == []
    assert c.delete(f"/api/host-keys/{key_id}").status_code == 404


def test_trust_refuses_bad_input(client: TestClient, sshd: Sshd) -> None:
    c = client
    assert c.put("/api/targets/box/host-keys", json={"keys": ["junk"]}).status_code == 422
    assert c.put("/api/targets/box/host-keys", json={"keys": []}).status_code == 422
    # The address was changed after the key was shown.
    r = _post(c, "/targets/box/host-keys/trust", key=sshd.public, address="192.0.2.99")
    assert "address has changed" in r.text
    assert c.get("/api/host-keys").json() == []
    sshd.stop()
    assert c.post("/api/targets/box/host-keys/scan").status_code == 502
    assert "Cannot connect to" in _post(c, "/targets/box/host-keys/scan").text


def test_readers_can_look_but_not_change(reader_client: TestClient) -> None:
    c = reader_client
    assert "Import" not in c.get("/settings/host-keys").text
    assert "Fetch host key" not in c.get("/targets/t1/host-keys").text
    for path in (
        "/settings/host-keys/import",
        "/settings/host-keys/1/delete",
        "/targets/t1/host-keys/scan",
        "/targets/t1/host-keys/trust",
        "/api/host-keys/import",
        "/api/targets/t1/host-keys/scan",
    ):
        assert c.post(path).status_code == 403
    assert c.put("/api/targets/t1/host-keys", json={"keys": []}).status_code == 403
