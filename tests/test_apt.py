"""The apt plugin's own page: checking its hosts for updates."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.models import Host, PendingUpdate
from majakka.plugins.apt import AptPlugin

PANEL = "/dashboard/panels/apt/pending"


def press_check(client: TestClient) -> dict[str, Any]:
    """Press the button, and wait until the check it started is done."""
    r = client.post(f"{PANEL}/actions/check", data={"csrf": csrf_from(client, "/hosts")})
    assert r.status_code == 200
    plugin = client.app.state.runtime.plugins.get("apt")  # type: ignore[attr-defined]

    async def wait() -> None:
        if plugin._checking:
            await plugin._checking

    client.portal.call(wait)  # type: ignore[union-attr]
    return r.json()  # type: ignore[no-any-return]


def host_entries(client: TestClient) -> list[tuple[str, str]]:
    entries = client.get("/api/activity").json()["entries"]
    return [(e["action"], e["outcome"]) for e in entries if e["subject"] == "t1.example.lan"]


def test_check_from_the_plugin_page(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    checked: list[str] = []

    async def check(self: AptPlugin, host: Host) -> list[PendingUpdate]:
        checked.append(host.id)
        return []

    monkeypatch.setattr(AptPlugin, "check", check)
    assert 'data-action="check"' in client.get(PANEL).text
    assert press_check(client)["ok"] is True
    assert checked == ["t1"]
    assert host_entries(client) == [("apt.check", "success")]


def test_failed_check_is_reported(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def check(self: AptPlugin, host: Host) -> list[PendingUpdate]:
        raise RuntimeError("unreachable")

    monkeypatch.setattr(AptPlugin, "check", check)
    assert press_check(client)["ok"] is True  # started
    assert host_entries(client) == [("apt.check", "failure")]
    assert "Could not check 1 of 1 host(s)" in client.get("/toasts?after=0").text


def test_check_without_hosts(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = client.app.state.runtime.plugins.get("apt")  # type: ignore[attr-defined]
    monkeypatch.setattr(plugin.ctx, "hosts", list)
    assert press_check(client)["ok"] is False


def test_readers_cannot_check(reader_client: TestClient) -> None:
    assert "data-action" not in reader_client.get(PANEL).text
    token = reader_client.get("/hosts").text.split('name="csrf" value="')[1].split('"')[0]
    r = reader_client.post(f"{PANEL}/actions/check", data={"csrf": token})
    assert r.status_code == 403
