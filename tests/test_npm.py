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

    async def __aenter__(self) -> Npm:
        return self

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
