"""The client address behind a reverse proxy."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, csrf_from, login
from majakka.config import Settings
from majakka.core.proxies import ProxyMode, ProxyService
from majakka.main import create_app
from majakka.web.security import ForwardedClient

PROXY = "172.18.0.1"


@pytest.fixture
def fresh_client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Like the shared fixture, but connecting from a proxy's address."""
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    with TestClient(create_app(settings), client=(PROXY, 50000)) as c:
        yield c


def _service(mode: ProxyMode = ProxyMode.PRIVATE, *listed: str) -> ProxyService:
    service = ProxyService(None, None)  # type: ignore[arg-type]
    service.mode = mode
    service._networks = tuple(ipaddress.ip_network(p) for p in listed)
    return service


async def _seen(peer: str, *headers: str, service: ProxyService | None = None) -> str:
    seen: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope["client"][0])

    raw = [(b"x-forwarded-for", h.encode()) for h in headers]
    scope = {"type": "http", "client": (peer, 1), "headers": raw}
    await ForwardedClient(app, service or _service())(scope, None, None)  # type: ignore[arg-type]
    return seen[0]


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ([], PROXY),
        (["203.0.113.7"], "203.0.113.7"),
        (["10.0.0.5"], "10.0.0.5"),
        (["198.51.100.1, 203.0.113.7"], "203.0.113.7"),  # the first may be made up
        (["198.51.100.1", "203.0.113.7"], "203.0.113.7"),
        (["203.0.113.7:4711"], "203.0.113.7"),
        (["2001:db8::7"], "2001:db8::7"),
        (["[2001:db8::7]:4711"], "2001:db8::7"),
        (["unknown"], PROXY),
        ([""], PROXY),
    ],
)
async def test_address_from_a_proxy(headers: list[str], expected: str) -> None:
    assert await _seen(PROXY, *headers) == expected


async def test_only_private_peers_are_believed() -> None:
    assert await _seen("8.8.8.8", "203.0.113.7") == "8.8.8.8"
    assert await _seen("::ffff:8.8.8.8", "203.0.113.7") == "::ffff:8.8.8.8"
    for peer in ("127.0.0.1", "::1", f"::ffff:{PROXY}"):
        assert await _seen(peer, "203.0.113.7") == "203.0.113.7"


def test_audit_log_and_lockout_use_the_forwarded_address(setup_client: TestClient) -> None:
    c = setup_client
    c.headers["X-Forwarded-For"] = "203.0.113.7"
    login(c, "admin", ADMIN_PASSWORD)
    assert c.get("/api/audit").json()["entries"][0]["client"] == "203.0.113.7"
    throttle = c.app.state.runtime.auth.throttle  # type: ignore[attr-defined]
    for i in range(throttle.max_failures):
        c.post(
            "/login", data={"username": f"u{i}", "password": "x", "csrf": csrf_from(c, "/audit")}
        )
    assert throttle.locked("anyone", "203.0.113.7")
    assert not throttle.locked("anyone", PROXY)


async def test_listed_proxies() -> None:
    service = _service(ProxyMode.LISTED, "203.0.113.1", "198.51.100.0/24")
    chain = "1.1.1.1, 10.0.0.5, 198.51.100.7"  # made up, client, inner proxy
    assert await _seen("203.0.113.1", chain, service=service) == "10.0.0.5"
    assert await _seen("::ffff:203.0.113.1", chain, service=service) == "10.0.0.5"
    assert await _seen(PROXY, chain, service=service) == PROXY  # private, but not listed
    none = _service(ProxyMode.NONE)
    assert await _seen("127.0.0.1", "10.0.0.5", service=none) == "127.0.0.1"


def _save(c: TestClient, mode: str, proxies: str = "") -> Any:
    data = {"mode": mode, "proxies": proxies, "csrf": csrf_from(c, "/settings/system")}
    return c.post("/settings/system/proxies", data=data)


def test_settings_page(client: TestClient, settings: Settings) -> None:
    c = client
    c.headers["X-Forwarded-For"] = "203.0.113.7"
    page = c.get("/settings/system").text
    assert f"<code>{PROXY}</code>" in page and "<code>203.0.113.7</code>" in page
    page = _save(c, "listed", "192.0.2.10\n198.51.100.0/24, 192.0.2.10").text
    assert "Reverse proxy setting saved." in page and "sent, but ignored" in page
    assert "<code>203.0.113.7</code>" not in page  # applies at once
    entry = c.get("/api/audit", params={"category": "settings"}).json()["entries"][0]
    assert entry["detail"] == {"old": "any private address", "new": "192.0.2.10, 198.51.100.0/24"}
    for bad in ("", "proxy.example.lan", "192.0.2.10/24"):
        assert _save(c, "listed", bad).status_code == 400
    assert _save(c, "bogus").status_code == 400
    with TestClient(create_app(settings)) as again:
        proxies = again.app.state.runtime.proxies  # type: ignore[attr-defined]
        assert proxies.listed == ["192.0.2.10", "198.51.100.0/24"]


def test_settings_need_read_write(reader_client: TestClient) -> None:
    assert reader_client.get("/settings/system").status_code == 403
    assert reader_client.post("/settings/system/proxies").status_code == 403
    assert 'href="/settings/system"' not in reader_client.get("/").text


@pytest.mark.parametrize(
    ("value", "mode", "listed"),
    [
        ("192.0.2.10, 198.51.100.0/24", ProxyMode.LISTED, ["192.0.2.10", "198.51.100.0/24"]),
        ("192.0.2.10,proxy", ProxyMode.LISTED, ["192.0.2.10"]),
        ("", ProxyMode.NONE, []),
        ("proxy", ProxyMode.NONE, []),
        ("*", ProxyMode.LISTED, ["0.0.0.0/0", "::/0"]),
    ],
)
def test_the_old_variable_is_taken_over_once(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
    mode: ProxyMode,
    listed: list[str],
) -> None:
    for current in (value, "203.0.113.99"):  # the second start no longer reads it
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", current)
        with TestClient(create_app(settings)) as c:
            proxies = c.app.state.runtime.proxies  # type: ignore[attr-defined]
            assert (proxies.mode, proxies.listed) == (mode, listed)
