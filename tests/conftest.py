from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from ldap3 import MOCK_SYNC, OFFLINE_SLAPD_2_4, Connection, Server

from majakka.config import PluginSettings, Settings
from majakka.core.auth.models import Role
from majakka.core.host_keys import HostKey, HostKeyError, HostKeyService
from majakka.core.refresh_after import RefreshAfter
from majakka.main import create_app

ADMIN_PASSWORD = "correct-horse-battery"
READER_PASSWORD = "read-only-reader-pw"
OPERATOR_PASSWORD = "day-to-day-operator-pw"
_CSRF_RE = re.compile(r'name="csrf" value="([^"]+)"')


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("MAJAKKA_CONFIG_FILE", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("MAJAKKA_SECRET_KEY", "test-master-key-" + "x" * 32)
    monkeypatch.setenv("MAJAKKA_SETUP_TOKEN", "test-setup-token")
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text(
        """
defaults:
  connection: {transport: ssh, username: tester}
hosts:
  - id: t1
    name: t1.example.lan
    connection: {address: 192.0.2.1}
    tags: [apt]
""",
        encoding="utf-8",
    )
    return Settings(
        env="development",
        data_dir=tmp_path,
        secrets_dir=tmp_path / "secrets",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        ssh_known_hosts=tmp_path / "known_hosts",
        plugins=PluginSettings(
            directory=None,
            config={"static_inventory": {"path": str(inventory)}},
        ),
    )


@pytest.fixture(autouse=True)
def no_real_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests send nothing to the network. 192.0.2.10 answers."""

    async def ping(address: str) -> tuple[float | None, str]:
        return (1.23, "") if address == "192.0.2.10" else (None, "No reply")

    monkeypatch.setattr("majakka.core.ping.ping", ping)


@pytest.fixture(autouse=True)
def no_real_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fetch(product: str) -> list[object]:
        return []

    monkeypatch.setattr("majakka.core.os_releases.fetch", fetch)


@pytest.fixture(autouse=True)
def no_real_docs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fetch(address: str) -> str:
        return ""

    monkeypatch.setattr("majakka.core.doc_site.fetch", fetch)


@pytest.fixture(autouse=True)
def no_real_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, set[str]]:
    """The addresses that linked items and hosts have in DNS, by name: none, until a test adds
    some."""
    names: dict[str, set[str]] = {}

    async def resolve(name: str) -> frozenset[str]:
        return frozenset(names.get(name, ()))

    monkeypatch.setattr("majakka.core.lookups.resolve", resolve)
    return names


@pytest.fixture(autouse=True)
def scan_only_this_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Adding a host fetches its key. Tests only do that from their own servers."""
    real = HostKeyService._scan

    async def scan(host: str, port: int) -> list[HostKey]:
        if host != "127.0.0.1":
            raise HostKeyError(f"Cannot connect to {host}: not in tests")
        return await real(host, port)

    monkeypatch.setattr(HostKeyService, "_scan", staticmethod(scan))


@pytest.fixture(autouse=True)
def no_refresh_after_jobs(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Jobs that change a host start others that read it. Only the tests of that want them."""
    if not {"refreshes", "real_refreshes"} & set(request.fixturenames):
        monkeypatch.setattr(RefreshAfter, "changed", lambda *_: None)


def csrf_from(client: TestClient, path: str) -> str:
    html = client.get(path).text
    match = _CSRF_RE.search(html)
    assert match, f"no csrf token on {path}"
    return match.group(1)


IN_DRAWER = {"X-Majakka-Drawer": "1"}


def drawer_get(client: TestClient, path: str) -> Response:
    """The contents of a drawer, as static/drawer.js asks for them."""
    return client.get(path, headers=IN_DRAWER)


def drawer_post(client: TestClient, path: str, data: dict[str, Any], **more: Any) -> Response:
    """A form in a drawer of Majakka itself: what the user sees next, as drawer.js does it."""
    r = client.post(path, data=data, headers=IN_DRAWER, **more)
    if not r.headers.get("content-type", "").startswith("application/json") or r.is_error:
        return r
    answer = r.json()
    if answer.get("done"):
        return client.get("/hosts")
    following = drawer_get(client, answer["drawer"])
    said = "\n".join(m["message"] for m in answer["messages"])  # shown next to the drawer
    following._content = following.content + said.encode()
    return following


def login(client: TestClient, username: str, password: str) -> None:
    token = csrf_from(client, "/login")
    r = client.post(
        "/login",
        data={"username": username, "password": password, "csrf": token, "next": "/"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/", f"login failed for {username}"


@pytest.fixture
def fresh_client(settings: Settings) -> Iterator[TestClient]:
    """An instance that has not been set up yet."""
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def setup_client(fresh_client: TestClient) -> TestClient:
    """Set up (break-glass admin, and a local operator and read-only user), not signed in."""
    auth = fresh_client.app.state.runtime.auth  # type: ignore[attr-defined]

    async def prepare() -> None:
        await auth.create_local_user("admin", ADMIN_PASSWORD, Role.ADMINISTRATOR, break_glass=True)
        await auth.create_local_user("reader", READER_PASSWORD, Role.READ_ONLY)
        await auth.create_local_user("operator", OPERATOR_PASSWORD, Role.OPERATOR)
        await auth.complete_setup()

    fresh_client.portal.call(prepare)  # type: ignore[union-attr]
    return fresh_client


@pytest.fixture
def client(setup_client: TestClient) -> TestClient:
    """Signed in as the administrator."""
    login(setup_client, "admin", ADMIN_PASSWORD)
    return setup_client


@pytest.fixture
def reader_client(setup_client: TestClient) -> TestClient:
    login(setup_client, "reader", READER_PASSWORD)
    return setup_client


@pytest.fixture
def operator_client(setup_client: TestClient) -> TestClient:
    login(setup_client, "operator", OPERATOR_PASSWORD)
    return setup_client


# ------------------------------------------------------------------ mock directory
BASE = "dc=example,dc=lan"
SERVICE_DN = f"cn=svc-majakka,ou=services,{BASE}"
ALICE_DN = f"uid=alice,ou=people,{BASE}"  # lab-admins + staff
BOB_DN = f"uid=bob,ou=people,{BASE}"  # staff
CAROL_DN = f"uid=carol,ou=people,{BASE}"  # no groups


@pytest.fixture
def ldap_server() -> Server:
    srv = Server("mock", get_info=OFFLINE_SLAPD_2_4)
    add = Connection(srv, client_strategy=MOCK_SYNC).strategy.add_entry
    add(
        SERVICE_DN,
        {
            "objectClass": ["person"],
            "cn": "svc-majakka",
            "sn": "svc",
            "userPassword": "service-password",
        },
    )
    add(
        ALICE_DN,
        {
            "objectClass": ["inetOrgPerson"],
            "uid": "alice",
            "cn": "Alice Admin",
            "sn": "Admin",
            "mail": "alice@example.lan",
            "userPassword": "alice-password-1",
            "memberOf": [f"cn=lab-admins,ou=groups,{BASE}"],
        },
    )
    add(
        BOB_DN,
        {
            "objectClass": ["inetOrgPerson"],
            "uid": "bob",
            "cn": "Bob",
            "sn": "B",
            "userPassword": "bob-password-123",
        },
    )
    add(
        CAROL_DN,
        {
            "objectClass": ["inetOrgPerson"],
            "uid": "carol",
            "cn": "Carol",
            "sn": "C",
            "userPassword": "carol-password-1",
        },
    )
    add(
        f"cn=lab-admins,ou=groups,{BASE}",
        {"objectClass": ["groupOfNames"], "cn": "lab-admins", "member": [ALICE_DN]},
    )
    add(
        f"cn=staff,ou=groups,{BASE}",
        {"objectClass": ["groupOfNames"], "cn": "staff", "member": [ALICE_DN, BOB_DN]},
    )
    return srv
