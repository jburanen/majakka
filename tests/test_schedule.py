"""The regular refresh of the hosts, and its schedule on the Settings page."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.config import Settings
from majakka.core.schedule import HostRefresh, check_cron, next_run, time_zones
from majakka.main import create_app
from majakka.web import duration


@pytest.mark.parametrize(
    "cron",
    ["0 1 * * *", "*/15 * * * *", "0 */6 * * *", "30 2 * * 1-5", "0 0 1,15 * *", "0 0 29 2 *"],
)
def test_schedules(cron: str) -> None:
    assert check_cron(f"  {cron.replace(' ', '  ')} ") == cron


@pytest.mark.parametrize(
    ("cron", "message"),
    [
        ("* * * * *", "at least 15 minutes"),
        ("*/14 * * * *", "at least 15 minutes"),
        ("0,50 * * * *", "at least 15 minutes"),  # over the hour
        ("0,55 0,23 * * *", "at least 15 minutes"),  # over midnight
        ("0 1 * *", "five fields"),
        ("0 0 1 * * *", "five fields"),
        ("@daily", "five fields"),
        ("60 1 * * *", "not valid"),
        ("a b c d e", "not valid"),
        ("0 0 31 2 *", "not valid"),  # never
    ],
)
def test_bad_schedules(cron: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        check_cron(cron)


def test_next_run_follows_the_time_zone() -> None:
    winter, summer = datetime(2026, 1, 10, 12, tzinfo=UTC), datetime(2026, 7, 10, 12, tzinfo=UTC)
    assert next_run("0 1 * * *", "UTC", winter) == datetime(2026, 1, 11, 1, tzinfo=UTC)
    zone = "America/New_York"
    assert zone in time_zones()
    assert next_run("0 1 * * *", zone, winter) == datetime(2026, 1, 11, 6, tzinfo=UTC)
    assert next_run("0 1 * * *", zone, summer) == datetime(2026, 7, 11, 5, tzinfo=UTC)
    # Not the same moment again.
    at = datetime(2026, 1, 11, 1, tzinfo=UTC)
    assert next_run("0 1 * * *", "UTC", at) == at + timedelta(days=1)


def _save(c: TestClient, cron: str, zone: str = "UTC") -> Any:
    data = {"host_refresh": cron, "time_zone": zone}
    return c.post("/settings/general", data={**data, "csrf": csrf_from(c, "/settings/general")})


def test_setting(client: TestClient, settings: Settings) -> None:
    system = client.app.state.runtime.system  # type: ignore[attr-defined]
    assert (system.host_refresh, system.time_zone) == ("0 1 * * *", "UTC")
    assert "Settings saved." in _save(client, "30 */2 * * *", "Europe/Helsinki").text
    page = client.get("/settings/general").text
    assert 'value="30 */2 * * *"' in page
    assert '<option value="Europe/Helsinki" selected>' in page
    entries = client.get("/api/audit", params={"area": "settings"}).json()["entries"]
    assert [(e["subject"], e["detail"]["new"]) for e in entries] == [
        ("Time zone", "Europe/Helsinki"),
        ("Host refresh", "30 */2 * * *"),
    ]
    r = _save(client, "*/5 * * * *", "Europe/Helsinki")
    assert r.status_code == 400 and "at least 15 minutes between" in r.text
    assert 'value="*/5 * * * *"' in r.text  # to correct it
    assert _save(client, "0 1 * * *", "Mars/Base").status_code == 400
    assert (system.host_refresh, system.time_zone) == ("30 */2 * * *", "Europe/Helsinki")
    with TestClient(create_app(settings)) as again:
        kept = again.app.state.runtime.system  # type: ignore[attr-defined]
        assert (kept.host_refresh, kept.time_zone) == ("30 */2 * * *", "Europe/Helsinki")
    _save(client, " ")
    assert system.host_refresh == "0 1 * * *"


async def test_refresh_runs_when_due_and_after_a_change() -> None:
    class System:
        due = timedelta(days=1)

        def next_host_refresh(self) -> datetime:
            return datetime.now(UTC) + self.due

    ran = asyncio.Event()
    runs = 0

    class Access:
        async def test_all(self) -> dict[str, Any]:
            nonlocal runs
            runs += 1
            if runs == 1:
                raise RuntimeError("a failure does not end the schedule")
            System.due = timedelta(days=1)
            ran.set()
            return {}

    refresh = HostRefresh(System(), Access())  # type: ignore[arg-type]
    refresh.start()
    await asyncio.sleep(0.05)
    assert runs == 0
    System.due = timedelta(milliseconds=10)
    refresh.rescheduled()
    async with asyncio.timeout(5):
        await ran.wait()
    await refresh.stop()
    assert runs == 2


def test_duration() -> None:
    seconds = (59, 3599, 3600, 90000)
    assert [duration(s) for s in seconds] == ["0m", "59m", "1h 0m", "1d 1h"]


def test_theme(client: TestClient) -> None:
    from tests.conftest import READER_PASSWORD, login

    page = client.get("/").text
    assert 'data-theme="dark"' in page and "--accent: #f5b841; --on-accent: #1b1300;" in page
    csrf = csrf_from(client, "/settings/personalization")
    own = {"csrf": csrf, "mode": "light", "accent": "own", "accent_own": "4C8"}
    client.post("/settings/personalization", data=own)
    page = client.get("/settings/personalization").text
    assert 'data-theme="light"' in page and 'value="#44cc88"' in page
    system = client.app.state.runtime.system  # type: ignore[attr-defined]
    assert (system.mode, system.accent) == ("dark", "#f5b841")  # others keep the default
    r = client.post("/settings/personalization", data={**own, "accent_own": "blue"})
    assert "Enter the theme colour as hex" in r.text
    # The button makes them the default of those who chose none.
    client.post("/settings/personalization", data={**own, "default": "1"})
    assert (system.mode, system.accent) == ("light", "#44cc88")
    login(client, "reader", READER_PASSWORD)
    assert 'data-theme="light"' in client.get("/hosts").text
    csrf = csrf_from(client, "/settings/personalization")
    mine = {"csrf": csrf, "mode": "dark", "accent": "#5b9cf5", "default": "1"}
    client.post("/settings/personalization", data=mine)  # a reader: for themselves only
    assert 'data-theme="dark"' in client.get("/hosts").text
    assert (system.mode, system.accent) == ("light", "#44cc88")
