"""Creating a service account, against a pretend SSH server and a fake WinRM.

test_bootstrap_real.py runs the scripts on real machines.
"""

from __future__ import annotations

import re
import shlex
import socket
import ssl
import string
from collections.abc import Iterator
from typing import Any

import asyncssh
import pytest
import requests
from fastapi.testclient import TestClient
from urllib3.exceptions import MaxRetryError, NewConnectionError

from conftest import csrf_from, drawer_get, drawer_post
from majakka.config import Settings
from majakka.core import bootstrap
from majakka.core.access import READ_FACTS
from majakka.core.models import Connection, Host
from majakka.core.runtime import Runtime
from majakka.core.transport import CommandResult, Login, LoginRefusedError, winrm
from majakka.core.transport.winrm import WinRMTransport

ADMIN = "boss"
ADMIN_PASSWORD = "temporary-admin-password"


class Machine:
    """Accepts the administrator, and the new account once the script has run."""

    def __init__(self) -> None:
        self.script = self.stdin = self.new_password = ""
        self.public_key = ""
        self.commands: list[str] = []
        self.error = ""  # what the script answers instead of success
        self.sudo_works = True

    async def handle(self, process: asyncssh.SSHServerProcess[str]) -> None:
        user = process.get_extra_info("username")
        command = process.command or ""
        self.commands.append(command)
        out, status = "", 0
        if command == "id -u":
            out = "1000"
        elif "sudo -k -S" in command:
            first = (await process.stdin.readline()).rstrip("\n")
            inner = shlex.split(command)[-1]
            if user == ADMIN:
                assert first == ADMIN_PASSWORD
                self.script, self.stdin = inner, await process.stdin.read()
                if self.error:
                    process.stderr.write(f"noise\nmajakka: {self.error}\n")
                    status = 3
                else:
                    self.public_key = re.search(r"public_key='([^']+)'", inner)[1]  # type: ignore[index]
                    self.new_password = self.stdin.strip().removeprefix("majakka-password:")
                    out = "majakka-done"
            else:
                assert first == self.new_password
                out, status = ("0", 0) if self.sudo_works else ("", 1)
        process.stdout.write(out)
        process.exit(status)


class Auth(asyncssh.SSHServer):
    def __init__(self, machine: Machine) -> None:
        self.machine = machine

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return (username, password) == (ADMIN, ADMIN_PASSWORD)

    def public_key_auth_supported(self) -> bool:
        return True

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        if not self.machine.public_key or username == ADMIN:
            return False
        return key == asyncssh.import_public_key(self.machine.public_key)


@pytest.fixture
def machine(client: TestClient) -> Iterator[Machine]:
    """A running server, and a saved Linux host "box" without credentials."""
    found = Machine()
    key = asyncssh.generate_private_key("ssh-ed25519")

    async def listen() -> Any:
        return await asyncssh.listen(
            "127.0.0.1",
            0,
            server_factory=lambda: Auth(found),
            server_host_keys=[key],
            process_factory=found.handle,
        )

    server = client.portal.call(listen)  # type: ignore[union-attr]
    body = {
        "name": "box",
        "address": "127.0.0.1",
        "os_type": "linux",
        "ping": False,
        "credentials_later": True,
        "settings": {"port": server.get_port()},
    }
    r = client.post("/api/hosts", json=body)
    assert r.status_code == 201 and r.json()["needs_credentials"] is True
    found.public_host_key = key.export_public_key().decode()  # type: ignore[attr-defined]
    yield found

    async def close() -> None:
        server.close()
        await server.wait_closed()

    client.portal.call(close)  # type: ignore[union-attr]


def _runtime(c: TestClient) -> Runtime:
    return c.app.state.runtime  # type: ignore[attr-defined, no-any-return]


def _trust(c: TestClient, machine: Machine) -> None:
    body = {"keys": [machine.public_host_key]}  # type: ignore[attr-defined]
    assert c.put("/api/hosts/box/host-keys", json=body).status_code == 204


def _request(**change: Any) -> dict[str, Any]:
    login = {"admin_username": ADMIN, "admin_password": ADMIN_PASSWORD}
    return {"account": "majakka", "administrator": True, **login, **change}


def _post(c: TestClient, path: str, data: dict[str, str]) -> Any:
    return drawer_post(c, path, {**data, "csrf": csrf_from(c, "/hosts/new")})


def _last_activity(c: TestClient) -> dict[str, Any]:
    entries = c.get("/api/activity", params={"area": "host"}).json()["entries"]
    return entries[0]  # type: ignore[no-any-return]


def _files_with(settings: Settings, text: str) -> list[str]:
    files = (f for f in settings.data_dir.rglob("*") if f.is_file())
    return [f.name for f in files if text.encode() in f.read_bytes()]


def test_creates_and_saves_an_account(
    client: TestClient, machine: Machine, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    c, rt = client, _runtime(client)
    _trust(c, machine)
    r = c.post("/api/hosts/box/bootstrap", json=_request())
    assert r.status_code == 200, r.text
    made = r.json()
    assert (made["needs_credentials"], made["settings"]["username"]) == (False, "majakka")
    assert set(made["secret_refs"]) == {"ssh_key", "account_password"}

    # What was saved is what the machine got, and it works for plugins.
    password = rt.secrets.get(made["secret_refs"]["account_password"]).reveal()
    assert password == machine.new_password
    host = rt.inventory.get("box")
    assert host is not None

    async def as_plugin() -> str:
        async with await rt.transports.open(host) as t:
            return (await t.run("id -u", sudo=True)).stdout

    assert made["access_status"]["state"] == made["sudo_status"]["state"] == "working"
    assert c.portal.call(as_plugin) == "0"  # type: ignore[union-attr]
    assert "admin=1" in machine.script and "take_over=''" in machine.script
    assert "install_sudo=''" in machine.script  # only if that was allowed

    # Neither secret is on a command line, in a file or in the log.
    everything = (
        r.text + c.get("/api/audit").text + c.get("/api/activity").text + capsys.readouterr().out
    )
    for secret in (ADMIN_PASSWORD, password):
        assert not any(secret in command for command in machine.commands)
        assert _files_with(settings, secret) == []
        assert secret not in everything
    entry = _last_activity(c)
    assert (entry["action"], entry["host_id"]) == ("host.create_account", "box")
    assert entry["detail"] == {"account": "majakka", "administrator": True}


def test_host_key_comes_first(client: TestClient, machine: Machine) -> None:
    c = client
    # Also if the host itself does not check host keys.
    off = {
        "port": c.get("/api/hosts/box").json()["settings"]["port"],
        "skip_host_key_check": True,
    }
    body = {
        "name": "box",
        "address": "127.0.0.1",
        "os_type": "linux",
        "ping": False,
        "settings": off,
    }
    assert c.put("/api/hosts/box", json={**body, "credentials_later": True}).status_code == 200
    r = c.post("/api/hosts/box/bootstrap", json=_request())
    assert r.status_code == 422 and "host key first" in r.text
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    c.put("/api/hosts/box/host-keys", json={"keys": [other]})
    r = c.post("/api/hosts/box/bootstrap", json=_request())
    assert r.status_code == 422 and "not the trusted one" in r.text
    assert machine.commands == []


def test_web_flow(client: TestClient, machine: Machine) -> None:
    c = client
    assert "create its account" in c.get("/hosts").text
    page = drawer_get(c, "/hosts/box/bootstrap").text
    assert "accept the host key of box" in page and "admin_password" not in page
    port = str(c.get("/api/hosts/box").json()["settings"]["port"])
    form = {"name": "box", "address": "127.0.0.1", "os_type": "linux", "ping": "no"}
    form |= {"linux.port": port, "linux.credentials": "later"}
    page = _post(c, "/hosts/box/edit", form)
    assert str(page.url).endswith("/hosts/box/host-keys")
    _trust(c, machine)
    page = _post(c, "/hosts/box/edit", form)
    assert str(page.url).endswith("/hosts/box/bootstrap")
    assert re.search(r'name="administrator"\s+checked', page.text)  # the default for Linux

    data = {"account": "majakka", "admin_username": ADMIN, "admin_password": "wrong-password"}
    r = _post(c, "/hosts/box/bootstrap", data)
    assert r.status_code == 400 and "refused the administrator" in r.text
    assert not re.search(r'name="administrator"\s+checked', r.text)  # as it was sent
    assert f'value="{ADMIN}"' in r.text and "wrong-password" not in r.text
    assert _last_activity(c)["outcome"] == "failure"
    r = _post(c, "/hosts/box/bootstrap", {**data, "admin_password": ADMIN_PASSWORD})
    assert "created the account majakka on box without sudo" in r.text
    assert "admin=''" in machine.script  # not ticked
    assert "create its account" not in c.get("/hosts").text


def test_failures_save_nothing(client: TestClient, machine: Machine) -> None:
    c = client
    _trust(c, machine)
    machine.error = "There is already an account majakka."
    r = c.post("/api/hosts/box/bootstrap", json=_request())
    assert "already an account" in r.text and "noise" not in r.text
    machine.error, machine.sudo_works = "", False
    r = c.post("/api/hosts/box/bootstrap", json=_request())
    assert r.status_code == 422 and "does not get administrator access" in r.text
    assert c.get("/api/hosts/box").json()["needs_credentials"] is True


def test_host_without_credentials_is_not_contacted(client: TestClient, machine: Machine) -> None:
    rt = _runtime(client)
    with pytest.raises(LoginRefusedError, match="no credentials yet"):
        client.portal.call(rt.transports.open, rt.inventory.get("box"))  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "change",
    [
        {"account": "Bad Name"},
        {"account": "x; reboot"},
        {"account": "a" * 33},
        {"account": ADMIN},
        {"admin_username": ""},
        {"admin_username": "-oProxyCommand=x"},
        {"admin_password": ""},
        {"admin_password": "two\nlines"},
        {"admin_ssh_key": "nonsense"},
    ],
)
def test_bad_input_is_refused(client: TestClient, machine: Machine, change: dict[str, Any]) -> None:
    _trust(client, machine)
    assert client.post("/api/hosts/box/bootstrap", json=_request(**change)).status_code == 422
    assert machine.commands == []


def test_windows(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    c, rt = client, _runtime(client)
    logins: list[Login] = []
    sent: dict[str, Any] = {}

    class FakeWinRM(WinRMTransport):
        def __init__(self) -> None:
            pass

        async def run_script(
            self, script: str, parameters: Any = None, secrets: Any = None, *, timeout: float = 300
        ) -> CommandResult:
            if secrets:
                assert secrets["Password"] not in script
                sent.update(parameters, **secrets)
                return CommandResult(0, "majakka-done:SRV01", "")
            return CommandResult(0, "True", "")

        async def close(self) -> None:
            pass

    async def connect(host: Any, login: Login) -> FakeWinRM:
        logins.append(login)
        return FakeWinRM()

    monkeypatch.setattr(WinRMTransport, "connect", connect)
    form = {"name": "srv01", "address": "192.0.2.20", "os_type": "windows", "ping": "no"}
    page = _post(c, "/hosts/new", {**form, "windows.credentials": "later"})
    assert str(page.url).endswith("/hosts/srv01/bootstrap") and "admin_ssh_key" not in page.text
    assert not re.search(r'name="administrator"\s+checked', page.text)
    r = c.post("/api/hosts/srv01/bootstrap", json=_request(account="a" * 21))
    assert r.status_code == 422  # Windows allows 20
    made = c.post("/api/hosts/srv01/bootstrap", json=_request()).json()
    assert made["settings"] == {"username": "SRV01\\majakka", "protocol": "http"}
    assert sent["Administrator"] is True and sent["TakeOver"] is False
    assert made["sudo_status"]["state"] == "working"  # an administrator
    # To create it, to check it, and to read the uptime and OS.
    assert [x.username for x in logins] == [ADMIN, "SRV01\\majakka", "SRV01\\majakka"]
    assert rt.secrets.get(made["secret_refs"]["password"]).reveal() == sent["Password"]


class Domain:
    """Windows machines in the domain example.lan, with the account EXAMPLE\\svc."""

    PASSWORD = "Domain-pass-1"

    def __init__(self) -> None:
        self.password = self.PASSWORD  # as it is in the domain now
        self.off: set[str] = set()  # addresses that do not answer
        self.steps: list[tuple[str, str]] = []  # with the address of the machine
        self.logins: list[tuple[str, str]] = []
        self.remote: set[str] = set()  # addresses where the account may sign in
        self.admin: set[str] = set()
        self.error = ""

    async def connect(self, host: Any, login: Login) -> WinRMTransport:
        domain, address = self, host.connection.address
        self.logins.append((address, login.username))
        if address in self.off:
            raise ConnectionError("no answer")
        is_admin = (login.username, login.password) == (ADMIN, ADMIN_PASSWORD)
        is_account = login.username.lower() in ("example\\svc", "svc@example.lan")
        if not is_admin and not (
            is_account and login.password == self.password and address in self.remote
        ):
            raise LoginRefusedError("refused")

        class Session(WinRMTransport):
            def __init__(self) -> None: ...

            async def close(self) -> None: ...

            async def run_script(
                self, script: str, parameters: Any = None, secrets: Any = None, **_: Any
            ) -> CommandResult:
                if script == bootstrap.WINDOWS_CHECK:
                    return CommandResult(0, str(is_admin or address in domain.admin), "")
                if script == READ_FACTS["winrm"]:
                    text = "90000\nDOMAIN='Example.lan'\nACCOUNT='EXAMPLE\\svc'\n"
                    return CommandResult(0, text, "")
                assert is_admin and script == bootstrap.WINDOWS_DOMAIN_SCRIPT and not secrets
                assert domain.PASSWORD not in str(parameters)
                if domain.error:
                    return CommandResult(0, f"majakka: {domain.error}", "")
                step = parameters["Step"]
                domain.steps.append((address, step))
                group = domain.admin if step == "administrator" else domain.remote
                new = address not in group
                (group.discard if step == "undo" else group.add)(address)
                return CommandResult(0, f"majakka-done:{'yes' if new else 'no'}:EXAMPLE\\svc", "")

        return Session()


@pytest.fixture
def domain(monkeypatch: pytest.MonkeyPatch) -> Domain:
    found = Domain()
    monkeypatch.setattr(WinRMTransport, "connect", found.connect)
    return found


def _windows(c: TestClient, name: str, address: str) -> None:
    body = {"name": name, "address": address, "os_type": "windows", "ping": False}
    assert c.post("/api/hosts", json={**body, "credentials_later": True}).status_code == 201


def _use(c: TestClient, name: str, **change: Any) -> Any:
    body = {"kind": "domain", "domain_username": "svc@example.lan", "administrator": True}
    body |= {"domain_password": Domain.PASSWORD, "admin_username": ADMIN}
    return c.post(
        f"/api/hosts/{name}/bootstrap", json={**body, "admin_password": ADMIN_PASSWORD, **change}
    )


def test_a_domain_account(client: TestClient, domain: Domain) -> None:
    c, rt = client, _runtime(client)
    one = "one.example.lan"
    _windows(c, "one", one)
    page = drawer_get(c, "/hosts/one/bootstrap").text
    assert "Use a domain account" in page and 'name="same_as"' not in page

    # It is only an administrator after it has signed in, and gets no access if that fails.
    r = _use(c, "one", domain_password="wrong")
    assert r.status_code == 422 and "refused the login of EXAMPLE\\\\svc" in r.text
    assert domain.steps == [(one, "remote"), (one, "undo")] and not domain.remote
    domain.error = "This machine is not in a domain."
    assert "not in a domain" in _use(c, "one").text
    domain.error = ""
    assert c.get("/api/hosts/one").json()["needs_credentials"] is True
    domain.steps.clear()

    made = _use(c, "one")
    assert made.status_code == 200, made.text
    assert made.json()["settings"]["username"] == "EXAMPLE\\svc"
    assert domain.steps == [(one, "remote"), (one, "administrator")]
    assert made.json()["sudo_status"]["state"] == "working"
    detail = _last_activity(c)["detail"]
    assert detail == {"account": "svc@example.lan", "administrator": True, "domain_account": True}

    # The next host in that domain gets it offered.
    _windows(c, "two", "two.example.lan")
    page = drawer_get(c, "/hosts/two/bootstrap").text
    assert re.search(r'value="domain" checked', page) and Domain.PASSWORD not in page
    assert '<option value="one" selected>EXAMPLE\\svc (example.lan, on 1 host)</option>' in page
    form = {"kind": "domain", "same_as": "one", "administrator": "on"}
    form |= {"admin_username": ADMIN, "admin_password": ADMIN_PASSWORD}
    page = _post(c, "/hosts/two/bootstrap", form)
    assert str(page.url).endswith("/hosts") and "two with EXAMPLE\\svc now" in page.text
    refs = c.get("/api/hosts/two").json()["secret_refs"]
    assert refs == {"password": "host.two.password"}  # its own
    assert rt.secrets.get(refs["password"]).reveal() == Domain.PASSWORD


def test_one_new_password_for_all_hosts(client: TestClient, domain: Domain) -> None:
    c, rt = client, _runtime(client)
    page = "/settings/domain-accounts"
    assert "No host uses a domain account yet" in c.get(page).text
    names = ["one", "three", "two"]
    for name in names:
        _windows(c, name, f"{name}.example.lan")
        assert _use(c, name).status_code == 200
    account = {"name": "EXAMPLE\\svc", "domain": "example.lan", "hosts": names}
    assert c.get("/api/domain-accounts").json() == [account]
    assert "used on 3 hosts" in drawer_get(c, "/hosts/one/edit").text

    def saved() -> set[str]:
        return {rt.secrets.get(f"host.{name}.password").reveal() for name in names}

    def change(password: str) -> str:
        form = {"account": "EXAMPLE\\svc", "password": password}
        r = _post(c, page, form)
        assert password not in r.text
        return r.text  # type: ignore[no-any-return]

    # Refused: only one try, so that the account is not locked.
    domain.password = "Domain-pass-2"
    domain.logins.clear()
    assert "refused the new password" in change("wrong-one") and saved() == {Domain.PASSWORD}
    assert len(domain.logins) == 1
    domain.off = {f"{name}.example.lan" for name in names}
    assert "none of the hosts" in change("Domain-pass-2") and saved() == {Domain.PASSWORD}

    # One that is off gets it too, and is not forgotten.
    domain.off = {"one.example.lan"}
    text = change("Domain-pass-2")
    assert "accepted the new password of EXAMPLE\\svc. Saved it for 3 hosts." in text
    assert saved() == {"Domain-pass-2"}
    assert sorted(c.get("/api/domain-accounts").json()[0]["hosts"]) == names
    entries = c.get("/api/audit", params={"area": "host"}).json()["entries"][:3]
    assert {e["subject"] for e in entries} == set(names)
    assert all(e["detail"] == {"changed_settings": ["password"]} for e in entries)


def test_adding_a_host_with_a_saved_domain_account(client: TestClient, domain: Domain) -> None:
    c, rt = client, _runtime(client)
    assert "windows.same_as" not in drawer_get(c, "/hosts/new").text  # there is none yet
    _windows(c, "one", "one.example.lan")
    assert _use(c, "one").status_code == 200
    page = drawer_get(c, "/hosts/new").text
    assert (
        '<option value="one" data-domain="example.lan" >EXAMPLE\\svc (example.lan)</option>' in page
    )
    assert "linux.same_as" not in page and Domain.PASSWORD not in page

    def add(name: str, **more: str) -> Any:
        form = {"name": name, "address": f"{name}.example.lan", "os_type": "windows", "ping": "no"}
        form |= {"windows.credentials": "now", "windows.protocol": "http", "windows.same_as": "one"}
        return _post(c, "/hosts/new", {**form, **more})

    domain.remote.add("two.example.lan")
    page = add("two")
    assert str(page.url).endswith("/hosts") and "cannot sign in" not in page.text
    two = c.get("/api/hosts/two").json()
    assert two["settings"]["username"] == "EXAMPLE\\svc"
    assert two["access_status"]["state"] == "working"
    assert rt.secrets.get(two["secret_refs"]["password"]).reveal() == Domain.PASSWORD
    assert c.get("/api/domain-accounts").json()[0]["hosts"] == ["one", "two"]

    assert "cannot sign in on three yet" in add("three").text  # it has no access there
    page = add("four", **{"windows.same_as": "nope"})
    assert page.status_code == 400 and "choose one from the list" in page.text
    page = add("", address="x.example.lan")  # the choice stays after another mistake
    assert (
        page.status_code == 400
        and '<option value="one" data-domain="example.lan" selected>' in page.text
    )
    assert Domain.PASSWORD not in page.text
    assert add("five", **{"windows.credentials": "later"}).url.path == "/hosts/five/bootstrap"


def test_who_may_change_domain_passwords(reader_client: TestClient) -> None:
    assert reader_client.get("/settings/domain-accounts").status_code == 403
    body = {"account": "EXAMPLE\\svc", "password": "x"}
    assert reader_client.post("/api/domain-accounts/password", json=body).status_code == 403


@pytest.mark.parametrize(
    ("account", "password"),
    [("EXAMPLE\\other", "x"), ("EXAMPLE\\svc", ""), ("EXAMPLE\\svc", "secret:name")],
)
def test_bad_password_changes(
    client: TestClient, domain: Domain, account: str, password: str
) -> None:
    _windows(client, "one", "one.example.lan")
    assert _use(client, "one").status_code == 200
    domain.logins.clear()
    body = {"account": account, "password": password}
    assert client.post("/api/domain-accounts/password", json=body).status_code == 422
    assert domain.logins == []


def test_where_domain_accounts_are_offered(client: TestClient, domain: Domain) -> None:
    c = client
    _windows(c, "one", "one.example.lan")
    assert _use(c, "one").status_code == 200

    def offered(name: str, address: str) -> tuple[bool, bool]:
        _windows(c, name, address)
        page = drawer_get(c, f"/hosts/{name}/bootstrap").text
        return '<option value="one"' in page, bool(re.search(r'value="domain" checked', page))

    assert offered("same", "same.example.lan") == (True, True)
    assert offered("ip", "192.0.2.30") == offered("short", "short") == (True, False)
    assert offered("other", "other.example.com") == (False, False)
    assert offered("alike", "a.notexample.lan") == (False, False)
    assert "choose one from the list" in _use(c, "other", same_as="one").text
    assert "choose one from the list" in _use(c, "same", same_as="nope").text


def test_a_domain_account_that_has_its_rights(client: TestClient, domain: Domain) -> None:
    """Such as by a Group Policy: no administrator needed."""
    c = client
    _windows(c, "one", "one.example.lan")
    none = {"admin_username": "", "admin_password": ""}
    assert "enter a temporary administrator too" in _use(c, "one", **none).text
    domain.remote.add("one.example.lan")
    r = _use(c, "one", **none)
    assert r.status_code == 422 and "does not get administrator access" in r.text
    assert _use(c, "one", administrator=False, **none).status_code == 200
    assert domain.steps == [] and ADMIN not in [user for _, user in domain.logins]


@pytest.mark.parametrize(
    "change",
    [
        {"domain_username": "svc"},
        {"domain_username": ""},
        {"domain_username": "EXAMPLE\\"},
        {"domain_username": "EX\\a\\b"},
        {"domain_password": ""},
        {"admin_password": ""},
        {"admin_username": ""},
        {"kind": "other"},
    ],
)
def test_bad_domain_accounts(client: TestClient, domain: Domain, change: dict[str, str]) -> None:
    _windows(client, "one", "one.example.lan")
    assert _use(client, "one", **change).status_code == 422
    assert domain.logins == []


def test_domain_accounts_are_for_windows(client: TestClient, machine: Machine) -> None:
    _trust(client, machine)
    assert "for Windows hosts" in _use(client, "box").text


@pytest.mark.parametrize(
    ("protocol", "shown", "not_shown"),
    [
        ("http", "opens port 5985", "New-SelfSignedCertificate"),
        ("https", "New-SelfSignedCertificate", "opens port 5985"),
    ],
)
def test_windows_without_winrm(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, protocol: str, shown: str, not_shown: str
) -> None:
    """Nothing listens on that port of this machine."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(winrm, "HTTP_PORT", port)
    monkeypatch.setattr(winrm, "HTTPS_PORT", port)
    form = {"name": "srv02", "address": "127.0.0.1", "os_type": "windows"}
    form |= {"ping": "no", "windows.credentials": "later", "windows.protocol": protocol}
    page = _post(client, "/hosts/new", form).text
    assert "Enable-PSRemoting" in page and '<details class="winrm-help">' in page  # closed
    secret = "Not-Shown-1"
    page = _post(
        client,
        "/hosts/srv02/bootstrap",
        {"account": "majakka", "admin_username": "Administrator", "admin_password": secret},
    ).text
    assert f"127.0.0.1 refused the connection on port {port}." in page
    assert f"not set up there for {protocol.upper()}." in page
    assert '<details class="winrm-help" open>' in page and shown in page and not_shown not in page
    assert "HTTPSConnectionPool" not in page and "Max retries" not in page and secret not in page


def test_why_winrm_does_not_connect() -> None:
    host = Host(id="w", name="w", connection=Connection(transport="winrm", address="w.example.lan"))

    def problem(cause: Exception) -> str:
        """As requests and urllib3 wrap it."""
        new = NewConnectionError(None, "x")  # type: ignore[arg-type]
        new.__cause__ = cause
        wrapped = requests.ConnectionError(MaxRetryError(None, "/wsman", new))  # type: ignore[arg-type]
        return winrm._connect_error(host, wrapped).problem

    assert problem(ConnectionRefusedError(111, "Connection refused")) == "refused"
    assert problem(socket.gaierror(-2, "Name or service not known")) == "name"
    assert problem(TimeoutError()) == "timeout"
    assert problem(ssl.SSLCertVerificationError(1, "self-signed certificate")) == "certificate"
    assert problem(OSError(113, "No route to host")) == "other"
    assert winrm._connect_error(host, requests.ConnectTimeout()).problem == "timeout"


def test_generated_passwords() -> None:
    made = {bootstrap.generate_password() for _ in range(50)}
    assert len(made) == 50
    for password in made:
        assert len(password) == 32 and ":" not in password
        for needed in (string.ascii_lowercase, string.ascii_uppercase, string.digits):
            assert set(password) & set(needed)


def test_only_writers_and_only_supported_hosts(reader_client: TestClient) -> None:
    assert reader_client.post("/api/hosts/t1/bootstrap", json=_request()).status_code == 403
    assert drawer_get(reader_client, "/hosts/t1/bootstrap").status_code == 403


def test_hosts_of_a_plugin_are_left_alone(client: TestClient) -> None:
    assert client.post("/api/hosts/t1/bootstrap", json=_request()).status_code == 422
    assert drawer_get(client, "/hosts/t1/bootstrap").status_code == 404
    assert client.post("/api/hosts/nope/bootstrap", json=_request()).status_code == 404
