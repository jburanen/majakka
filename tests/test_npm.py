<<<<<<< HEAD
"""Adding a proxy host to Nginx Proxy Manager from a workflow, against a small copy of its API."""

from __future__ import annotations

import json
from typing import Any

import pytest

from majakka.core.models import Connection, Host
from majakka.core.transport.https import ApiResponse
from majakka.plugins.npm import NpmPlugin
from majakka.plugins.npm.adding import check

HOST = Host(
    id="n",
    name="npm.example.lan",
    os_type="nginx_proxy_manager",
    connection=Connection(transport="api", address="192.0.2.5"),
)
GIVEN = {"domains": "app.example.com, b.example.com", "upstream": "http://192.0.2.10:8080"}


class Npm:
    def __init__(self) -> None:
        self.hosts: list[dict[str, Any]] = [{"id": 1, "domain_names": ["old.example.com"]}]
        self.certificates = [
            {"id": 3, "domain_names": ["*.example.com"], "expires_on": "2099-01-01 00:00:00"},
            {"id": 4, "nice_name": "Past", "expires_on": "2020-01-01 00:00:00"},
        ]
        self.meta: dict[str, Any] = {"nginx_online": True, "nginx_err": None}
=======
"""The Nginx Proxy Manager plugin, against a fake API: signing in, and the Refresh button next to
the title of its page."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.runtime import Runtime
from majakka.core.transport.https import ApiResponse
from majakka.plugins.npm import NpmPlugin

PASSWORD = "CHANGEME-npm-password"
TOKEN = "CHANGEME-npm-token"
HOST = {
    "id": "npm1",
    "name": "npm1",
    "address": "192.0.2.81",
    "os_type": "nginx_proxy_manager",
    "ping": False,
    "tags": [],
    "settings": {"email": "admin@example.com", "password": PASSWORD},
}
REFRESH = "/plugins/npm/refresh"
BUTTON = f'action="{REFRESH}"'


class Npm:
    """The API of Nginx Proxy Manager, in place of ``transports.open_api``."""

    def __init__(self) -> None:
        self.sign_ins = 0
        self.expires = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        self.refuse = False  # the token
        self.proxy_hosts = [
            {"id": 1, "domain_names": ["www.example.com"], "forward_host": "192.0.2.10"}
        ]
        self.headers: dict[str, str] = {}

    def open(self, _: Any, *, headers: dict[str, str] | None = None, **__: Any) -> Npm:
        self.headers = headers or {}
        return self
>>>>>>> 3fba130 (feat(core,npm): Refresh next to the page title, token only in memory (0.1.89))

    async def __aenter__(self) -> Npm:
        return self

<<<<<<< HEAD
    async def __aexit__(self, *exc: object) -> None: ...

    async def request(self, method: str, path: str, **more: Any) -> ApiResponse:
        found: Any = {
            "/api/nginx/proxy-hosts": self.hosts,
            "/api/nginx/certificates": self.certificates,
            "/api/nginx/access-lists": [{"id": 7, "name": "Office"}],
        }[path]
        if method == "POST":
            found = {"id": len(self.hosts) + 1, **more["json"], "meta": self.meta}
            self.hosts.append(found)
        return ApiResponse(200, "OK", json.dumps(found))


class Cache:
    async def set(self, *_: Any) -> None: ...


@pytest.fixture
def npm(monkeypatch: pytest.MonkeyPatch) -> tuple[Npm, NpmPlugin]:
    fake = Npm()

    class Ctx:
        cache = Cache()

        class transports:
            @staticmethod
            def open_api(*_: Any, **__: Any) -> Npm:
                return fake

    async def token(_: Any) -> str:
        return "x"

    plugin = NpmPlugin(Ctx())  # type: ignore[arg-type]
    monkeypatch.setattr(plugin, "_get_token", token)
    return fake, plugin


async def test_adds_a_proxy_host(npm: tuple[Npm, NpmPlugin]) -> None:
    fake, plugin = npm
    r = await plugin.run_action("add", HOST, GIVEN | {"certificate": "auto", "access": "office"})
    assert r.ok and "with HTTPS" in r.message, r
    made = fake.hosts[-1]
    assert made["domain_names"] == ["app.example.com", "b.example.com"]
    assert (made["forward_scheme"], made["forward_host"]) == ("http", "192.0.2.10")
    assert (made["forward_port"], made["certificate_id"], made["access_list_id"]) == (8080, 3, 7)
    assert made["ssl_forced"] is True
    r = await plugin.run_action("add", HOST, GIVEN)
    assert not r.ok and "already" in r.message and len(fake.hosts) == 2


@pytest.mark.parametrize(
    ("more", "why"),
    [
        ({"access": "nope"}, "no access list"),  # and never open to everyone instead
        ({"certificate": "Past"}, "did not end"),
        ({"certificate": "auto", "domains": "a.example.org"}, "no certificate for all"),
        ({"domains": "old.example.com"}, "already"),
        ({"domains": "a$b.example.com"}, "is not a domain"),
        ({"upstream": "http://192.0.2.1/x"}, "without a path"),
    ],
)
async def test_refuses(npm: tuple[Npm, NpmPlugin], more: dict[str, str], why: str) -> None:
    fake, plugin = npm
    r = await plugin.run_action("add", HOST, GIVEN | more)
    assert not r.ok and why in r.message and len(fake.hosts) == 1


async def test_says_that_nginx_refuses_it(npm: tuple[Npm, NpmPlugin]) -> None:
    fake, plugin = npm
    fake.meta = {"nginx_online": False, "nginx_err": "host not found"}
    r = await plugin.run_action("add", HOST, GIVEN)
    assert not r.ok and "host not found" in r.message


def test_the_usual_ports() -> None:
    assert check(GIVEN | {"upstream": "https://web"}).port == 443
    assert check(GIVEN | {"upstream": "web"}).port == 80
=======
    async def __aexit__(self, *_: object) -> None:
        pass

    async def request(self, method: str, path: str, **more: Any) -> ApiResponse:
        if (method, path) == ("POST", "/api/tokens"):
            self.sign_ins += 1
            if more["json"] != {"identity": "admin@example.com", "secret": PASSWORD}:
                return _answer(401, {})
            return _answer(200, {"token": TOKEN, "expires": self.expires})
        if self.refuse or self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return _answer(401, {})
        return _answer(200, self.proxy_hosts if path.endswith("/proxy-hosts") else [])


def _answer(status: int, body: Any) -> ApiResponse:
    return ApiResponse(status, "", json.dumps(body))


def _rt(client: TestClient) -> Runtime:
    return client.app.state.runtime  # type: ignore[attr-defined, no-any-return]


def _plugin(client: TestClient) -> NpmPlugin:
    plugin = _rt(client).plugins.get("npm")
    assert isinstance(plugin, NpmPlugin)
    return plugin


def _call(client: TestClient, function: Any, *args: Any) -> Any:
    return client.portal.call(function, *args)  # type: ignore[union-attr]


def _check(client: TestClient) -> Any:
    host = _rt(client).inventory.get("npm1")
    return _call(client, _plugin(client).run_action, "check", host, {})


def _panel(client: TestClient, panel: str) -> str:
    r = client.get(f"/dashboard/panels/npm/{panel}")
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _refresh(client: TestClient, **data: str) -> Any:
    form = {"csrf": csrf_from(client, "/hosts"), "page": "npm", **data}
    return client.post(REFRESH, data=form, follow_redirects=False)


@pytest.fixture
def npm(setup_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Npm:
    found = Npm()
    monkeypatch.setattr(_rt(setup_client).transports, "open_api", found.open)
    return found


@pytest.fixture
def host(client: TestClient, npm: Npm) -> TestClient:
    r = client.post("/api/hosts", json=HOST)
    assert r.status_code == 201, r.text
    return client


# ------------------------------------------------------------------ signing in
def test_the_token_is_kept_in_memory_only(host: TestClient, npm: Npm) -> None:
    assert _check(host).ok and _check(host).ok
    assert npm.sign_ins == 1
    cache = _plugin(host).ctx.cache
    keys = _call(host, cache.keys)
    assert keys == ["state:npm1"]
    assert TOKEN not in str(_call(host, cache.get, "state:npm1").value)


def test_a_token_from_an_older_version_is_deleted(host: TestClient) -> None:
    plugin = _plugin(host)
    _call(host, plugin.ctx.cache.set, "token:npm1", {"token": TOKEN})
    _call(host, plugin.setup)
    assert "token:npm1" not in _call(host, plugin.ctx.cache.keys)


def test_signs_in_again_after_the_token_was_refused(host: TestClient, npm: Npm) -> None:
    assert _check(host).ok
    npm.refuse = True
    assert not _check(host).ok
    npm.refuse = False
    assert _check(host).ok
    assert npm.sign_ins == 2


@pytest.mark.parametrize("expires", ["2020-01-01T00:00:00.000Z", "soon"])
def test_a_token_that_does_not_last_is_used_once(host: TestClient, npm: Npm, expires: str) -> None:
    npm.expires = expires
    assert _check(host).ok and _check(host).ok
    assert npm.sign_ins == 2


# ------------------------------------------------------------------ the Refresh button
def test_the_button_is_by_the_title_and_not_in_the_panels(host: TestClient) -> None:
    page = host.get("/plugins/npm").text
    title = page.index("<h1>Nginx Proxy Manager</h1>")
    assert title < page.index(BUTTON) < page.index('id="dashboard"')
    for _ in range(2):  # without data, and with
        for panel in ("overview", "proxy_hosts"):
            assert 'data-action="check"' not in _panel(host, panel)
        assert _check(host).ok
    assert "www.example.com" in _panel(host, "proxy_hosts")
    # Plugins that do not ask for the button have none.
    assert 'action="/plugins/apt/refresh"' not in host.get("/plugins/apt").text


def test_the_button_reads_all_hosts(host: TestClient, npm: Npm) -> None:
    r = _refresh(host)
    assert (r.status_code, r.headers["location"]) == (303, "/plugins/npm")

    async def settle() -> None:
        await asyncio.gather(*_rt(host).jobs._tasks)

    _call(host, settle)
    assert npm.sign_ins == 1
    assert "www.example.com" in _panel(host, "proxy_hosts")


def test_the_button_says_so_without_hosts(client: TestClient, npm: Npm) -> None:
    assert BUTTON in client.get("/plugins/npm").text  # it is always there
    assert _refresh(client).status_code == 303
    assert "has no hosts that it can read yet" in client.get("/plugins/npm").text


def test_who_can_refresh_and_what(host: TestClient, npm: Npm) -> None:
    assert _refresh(host, csrf="wrong").status_code == 400
    assert _refresh(host, page="apt").status_code == 404
    form = {"csrf": csrf_from(host, "/hosts"), "page": "apt"}
    assert host.post("/plugins/apt/refresh", data=form).status_code == 404
    assert npm.sign_ins == 0


def test_readers_cannot_refresh(reader_client: TestClient) -> None:
    assert BUTTON not in reader_client.get("/plugins/npm").text
    assert _refresh(reader_client).status_code == 403


def test_panels_follow_while_it_reads(host: TestClient) -> None:
    assert "data-reload" not in _panel(host, "overview")
    _plugin(host)._reading["npm1"] = 1
    assert 'data-reload="2"' in _panel(host, "overview")
>>>>>>> 3fba130 (feat(core,npm): Refresh next to the page title, token only in memory (0.1.89))
