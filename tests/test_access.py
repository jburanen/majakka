"""Whether Majakka's own login works on each host, as the Hosts page shows it."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, csrf_from, login
from majakka.config import Settings
from majakka.core.access import READ_FACTS, os_name
from majakka.core.bootstrap_scripts import WINDOWS_CHECK
from majakka.core.models import Connection, Host
from majakka.core.ping import PingState, PingStatus
from majakka.core.transport import CommandResult, LoginRefusedError
from majakka.core.transport.ssh import SSHTransport
from majakka.core.transport.winrm import WinRMTransport
from majakka.main import create_app

SETTINGS = {"username": "majakka", "auth": "password", "password": "first-password"}
WEB01 = {
    "name": "web01",
    "address": "192.0.2.10",
    "os_type": "linux",
    "ping": False,
    "settings": SETTINGS,
}


class FakeSSH:
    sudo = CommandResult(0, "0\n", "")
    facts = CommandResult(0, '1051200.55 4000000.10\nNAME="Ubuntu"\nVERSION_ID="24.04"\n', "")

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        if command == READ_FACTS["ssh"]:
            return FakeSSH.facts
        assert (command, sudo) == ("id -u", True)
        return FakeSSH.sudo

    async def close(self) -> None: ...


@pytest.fixture
def answers(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict[str, Exception | None]:
    """Address -> the error when signing in, or None if it works."""
    found: dict[str, Exception | None] = {"192.0.2.1": OSError("No route to host")}

    async def connect(host: Host, login: Any, host_keys: Any) -> FakeSSH:
        if error := found.get(host.connection.address):
            raise error
        return FakeSSH()

    monkeypatch.setattr(SSHTransport, "connect", connect)
    monkeypatch.setattr(FakeSSH, "sudo", FakeSSH.sudo)  # restored after the test
    monkeypatch.setattr(FakeSSH, "facts", FakeSSH.facts)
    assert client.post("/api/hosts", json=WEB01).status_code == 201
    return found


def _access(client: TestClient, host_id: str = "web01") -> dict[str, Any]:
    return client.get(f"/api/hosts/{host_id}").json()["access_status"]  # type: ignore[no-any-return]


def _test(client: TestClient, host_id: str = "web01") -> str:
    data = {"csrf": csrf_from(client, "/hosts")}
    return client.post(f"/hosts/{host_id}/test-access", data=data).text


def test_states_on_the_hosts_page(client: TestClient, answers: dict[str, Any]) -> None:
    assert (_access(client)["state"], _access(client)["message"]) == ("unknown", "Not tested yet.")
    assert not re.findall(r'class="dot (?:ok|bad)"', client.get("/hosts").text)

    page = _test(client)
    assert "sudo works." in page
    assert _access(client, "t1")["message"] == "Not tested yet."  # only the one asked for
    assert "No route to host" in _test(client, "t1")
    assert 'class="dot ok"' in page and 'class="dot bad"' not in page
    assert _access(client)["state"] == "working"
    # Out of reach says nothing about the account.
    assert _access(client, "t1")["state"] == "unknown"
    assert "No route to host" in _access(client, "t1")["message"]

    answers["192.0.2.10"] = LoginRefusedError("192.0.2.10 refused the login of majakka.")
    assert 'class="dot bad"' in _test(client)
    assert _access(client)["state"] == "refused"
    entries = client.get("/api/activity", params={"host": "web01"}).json()["entries"]
    assert [(e["action"], e["outcome"]) for e in entries] == [
        ("host.test_access", "failure"),
        ("host.test_access", "success"),
    ]


def test_a_changed_login_is_untested(client: TestClient, answers: dict[str, Any]) -> None:
    assert client.post("/api/hosts/test-access").json()["web01"]["login"]["state"] == "working"
    renamed = {**WEB01, "name": "web-01", "settings": {**SETTINGS, "password": None}}
    assert client.put("/api/hosts/web01", json=renamed).status_code == 200
    assert _access(client)["state"] == "working"
    # The new password is stored under the same name as the old one.
    changed = {**WEB01, "settings": {**SETTINGS, "password": "second-password"}}
    assert client.put("/api/hosts/web01", json=changed).status_code == 200
    assert _access(client)["state"] == "unknown"


def test_a_late_result_of_the_old_login_is_ignored(
    client: TestClient, answers: dict[str, Any]
) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    host = rt.inventory.get("web01")

    async def change_during_sign_in() -> None:
        report = rt.access.observe(host)
        rt.access.forget("web01")
        report(None)

    client.portal.call(change_during_sign_in)  # type: ignore[union-attr]
    assert rt.access.status(host).state == "unknown"


def test_sudo(client: TestClient, answers: dict[str, Any]) -> None:
    def sudo() -> dict[str, Any]:
        return client.get("/api/hosts/web01").json()["sudo_status"]  # type: ignore[no-any-return]

    assert sudo()["message"] == "Not tested yet."
    _test(client)
    assert sudo()["state"] == "working"
    FakeSSH.sudo = CommandResult(1, "", "noise\nsudo: a password is required\n")
    page = _test(client)
    assert 'class="dot warning"' in page and 'class="dot bad"' not in page
    hints = re.findall(r'class="dot warning"[^>]*', page)
    why = "sudo does not work: sudo: a password is required."
    assert any("can sign in" in hint and why in hint for hint in hints)
    assert sudo()["state"] == "refused" and "a password is required" in sudo()["message"]
    assert _access(client)["state"] == "working"


def test_uptime_and_os(client: TestClient, answers: dict[str, Any], settings: Settings) -> None:
    def facts(c: TestClient) -> Any:
        host = c.get("/api/hosts/web01").json()
        return host["uptime"], host["os"]

    assert facts(client) == (None, None)
    assert "Ubuntu 24.04" not in client.get("/hosts").text
    page = _test(client)
    assert "12d 4h" in page and "Ubuntu 24.04" in page
    read = facts(client)
    assert read[0]["seconds"] == 1051200 and read[1] == "Ubuntu 24.04"
    # What cannot be read does not replace it, and says nothing about the login.
    for bad in (CommandResult(1, "", "no such file"), CommandResult(0, "", "")):
        FakeSSH.facts = bad
        assert client.post("/api/hosts/web01/test-access").json()["login"]["state"] == "working"
        assert facts(client) == read
    FakeSSH.facts = CommandResult(1, "NAME=Alpine\n", "")  # one without the other
    _test(client)
    assert facts(client) == (read[0], "Alpine")
    client.portal.call(client.app.state.runtime.access.stop)  # type: ignore[attr-defined, union-attr]
    with TestClient(create_app(settings)) as restarted:
        login(restarted, "admin", ADMIN_PASSWORD)
        assert facts(restarted) == (read[0], "Alpine")
    changed = {**WEB01, "address": "192.0.2.11"}
    assert client.put("/api/hosts/web01", json=changed).status_code == 200
    assert facts(client) == (None, None)  # could be another machine


def test_plugins_get_what_is_known(client: TestClient, answers: dict[str, Any]) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    tagged = {**WEB01, "tags": ["apt"]}
    assert client.put("/api/hosts/web01", json=tagged).status_code == 200

    def facts() -> dict[str, Any]:
        found = rt.plugins.get("apt").ctx.hosts()
        return next(h.facts for h in found if h.id == "web01")  # type: ignore[no-any-return]

    assert facts() == {}
    _test(client)
    known = facts()
    assert known.pop("up_since") == rt.access.uptime(rt.inventory.get("web01")).since
    assert known == {"os": "Ubuntu 24.04", "login": "working", "sudo": "working"}
    moved = {**tagged, "address": "192.0.2.11", "ping": True}
    assert client.put("/api/hosts/web01", json=moved).status_code == 200
    assert "os" not in facts() and "login" not in facts()  # could be another machine
    up = PingStatus(state=PingState.UP)
    rt.pings._results["web01"] = ("192.0.2.11", up)
    assert facts() == {"ping": "up"}


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ('NAME="Debian GNU/Linux"\nVERSION_ID="12"\n', "Debian 12"),
        ("NAME='Fedora Linux'\nVERSION_ID=41\n", "Fedora Linux 41"),
        ('NAME="Arch Linux"\nID=arch\n', "Arch Linux"),
        ("CAPTION='Microsoft Windows 11 Pro'\nRELEASE='26H2'\n", "Windows 11 26H2"),
        ("CAPTION='Microsoft Windows Server 2025 Standard'\nRELEASE='24H2'", "Server 2025 24H2"),
        ("CAPTION='Microsoft Windows Server 2012 R2 Standard'", "Server 2012 R2"),
        ("NAME='unfinished\n", ""),
        ("", ""),
    ],
)
def test_os_names(text: str, name: str) -> None:
    assert os_name(f"123.45 1.0\n{text}") == name


def test_windows(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeWinRM:
        admin = "True"

        async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> Any:
            assert not sudo
            if command == WINDOWS_CHECK:
                return CommandResult(0, FakeWinRM.admin, "")
            assert command == READ_FACTS["winrm"]
            text = "90000\nCAPTION='Microsoft Windows 11 Pro'\nRELEASE='26H2'"
            return CommandResult(0, text, "")

        async def close(self) -> None: ...

    async def connect(host: Host, login: Any) -> FakeWinRM:
        return FakeWinRM()

    monkeypatch.setattr(WinRMTransport, "connect", connect)
    account = {"username": "majakka", "password": "first-password"}
    pc = {**WEB01, "name": "pc01", "os_type": "windows", "settings": account}
    assert client.post("/api/hosts", json=pc).status_code == 201
    page = _test(client, "pc01")
    assert "is an administrator" in page and "1d 1h" in page and "Windows 11 26H2" in page
    FakeWinRM.admin = "False"
    assert "The account is not an administrator." in _test(client, "pc01")
    host = client.get("/api/hosts/pc01").json()
    assert (host["access_status"]["state"], host["sudo_status"]["state"]) == ("working", "refused")


def test_the_last_known_state_stays(
    client: TestClient, answers: dict[str, Any], settings: Settings
) -> None:
    _test(client)
    tested = _access(client)["checked_at"]
    # The host is off: that does not make the account any worse.
    answers["192.0.2.10"] = OSError("No route to host")
    found = client.post("/api/hosts/test-access").json()["web01"]
    assert (found["login"]["state"], found["sudo"]["state"]) == ("unknown", "unknown")
    now = _access(client)
    assert (now["state"], now["checked_at"]) == ("working", tested)
    assert "No route to host" in now["attempt"]
    assert "Last attempt" in client.get("/hosts").text

    client.portal.call(client.app.state.runtime.access.stop)  # type: ignore[attr-defined, union-attr]
    with TestClient(create_app(settings)) as restarted:
        login(restarted, "admin", ADMIN_PASSWORD)
        host = restarted.get("/api/hosts/web01").json()
        assert host["access_status"] == now
        assert host["sudo_status"]["state"] == "working"
        # A new host with the same id starts over.
        assert restarted.delete("/api/hosts/web01").status_code == 204
        assert restarted.post("/api/hosts", json=WEB01).status_code == 201
        assert _access(restarted)["state"] == "unknown"


def test_sign_ins_of_plugins_count(client: TestClient, answers: dict[str, Any]) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    host = rt.inventory.get("web01")
    client.portal.call(rt.transports.open, host)  # type: ignore[union-attr]
    assert _access(client)["state"] == "working"


def test_hosts_without_a_service_account(client: TestClient) -> None:
    access = client.app.state.runtime.access  # type: ignore[attr-defined]
    nas = Host(id="nas", name="nas", connection=Connection(transport="api", address="192.0.2.9"))
    assert access.status(nas).state == access.sudo_status(nas).state == "not_applicable"
    box = Host(id="w", name="w", connection=Connection(transport="winrm", address="192.0.2.8"))
    assert access.status(box).state == "unknown"
    assert access.sudo_status(box).state == "unknown"
    assert access.host_key_status(box, trusted=False).state == "not_applicable"
    later = {**WEB01, "settings": {}, "credentials_later": True}
    assert client.post("/api/hosts", json=later).status_code == 201
    assert _access(client)["message"] == "There is no service account yet."
    assert "web01" not in client.post("/api/hosts/test-access").json()
    assert client.post("/api/hosts/web01/test-access").status_code == 409
    page = client.get("/hosts").text
    assert "/hosts/web01/test-access" not in page and "/hosts/t1/test-access" in page
    assert "no service account to test" in _test(client)
    assert client.post("/api/hosts/nope/test-access").status_code == 404


def test_readers_see_it_but_cannot_test(reader_client: TestClient) -> None:
    page = reader_client.get("/hosts").text
    assert 'data-column="Login"' in page and "Sudo/Admin" not in page and "test-access" not in page
    assert reader_client.post("/hosts/t1/test-access").status_code == 403
    assert reader_client.post("/api/hosts/t1/test-access").status_code == 403
    assert reader_client.post("/api/hosts/test-access").status_code == 403


def test_plugins_are_shown_by_icon(client: TestClient) -> None:
    page = client.get("/hosts").text
    row = page[page.index('class="plugin-icons"') :]
    row = row[: row.index("</td>")]
    assert 'href="/plugins/apt" title="Apt Packages"' in row
    assert 'aria-label="Apt Packages"' in row and "<path" in row
    assert ">APT" not in row
