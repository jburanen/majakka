"""Plugins that read their data again along with the hosts, or on their own schedule."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import csrf_from
from majakka.config import Settings
from majakka.core.access import AccessState, AccessStatus, HostAccess
from majakka.core.plugins import ActionSpec, InputField, PluginManifest, RefreshSpec
from majakka.core.runtime import Runtime
from majakka.main import create_app

NOON = datetime(2026, 1, 10, 12, tzinfo=UTC)
PAGE = "/plugins/apt/settings"


def _rt(client: TestClient) -> Runtime:
    return client.app.state.runtime  # type: ignore[attr-defined, no-any-return]


@pytest.fixture
def started(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """What was started, in place of real jobs."""
    found: list[tuple[Any, ...]] = []

    async def start(plugin_id: str, action: str, hosts: Any, trigger: str = "") -> str:
        found.append((plugin_id, action, [h.id for h in hosts]))
        return "job"

    monkeypatch.setattr(_rt(client).jobs, "start_action", start)
    return found


def _save(c: TestClient, schedule: str, tag: str = "apt") -> Any:
    data = {"csrf": csrf_from(c, "/hosts"), "tag": tag, "refresh": schedule}
    return c.post(PAGE, data=data)


def _tested(state: AccessState) -> dict[str, HostAccess]:
    status = AccessStatus(state=state, message="")
    return {"t1": HostAccess(login=status, sudo=status)}


def test_apt_goes_along_with_the_hosts(client: TestClient, started: list[Any]) -> None:
    refresh, call = _rt(client).plugin_refresh, client.portal.call  # type: ignore[union-attr]
    call(refresh.with_hosts, _tested(AccessState.UNKNOWN))  # it did not answer
    call(refresh.due, NOON, NOON.replace(day=20))
    assert started == []
    call(refresh.with_hosts, _tested(AccessState.WORKING))
    assert started == [("apt", "list", ["t1"])]  # without apt-get update


def test_own_schedule(client: TestClient, started: list[Any]) -> None:
    refresh, call = _rt(client).plugin_refresh, client.portal.call  # type: ignore[union-attr]
    assert "Saved" in _save(client, " 30  12 * * * ").text
    call(refresh.with_hosts, _tested(AccessState.WORKING))
    call(refresh.due, NOON, NOON.replace(minute=29))
    assert started == []
    call(refresh.due, NOON.replace(minute=29), NOON.replace(minute=30))
    call(refresh.due, NOON.replace(minute=30), NOON.replace(minute=31))
    assert started == [("apt", "list", ["t1"])]
    assert "Saved" in _save(client, "").text  # back to along with the hosts
    call(refresh.with_hosts, _tested(AccessState.WORKING))
    assert len(started) == 2


def test_setting(client: TestClient, settings: Settings) -> None:
    page = client.get(PAGE).text
    assert 'name="refresh" value=""' in page and "Next:" in page
    _save(client, "0 */6 * * *")
    assert 'name="refresh" value="0 */6 * * *"' in client.get(PAGE).text
    entry = client.get("/api/audit", params={"area": "settings"}).json()["entries"][0]
    assert entry["subject"] == "Refresh of plugin apt"
    assert entry["detail"] == {"old": "with the hosts", "new": "0 */6 * * *"}
    r = _save(client, "* * * * *", tag="other")
    assert r.status_code == 400 and "at least 15 minutes" in r.text
    assert 'value="* * * * *"' in r.text and 'value="other"' in r.text  # to correct it
    assert _rt(client).host_use.tag("apt") == "apt"  # all or nothing
    assert _save(client, "0 1 * * *", tag="x" * 65).status_code == 400
    assert _rt(client).plugin_refresh.schedule("apt") == "0 */6 * * *"
    with TestClient(create_app(settings)) as again:
        assert _rt(again).plugin_refresh.schedule("apt") == "0 */6 * * *"


def test_api(client: TestClient) -> None:
    url = "/api/plugins/apt/refresh"
    assert client.put(url, json={"schedule": "15 2 * * *"}).json() == {"schedule": "15 2 * * *"}
    loaded = {p["id"]: p for p in client.get("/api/plugins").json()["loaded"]}
    assert loaded["apt"]["refresh_schedule"] == "15 2 * * *"
    assert client.put(url, json={"schedule": "often"}).status_code == 422
    assert client.put(url, json={"schedule": None}).json() == {"schedule": None}
    other = "/api/plugins/static_inventory/refresh"
    assert client.put(other, json={"schedule": None}).status_code == 404


def test_readers_see_the_schedule(reader_client: TestClient) -> None:
    page = reader_client.get(PAGE).text
    assert "with the hosts" in page and 'name="refresh"' not in page
    assert reader_client.put("/api/plugins/apt/refresh", json={"schedule": None}).status_code == 403


def test_refresh_needs_an_action_that_can_run_by_itself() -> None:
    def manifest(refresh: RefreshSpec, **action: Any) -> PluginManifest:
        return PluginManifest(
            author="Someone",
            homepage="https://example.com",
            icon="<path d='M4 4h16'/>",
            capabilities=["networking"],
            id="xx",
            short_name="xx",
            long_name="X",
            version="1",
            uses_hosts=True,
            actions=[ActionSpec(short_name="read", name="Read", **action)],
            refresh=refresh,
        )

    read = RefreshSpec(action="read", schedule="0  3 * * *")
    made = manifest(read, uses_hosts=True).refresh
    assert made and made.schedule == "0 3 * * *"
    needed = InputField(name="what", label="What", required=True)
    for wrong in (
        lambda: manifest(RefreshSpec(action="other"), uses_hosts=True),
        lambda: manifest(read),  # an action without hosts
        lambda: manifest(read, uses_hosts=True, inputs=[needed]),
        lambda: RefreshSpec(action="read", schedule="* * * * *"),
        # A button on the pages of a plugin that has none.
        lambda: manifest(RefreshSpec(action="read", button=True), uses_hosts=True),
    ):
        with pytest.raises(ValidationError):
            wrong()


def test_a_plugin_without_hosts() -> None:
    more: dict[str, Any] = {
        "id": "server",
        "short_name": "server",
        "long_name": "Server",
        "version": "1",
        "icon": '<path d="M3 4h18"/>',
        "author": "A",
        "homepage": "https://example.com",
        "capabilities": ["backup"],
        "refresh": RefreshSpec(action="list"),
    }
    PluginManifest(**more, actions=[ActionSpec(short_name="list", name="Read")])
    PluginManifest(
        **more, actions=[ActionSpec(short_name="list", name="Read")], enriches=["backups"]
    )
    with pytest.raises(ValidationError, match="other_items"):
        PluginManifest(
            **more, actions=[ActionSpec(short_name="list", name="Read")], enriches=["updates"]
        )
    with pytest.raises(ValidationError, match="only the settings"):
        ActionSpec(short_name="x", name="X", inputs=[InputField(name="h", label="H", type="host")])
