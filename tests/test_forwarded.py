"""The client address behind a reverse proxy."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, csrf_from, login
from majakka.config import Settings
from majakka.main import create_app
from majakka.web.security import ForwardedClient

PROXY = "172.18.0.1"


@pytest.fixture
def fresh_client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Like the shared fixture, but connecting from a proxy's address."""
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    with TestClient(create_app(settings), client=(PROXY, 50000)) as c:
        yield c


async def _seen(peer: str, *headers: str) -> str:
    seen: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope["client"][0])

    raw = [(b"x-forwarded-for", h.encode()) for h in headers]
    scope = {"type": "http", "client": (peer, 1), "headers": raw}
    await ForwardedClient(app)(scope, None, None)  # type: ignore[arg-type]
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


def test_named_proxies_are_left_to_uvicorn(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "192.0.2.10")
    used = [m.cls for m in create_app(settings).user_middleware]
    assert ForwardedClient not in used
