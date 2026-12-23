"""Toasts: who sees them, transient or persistent, and dismissing them."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, READER_PASSWORD, csrf_from, login
from majakka.core import toasts as toasts_module
from majakka.core.models import ToastLevel
from majakka.core.plugins import PluginContext


@pytest.fixture
def apt(setup_client: TestClient) -> PluginContext:
    """The context of a real, loaded plugin."""
    plugins = setup_client.app.state.runtime.plugins  # type: ignore[attr-defined]
    return plugins.get("apt").ctx  # type: ignore[no-any-return]


def _toasts(client: TestClient, after: int = 0) -> list[dict[str, Any]]:
    return client.get(f"/toasts?after={after}").json()  # type: ignore[no-any-return]


def _switch_user(client: TestClient, username: str, password: str) -> None:
    client.cookies.clear()
    login(client, username, password)


def test_transient_toast_is_shown_once(client: TestClient, apt: PluginContext) -> None:
    apt.toast("Scan finished.", level=ToastLevel.SUCCESS)
    (toast,) = _toasts(client)
    assert toast["message"] == "Scan finished." and toast["source"] == "Apt Packages"
    assert (toast["level"], toast["persistent"]) == ("success", False)
    assert _toasts(client, after=toast["id"]) == []


def test_old_transient_toasts_are_dropped(
    client: TestClient, apt: PluginContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    apt.toast("fades")
    apt.toast("stays", persistent=True)
    monkeypatch.setattr(toasts_module, "TRANSIENT_SECONDS", -10)
    assert [t["message"] for t in _toasts(client)] == ["stays"]


def test_persistent_toast_stays_until_each_user_dismisses_it(
    setup_client: TestClient, apt: PluginContext
) -> None:
    apt.toast("Disk almost full.", persistent=True)
    login(setup_client, "admin", ADMIN_PASSWORD)
    (toast,) = _toasts(setup_client)
    assert _toasts(setup_client, after=toast["id"]) == [toast]  # seen is not dismissed
    path = f"/toasts/{toast['id']}/dismiss"
    assert setup_client.post(path).status_code == 400  # no CSRF token
    r = setup_client.post(path, data={"csrf": csrf_from(setup_client, "/")})
    assert r.status_code == 204 and _toasts(setup_client) == []
    _switch_user(setup_client, "reader", READER_PASSWORD)
    assert _toasts(setup_client) == [toast]


def test_button_results_are_only_for_who_pressed(setup_client: TestClient) -> None:
    login(setup_client, "admin", ADMIN_PASSWORD)
    data = {"csrf": csrf_from(setup_client, "/")}
    setup_client.post("/dashboard/panels/_core/hosts/actions/refresh", data=data)
    assert len(_toasts(setup_client)) == 1
    _switch_user(setup_client, "reader", READER_PASSWORD)
    assert _toasts(setup_client) == []


def test_one_plugin_cannot_flood(client: TestClient, apt: PluginContext) -> None:
    service = client.app.state.runtime.toasts  # type: ignore[attr-defined]
    service.add("static_inventory", "mine", persistent=True)
    for i in range(50):
        apt.toast(f"{i}" + "x" * 1000)
    found = _toasts(client)
    assert len(found) == toasts_module.PER_SOURCE + 1 and found[0]["message"] == "mine"
    assert len(found[-1]["message"]) == toasts_module.MAX_LENGTH
    assert len({t["id"] for t in found}) == len(found)


def test_signed_out_users_get_none(setup_client: TestClient, apt: PluginContext) -> None:
    apt.toast("secret plans", persistent=True)
    r = setup_client.get("/toasts", follow_redirects=False)
    assert r.status_code == 303


def test_page_messages_are_toasts_and_errors_persist(client: TestClient) -> None:
    token = csrf_from(client, "/hosts")
    page = client.post("/hosts/refresh", data={"csrf": token}).text
    assert '<div class="toast toast-success"><span>Inventory refreshed' in page
    page = client.post("/dashboard/layout", data={"csrf": token, "layout": "x"}).text
    assert '<div class="toast toast-error" data-persistent>' in page


def test_background_requests_leave_the_session_alone(client: TestClient) -> None:
    assert "set-cookie" not in client.get("/toasts").headers
    assert "set-cookie" not in client.get("/dashboard/panels/_core/jobs").headers
    assert "set-cookie" in client.get("/").headers


def test_the_sidebar_learns_how_many_jobs_run(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Jobs in the sidebar has a spinner, hidden until majakka.js learns that jobs run.
    page = client.get("/hosts").text
    assert '<span class="nav-busy" id="jobs-busy" role="status" hidden>' in page
    assert client.get("/toasts").headers["X-Majakka-Jobs"] == "0"
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]
    monkeypatch.setattr(engine, "busy", lambda: 2)
    assert client.get("/toasts").headers["X-Majakka-Jobs"] == "2"


def test_the_sidebar_learns_which_plugins_run(client: TestClient) -> None:
    # Each plugin in the sidebar has a spinner too, shown while one of its actions runs.
    page = client.get("/hosts").text
    assert 'data-busy-plugin="apt" role="status" hidden>' in page
    assert client.get("/toasts").headers["X-Majakka-Plugins"] == ""
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]
    with engine._work("docker"), engine._work("apt"), engine._work("apt"):
        assert client.get("/toasts").headers["X-Majakka-Plugins"] == "apt,docker"
    assert client.get("/toasts").headers["X-Majakka-Plugins"] == ""
