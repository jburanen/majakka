"""Toasts: who sees them, transient or persistent, and dismissing them."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, READER_PASSWORD, csrf_from, login
from majakka.core import toasts as toasts_module
from majakka.core.auth.models import Principal, Role
from majakka.core.models import ToastLevel
from majakka.core.plugins import ActionResult, PluginContext
from majakka.web.toast_routes import result_toast


@pytest.fixture
def apt(setup_client: TestClient) -> PluginContext:
    """The context of a real, loaded plugin."""
    plugins = setup_client.app.state.runtime.plugins  # type: ignore[attr-defined]
    return plugins.get("apt").ctx  # type: ignore[no-any-return]


def _toasts(client: TestClient, after: int = 0) -> list[dict[str, Any]]:
    return client.get(f"/toasts?after={after}").json()  # type: ignore[no-any-return]


def _notices(client: TestClient) -> list[str]:
    page = client.get("/notifications", headers={"X-Majakka-Drawer": "1"}).text
    return re.findall(r'data-notice="(\d+)"', page)


def _dot(client: TestClient) -> bool:
    page = client.get("/hosts").text
    assert page.index('id="bell"') < page.index('id="customize"')
    return '<span class="bell-dot"></span>' in page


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
    assert re.search(r'<div class="toast toast-success" data-flash="\d+"><span>Inventory ref', page)
    page = client.post("/dashboard/layout", data={"csrf": token, "layout": "x"}).text
    assert re.search(r'<div class="toast toast-error" data-flash="\d+" data-persistent>', page)
    # Only on this page, but both stay in the notifications.
    assert not any(t["persistent"] for t in _toasts(client))
    assert len(_notices(client)) == 2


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


def test_notifications_keep_what_was_not_dismissed(
    setup_client: TestClient, apt: PluginContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(setup_client, "admin", ADMIN_PASSWORD)
    assert _notices(setup_client) == [] and not _dot(setup_client)
    for text in ("faded <b>", "stays", "last"):
        apt.toast(text, level=ToastLevel.WARNING, persistent=text == "stays")
    monkeypatch.setattr(toasts_module, "TRANSIENT_SECONDS", -10)  # they faded long ago
    page = setup_client.get("/notifications", headers={"X-Majakka-Drawer": "1"}).text
    assert page.index("last") < page.index("stays") < page.index("faded &lt;b&gt;")
    last, stays, faded = _notices(setup_client)
    assert _dot(setup_client)
    assert setup_client.get("/toasts").headers["X-Majakka-Notices"] == "3"
    token = csrf_from(setup_client, "/")
    # A transient one that is dismissed on its card is not there any more.
    setup_client.post(f"/toasts/{last}/dismiss", data={"csrf": token})
    assert _notices(setup_client) == [stays, faded]
    # All of those that the user saw, but not what came after.
    apt.toast("new")
    assert setup_client.post("/notifications/dismiss", data={"until": stays}).status_code == 400
    r = setup_client.post("/notifications/dismiss", data={"csrf": token, "until": stays})
    assert r.status_code == 204 and len(_notices(setup_client)) == 1
    assert _dot(setup_client) is False  # what is left is no warning
    # Each user dismisses their own.
    _switch_user(setup_client, "reader", READER_PASSWORD)
    assert len(_notices(setup_client)) == 4


def test_notifications_open_over_the_dashboard(client: TestClient) -> None:
    r = client.get("/notifications", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?drawer=%2Fnotifications"


def test_every_page_has_the_bell(client: TestClient) -> None:
    pages = ["/", "/hosts", "/jobs", "/logs", "/map", "/plugins", "/workflows", "/workflows/new"]
    for path in [*pages, "/settings", "/plugins/apt", "/plugins/apt/settings"]:
        assert client.get(path).text.count('id="bell"') == 1, path


def test_users_cannot_push_out_messages_of_others(setup_client: TestClient) -> None:
    service = setup_client.app.state.runtime.toasts  # type: ignore[attr-defined]
    login(setup_client, "admin", ADMIN_PASSWORD)
    service.add("_core", "mine", owner="local/admin")
    for i in range(50):
        service.add("_core", str(i), owner="someone else")
    assert len(_notices(setup_client)) == 1


def test_only_changes_are_notifications(setup_client: TestClient) -> None:
    """What only opened or read something is not, and opening something says nothing at all."""
    login(setup_client, "admin", ADMIN_PASSWORD)
    rt = setup_client.app.state.runtime  # type: ignore[attr-defined]
    admin = Principal(username="admin", role=Role.ADMINISTRATOR, provider="local")

    def say(action: str, **result: Any) -> dict[str, Any] | None:
        return result_toast(rt, admin, "apt", action, ActionResult(**result))

    assert say("apply", message="", href="/plugins/apt") is None
    assert say("check", message="Checking.") and say("apply", message="Same.", changed=False)
    assert say("check", message="No answer.", ok=False)
    assert _notices(setup_client) == [] and len(_toasts(setup_client)) == 3
    assert say("apply", message="Installed.") and say("apply", message="Refused.", ok=False)
    assert say("check", message="Sign in again.", ok=False, persistent=True)
    assert len(_notices(setup_client)) == 3


def test_success_goes_with_the_session_and_has_no_dot(
    setup_client: TestClient, apt: PluginContext
) -> None:
    c = setup_client
    login(c, "admin", ADMIN_PASSWORD)
    apt.toast("Saved.", level=ToastLevel.SUCCESS)
    assert len(_notices(c)) == 1 and not _dot(c)
    headers = c.get("/toasts").headers
    assert (headers["X-Majakka-Notices"], headers["X-Majakka-Alerts"]) == ("1", "0")
    apt.toast("Read this.", level=ToastLevel.SUCCESS, persistent=True)
    apt.toast("News.")
    apt.toast("Failed.", level=ToastLevel.ERROR)
    assert len(_notices(c)) == 4 and _dot(c)
    assert c.get("/toasts").headers["X-Majakka-Alerts"] == "1"
    _switch_user(c, "admin", ADMIN_PASSWORD)  # a new session of the same user
    page = c.get("/notifications", headers={"X-Majakka-Drawer": "1"}).text
    assert "Saved." not in page and _dot(c)
    assert all(text in page for text in ("Read this.", "News.", "Failed."))
