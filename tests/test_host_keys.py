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

from conftest import csrf_from, drawer_get, drawer_post
from majakka.config import Settings
from majakka.core.host_keys import HostKeyError

PASSWORD = "host-password"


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
    assert client.post("/api/hosts", json=_host(server)).status_code == 201
    yield server
    server.stop()


def _host(sshd: Sshd, **settings: Any) -> dict[str, Any]:
    return {
        "id": "box",
        "name": "box",
        "address": "127.0.0.1",
        "os_type": "linux",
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
    return drawer_post(c, path, {**data, "csrf": csrf_from(c, "/hosts/new")})


def _accept(c: TestClient, page: str) -> Any:
    keys = re.findall(r'name="key" value="([^"]+)"', page)
    address = re.search(r'name="address" value="([^"]+)"', page)
    assert keys and address
    return _post(c, "/hosts/box/host-keys/trust", key=keys, address=address[1])


def _import(c: TestClient, text: str) -> dict[str, Any]:
    r = c.post("/api/host-keys/import", json={"known_hosts": text})
    assert r.status_code == 200
    return r.json()  # type: ignore[no-any-return]


def _key_cell(c: TestClient) -> str:
    """The host key of "box" on the Hosts page."""
    page = c.get("/hosts").text
    cell = page[page.index('href="/hosts/box/host-keys"') :]
    return cell[: cell.index("</td>")]


def test_accept_a_key_and_later_a_changed_one(client: TestClient, sshd: Sshd) -> None:
    c = client
    with pytest.raises(HostKeyError, match="No host key is trusted"):
        sshd.run()
    assert "No host key is trusted yet." in _key_cell(c)
    page = _post(c, "/hosts/box/host-keys/scan").text
    assert sshd.key.get_fingerprint() in page and "has changed" not in page
    assert c.get("/api/host-keys").json() == []  # looking does not trust
    assert "is trusted." in _accept(c, page).text
    assert sshd.run() == "hello"
    assert "already trusted" in _post(c, "/hosts/box/host-keys/scan").text

    old = sshd.key.get_fingerprint()
    sshd.start("ssh-ed25519")
    with pytest.raises(HostKeyError, match="not the trusted one"):
        sshd.run()
    assert 'class="dot bad"' in _key_cell(c) and "not the trusted one" in _key_cell(c)
    page = _post(c, "/hosts/box/host-keys/scan").text
    assert "The host key has changed." in page
    _accept(c, page)
    assert 'class="dot ok"' in _key_cell(c)
    assert sshd.run() == "hello"
    assert [k["fingerprint"] for k in c.get("/api/host-keys").json()] == [
        sshd.key.get_fingerprint()
    ]
    entry = c.get("/api/audit", params={"area": "hostkey"}).json()["entries"][0]
    assert entry["subject"] == sshd.name and entry["detail"]["replaced"] == [old]


def test_a_key_of_another_type_counts_as_changed(client: TestClient, sshd: Sshd) -> None:
    _import(client, f"{sshd.name} {sshd.public}")
    sshd.start("ecdsa-sha2-nistp256")
    with pytest.raises(HostKeyError, match="did not offer the trusted host key"):
        sshd.run()
    assert "The host key has changed." in _post(client, "/hosts/box/host-keys/scan").text


def test_checking_can_be_turned_off_per_host(client: TestClient, sshd: Sshd) -> None:
    c = client
    c.put("/api/hosts/box", json=_host(sshd, skip_host_key_check=True))
    assert sshd.run() == "hello"
    assert ">off<" in _key_cell(c)
    assert "sends it the password" in drawer_get(c, "/hosts/box/host-keys").text
    entry = c.get("/api/audit", params={"category": "host"}).json()["entries"][0]
    assert entry["detail"]["host_key_checking"] == "off"
    # The form shows it. A form without the field turns checking on again.
    assert re.search(
        r'name="linux.skip_host_key_check" checked', drawer_get(c, "/hosts/box/edit").text
    )
    form = {"name": "box", "os_type": "linux", "address": "127.0.0.1", "ping": "no"}
    form |= {"linux.port": str(sshd.port), "linux.username": "majakka", "linux.auth": "password"}
    page = _post(c, "/hosts/box/edit", **form)
    assert str(page.url).endswith("/hosts/box/host-keys")  # no key yet: accept it next
    assert c.get("/api/hosts/box").json()["connection"]["verify_host_key"] is True


def test_known_hosts_file_and_precedence(
    client: TestClient, sshd: Sshd, settings: Settings
) -> None:
    file = settings.ssh_known_hosts
    file.write_text(f"{sshd.name} {sshd.public}\n", encoding="utf-8")  # no restart needed
    assert sshd.run() == "hello"
    assert (
        "From the <code>known_hosts</code> file" in drawer_get(client, "/hosts/box/host-keys").text
    )
    # A stored key is used instead of the file's.
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    assert client.put("/api/hosts/box/host-keys", json={"keys": [other]}).status_code == 204
    with pytest.raises(HostKeyError, match="not the trusted one"):
        sshd.run()
    # A key the file revokes is refused even if it is stored.
    client.put("/api/hosts/box/host-keys", json={"keys": [sshd.public]})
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


def _add_form(sshd: Sshd, name: str) -> dict[str, str]:
    return {
        "name": name,
        "os_type": "linux",
        "address": "127.0.0.1",
        "ping": "no",
        "linux.port": str(sshd.port),
        "linux.username": "majakka",
        "linux.auth": "password",
        "linux.password": "secret:box_password",
    }


def test_adding_a_host_asks_to_confirm_its_key(client: TestClient, sshd: Sshd) -> None:
    c = client
    assert c.delete("/api/hosts/box").status_code == 204
    page = _post(c, "/hosts/new", **_add_form(sshd, "box"))
    assert str(page.url).endswith("/hosts/box/host-keys")
    assert sshd.key.get_fingerprint() in page.text and "Trust these keys" in page.text
    assert c.get("/api/host-keys").json() == []  # only fetched
    # Opening the page again does not connect again.
    assert "Trust these keys" not in drawer_get(c, "/hosts/box/host-keys").text
    assert "is trusted." in _accept(c, page.text).text
    assert sshd.run() == "hello"
    assert sshd.key.get_fingerprint() in drawer_get(c, "/hosts/box/edit").text

    # Deleted with the host, so that adding it again asks again.
    _post(c, "/hosts/box/delete")
    assert c.get("/api/host-keys").json() == []
    entry = c.get("/api/audit", params={"area": "hostkey"}).json()["entries"][0]
    assert (entry["action"], entry["subject"]) == ("hostkey.delete", sshd.name)
    assert "Trust these keys" in _post(c, "/hosts/new", **_add_form(sshd, "box")).text


def test_a_host_out_of_reach_is_still_added(client: TestClient, sshd: Sshd) -> None:
    form = {**_add_form(sshd, "far"), "address": "192.0.2.50"}
    page = _post(client, "/hosts/new", **form).text
    assert "Cannot connect to" in page and "Fetch host key" in page
    assert client.get("/api/hosts/far").status_code == 200


def test_keys_go_when_no_host_has_the_address(client: TestClient, sshd: Sshd) -> None:
    c = client
    assert c.post("/api/hosts", json={**_host(sshd), "id": "twin"}).status_code == 201
    _import(c, f"{sshd.name} {sshd.public}\nother.example.lan {sshd.public}")
    assert c.delete("/api/hosts/twin").status_code == 204
    assert sshd.run() == "hello"  # box still uses it
    moved = {**_host(sshd), "address": "192.0.2.50"}
    assert c.put("/api/hosts/box", json=moved).status_code == 200
    assert [k["host"] for k in c.get("/api/host-keys").json()] == ["other.example.lan"]


def test_import_and_delete_on_the_page(client: TestClient) -> None:
    c = client
    key = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().strip()
    page = "/hosts/t1/host-keys"
    files = {"file": ("known_hosts", f"192.0.2.1 {key}\n192.0.2.2 {key}")}
    token = csrf_from(c, page)
    text = c.post(f"{page}/import", data={"csrf": token}, files=files).text
    assert "Imported 1 host key(s)." in text and "line 3: not for 192.0.2.1" in text
    assert "Skipped line 1" in _post(c, f"{page}/import", known_hosts="junk").text
    assert "Paste host keys" in _post(c, f"{page}/import").text
    _import(c, f"192.0.2.2 {key}")
    ids = {k["host"]: k["id"] for k in c.get("/api/host-keys").json()}
    assert "no such host key" in _post(c, f"{page}/{ids['192.0.2.2']}/delete").text
    assert "Host key deleted." in _post(c, f"{page}/{ids['192.0.2.1']}/delete").text
    assert [k["host"] for k in c.get("/api/host-keys").json()] == ["192.0.2.2"]
    assert c.get("/settings/host-keys").status_code == 404


def test_trust_refuses_bad_input(client: TestClient, sshd: Sshd) -> None:
    c = client
    assert c.put("/api/hosts/box/host-keys", json={"keys": ["junk"]}).status_code == 422
    assert c.put("/api/hosts/box/host-keys", json={"keys": []}).status_code == 422
    # The address was changed after the key was shown.
    r = _post(c, "/hosts/box/host-keys/trust", key=sshd.public, address="192.0.2.99")
    assert "address has changed" in r.text
    assert c.get("/api/host-keys").json() == []
    sshd.stop()
    assert c.post("/api/hosts/box/host-keys/scan").status_code == 502
    assert "Cannot connect to" in _post(c, "/hosts/box/host-keys/scan").text


def test_readers_can_look_but_not_change(reader_client: TestClient) -> None:
    c = reader_client
    page = drawer_get(c, "/hosts/t1/host-keys").text
    assert "Import" not in page and "Fetch host key" not in page
    for path in (
        "/hosts/t1/host-keys/import",
        "/hosts/t1/host-keys/1/delete",
        "/hosts/t1/host-keys/scan",
        "/hosts/t1/host-keys/trust",
        "/api/host-keys/import",
        "/api/hosts/t1/host-keys/scan",
    ):
        assert c.post(path).status_code == 403
    assert c.put("/api/hosts/t1/host-keys", json={"keys": []}).status_code == 403
