"""Operators do the day-to-day work, and change nothing for the platform or for all users."""

from __future__ import annotations

import json

import pytest
from fastapi.routing import APIRoute
from starlette.testclient import TestClient

from conftest import csrf_from, drawer_get
from majakka.web.nav import SETTINGS_NAV

# Pages and forms under /settings that operators have. A new one is for administrators, unless it
# is added here.
OPERATOR_SETTINGS = {"/settings", "/settings/domain-accounts"}
# Adding an icon of their own is for every user.
EVERYONES = {"/settings/general/icons"}
PLUGIN_CHANGES = ("tag", "refresh", "icon", "settings", "enabled", "sidebar")


def test_day_to_day_work(operator_client: TestClient) -> None:
    c = operator_client
    assert c.get("/api/auth/me").json()["role"] == "operator"
    assert c.post("/api/hosts/refresh").status_code == 200
    host = {"name": "web-01", "os_type": "linux", "connection": {"address": "192.0.2.10"}}
    assert c.post("/api/hosts", json=host).status_code != 403
    for page in ("/hosts/new", "/workflows/new", "/logs", "/settings/domain-accounts"):
        assert c.get(page).status_code == 200, page
    assert c.get("/api/activity").status_code == 200 and c.get("/api/jobs").status_code == 200


def test_no_audit_log(operator_client: TestClient) -> None:
    c = operator_client
    assert c.get("/api/audit").status_code == 403
    for page in ("/logs", "/logs?log=audit"):
        text = c.get(page).text
        assert "Activity log" in text and "Audit log" not in text and "auth.login" not in text
    assert "A sign-in failed" not in c.get("/account/notifications/rules/new").text


def test_every_other_settings_route_is_refused(operator_client: TestClient) -> None:
    c = operator_client
    tried = 0
    for route in _routes(c):
        if not route.path.startswith("/settings") or route.path in OPERATOR_SETTINGS | EVERYONES:
            continue
        path = route.path.replace("{provider_id}", "1")
        for method in route.methods - {"HEAD"}:
            r = c.request(method, path, follow_redirects=False)
            assert r.status_code == 403, f"{method} {path}"
            tried += 1
    assert tried > 25


def _routes(client: TestClient) -> list[APIRoute]:
    """All of the app, also in routers that are included as one route."""
    found: list[APIRoute] = []
    waiting = list(client.app.routes)  # type: ignore[attr-defined]
    while waiting:
        route = waiting.pop()
        if isinstance(route, APIRoute):
            found.append(route)
        else:
            inner = getattr(route, "original_router", None) or route
            waiting += getattr(inner, "routes", None) or []
    return found


@pytest.mark.parametrize("what", PLUGIN_CHANGES)
def test_plugins_cannot_be_changed_in_the_api(operator_client: TestClient, what: str) -> None:
    r = operator_client.put(f"/api/plugins/apt/{what}", json={})
    assert r.status_code == 403 and "administrator" in r.text


def test_plugins_cannot_be_changed_on_pages(operator_client: TestClient) -> None:
    c = operator_client
    for what in ("enabled", "sidebar", "settings"):
        assert c.post(f"/plugins/apt/{what}").status_code == 403
    shown = {"order": "{}", "shown": json.dumps({"/plugins/apt": False})}
    assert c.post("/sidebar", data=shown | {"csrf": csrf_from(c, "/")}).status_code == 403
    page = c.get("/plugins").text
    assert "/plugins/apt/enabled" not in page and "/plugins/apt/sidebar" not in page
    settings = c.get("/plugins/apt/settings")
    assert settings.status_code == 200 and "plugin-form" not in settings.text


def test_settings_menu_has_only_what_they_can_open(operator_client: TestClient) -> None:
    r = operator_client.get("/settings")
    assert r.url.path == "/settings/domain-accounts"
    for section in (
        "general",
        "organization",
        "logging",
        "notifications",
        "syslog",
        "auth",
        "https",
        "proxy",
    ):
        assert f'href="/settings/{section}"' not in r.text


def test_settings_menu_of_administrators() -> None:
    groups = {g.label: [i.label for i in g.entries] for g in SETTINGS_NAV}
    assert groups == {
        "Basics": ["General", "Organization"],
        "Logging": ["Logs and jobs", "Notifications", "Syslog"],
        "Security": ["Authentication", "Host credentials", "HTTPS", "Reverse proxy"],
    }


def test_admin_only_drawer(operator_client: TestClient) -> None:
    c = operator_client
    path = "/drawers/namecheap/connect"
    assert drawer_get(c, path).status_code == 403
    page = c.get("/dashboard/panels/namecheap/connect")
    assert page.status_code == 200 and "drawers" not in page.text  # no Edit
    data = {"csrf": csrf_from(c, "/"), "params": "{}"}
    assert c.post(f"{path}/actions/connect", data=data).status_code == 403


def test_operator_cannot_be_the_last_break_glass_account(client: TestClient) -> None:
    data = {"csrf": csrf_from(client, "/settings/auth"), "role": "operator", "break_glass": "on"}
    r = client.post("/settings/auth/users/admin", data=data)
    assert "administrator break-glass account must remain" in r.text
    assert client.get("/api/auth/me").json()["role"] == "administrator"
