"""Session length and log level on the Settings page."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, csrf_from, login
from majakka.config import Settings
from majakka.log import get_logger, set_level
from majakka.main import create_app
from majakka.web.nav import SETTINGS_NAV


@pytest.fixture(autouse=True)
def _restore_log_level() -> Any:
    yield
    set_level("INFO")


def _system(c: TestClient) -> Any:
    return c.app.state.runtime.system  # type: ignore[attr-defined]


def _save(c: TestClient, hours: str, level: str = "INFO") -> Any:
    """Session length is on the Authentication page, the log level on Logging."""
    csrf = csrf_from(c, "/settings/auth")
    session = c.post("/settings/auth/session", data={"session_hours": hours, "csrf": csrf})
    if "Settings saved." not in session.text:
        return session
    return c.post("/settings/logging", data={"log_level": level, "csrf": csrf})


def test_changes_apply_at_once_and_are_kept(
    client: TestClient, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    c = client
    logger = get_logger("test")  # made before the change, like those of the modules
    logger.debug("hidden.event")
    assert "Settings saved." in _save(c, "2", "DEBUG").text
    logger.debug("shown.event")
    out = capsys.readouterr().out
    assert "shown.event" in out and "hidden.event" not in out
    # These would write parameters and headers, such as password hashes, to the log.
    assert not logging.getLogger("aiosqlite").isEnabledFor(logging.DEBUG)
    assert "Max-Age=7200;" in c.get("/").headers["set-cookie"]
    entries = c.get("/api/audit", params={"area": "settings"}).json()["entries"]
    assert [(e["subject"], e["detail"]) for e in entries] == [
        ("Log level", {"old": "INFO", "new": "DEBUG"}),
        ("Session length (hours)", {"old": 8, "new": 2}),
    ]
    with TestClient(create_app(settings)) as again:
        assert (_system(again).session_hours, _system(again).log_level) == (2, "DEBUG")


def test_a_shorter_session_ends_older_ones(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    _save(client, "3")
    now = time.time()
    monkeypatch.setattr("majakka.core.auth.service.time.time", lambda: now + 2 * 3600)
    assert client.get("/api/auth/me").status_code == 200
    _save(client, "1")
    assert client.get("/api/auth/me").status_code == 401


def test_a_longer_session_outlives_the_default(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    _save(client, "24")
    now = time.time()
    monkeypatch.setattr("time.time", lambda: now + 20 * 3600)  # the cookie's signature too
    assert client.get("/api/auth/me").status_code == 200


def test_title_and_subtitle(client: TestClient, settings: Settings) -> None:
    c = client
    default = "Majakka<small>MAH-yahk-kah</small>"
    assert default in c.get("/").text

    def save(title: str, subtitle: str) -> Any:
        data = {"title": title, "subtitle": subtitle}
        return c.post("/settings/general", data={**data, "csrf": csrf_from(c, "/settings/general")})

    page = save("  Lab <b>1</b> ", "Rack  2").text
    assert "Lab &lt;b&gt;1&lt;/b&gt;<small>Rack 2</small>" in page
    entries = c.get("/api/audit", params={"area": "settings"}).json()["entries"]
    assert [(e["subject"], e["detail"]) for e in entries] == [
        ("Subtitle", {"old": "MAH-yahk-kah", "new": "Rack 2"}),
        ("Title", {"old": "Majakka", "new": "Lab <b>1</b>"}),
    ]
    with TestClient(create_app(settings)) as again:  # kept, and on the sign-in page
        assert "<strong>Lab &lt;b&gt;1&lt;/b&gt;</strong>" in again.get("/login").text
    r = save("x" * 41, "")
    assert r.status_code == 400 and "title of up to 40 characters" in r.text
    assert "Majakka<small>Rack 2</small>" in save(" ", "Rack 2").text  # each on its own
    assert default in save("", "").text


def test_host_ping_interval(client: TestClient, settings: Settings) -> None:
    c = client
    assert 'name="ping_interval" value="60" checked>1m' in c.get("/settings/general").text

    def save(interval: str) -> Any:
        data = {"ping_interval": interval, "csrf": csrf_from(c, "/settings/general")}
        return c.post("/settings/general", data=data)

    assert 'value="300" checked>5m' in save("300").text
    assert save("7").status_code == 400 and _system(c).ping_interval == 300
    entries = c.get("/api/audit", params={"area": "settings"}).json()["entries"]
    assert [(e["subject"], e["detail"]) for e in entries] == [
        ("Host ping interval", {"old": "1m", "new": "5m"})
    ]
    save("0")
    with TestClient(create_app(settings)) as again:
        assert _system(again).ping_interval == 0


def test_bad_input(client: TestClient) -> None:
    for hours in ("0", "721", "-1", "1.5", "soon", ""):
        r = _save(client, hours)
        assert "from 1 to 720 hours" in r.text and "Settings saved." not in r.text
    assert _save(client, "8", "LOUD").status_code == 400
    assert (_system(client).session_hours, _system(client).log_level) == (8, "INFO")


def test_needs_administrator(reader_client: TestClient) -> None:
    for page in ("/settings/general", "/settings/logging", "/settings/auth/session"):
        assert reader_client.post(page).status_code == 403


@pytest.mark.parametrize(
    ("hours", "level", "expected"),
    [("12", "warning", (12, "WARNING")), ("9999", "loud", (720, "INFO"))],
)
def test_old_variables_are_taken_over_once(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    hours: str,
    level: str,
    expected: tuple[int, str],
) -> None:
    for h, lv in ((hours, level), ("3", "error")):  # the second start ignores them
        monkeypatch.setenv("MAJAKKA_SESSION_HOURS", h)
        monkeypatch.setenv("MAJAKKA_LOG_LEVEL", lv)
        again = Settings(**settings.model_dump(exclude={"session_hours", "log_level"}))
        with TestClient(create_app(again)) as c:
            assert (_system(c).session_hours, _system(c).log_level) == expected


def test_sign_in_still_works_after_a_change(client: TestClient) -> None:
    _save(client, "1")
    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    assert client.get("/api/auth/me").status_code == 200


def test_menu(client: TestClient) -> None:
    assert str(client.get("/settings").url).endswith("/settings/general")
    items = [i for g in SETTINGS_NAV for i in g.entries]
    # A page below a section shows the menu too.
    pages = {i.href: i.href for i in items} | {"/settings/auth/users/admin": "/settings/auth"}
    for path, section in pages.items():
        page = client.get(path).text
        assert page.count('aria-current="true"') == 1
        assert f'<a href="{section}" aria-current="true">' in page
        assert page.count('aria-current="page"') == 1
        assert 'title="Settings" aria-current="page"' in page
    assert 'class="settings-nav"' not in client.get("/hosts").text


def test_menu_follows_the_role(reader_client: TestClient) -> None:
    # Readers have no Settings, but their own user settings.
    page = reader_client.get("/hosts").text
    assert 'href="/settings"' not in page and 'href="/account"' in page
    assert reader_client.get("/settings").status_code == 403
    menu = reader_client.get("/account").text.split('class="settings-nav"')[1].split("</nav>")[0]
    assert 'href="/account/personalization"' in menu and 'href="/settings/general"' not in menu
    assert reader_client.get("/settings/general").status_code == 403
    denied = reader_client.get("/settings/auth")
    assert denied.status_code == 403 and 'class="settings-nav"' not in denied.text
