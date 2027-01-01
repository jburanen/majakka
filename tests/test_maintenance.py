"""The maintenance window of a host: when it is open, what waits for it, and setting it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import drawer_get
from majakka.core.events import EventBus
from majakka.core.jobs import JobKind
from majakka.core.maintenance import MaintenanceWatch, describe, is_open
from majakka.core.models import (
    Connection,
    Event,
    Host,
    MaintenanceScope,
    MaintenanceWindow,
    PatchOptions,
    PatchResult,
)
from test_apt import DONE, STATE, FakeHost, _plugin
from test_apt import host as host
from test_hosts import FORM, WEB01, _audit, _post, _runtime

SAT, SUN = 5, 6
FORM_WINDOW: dict[str, Any] = {
    "window": "yes",
    "window_days": ["5", "6"],
    "window_start": "22:00",
    "window_end": "02:00",
    "window_applies_to": "all",
}


def _window(start: str, end: str, *days: int, **more: Any) -> MaintenanceWindow:
    return MaintenanceWindow(days=list(days), start=start, end=end, **more)


def _closed(scope: str = "reboots") -> MaintenanceWindow:
    """One that is not open now, nor soon, whenever the test runs."""
    day = (datetime.now(UTC) + timedelta(days=3)).weekday()
    return _window("10:00", "11:00", day, applies_to=scope)


@pytest.mark.parametrize(
    ("window", "at", "expected"),
    [
        # 2026-01-03 is a Saturday.
        (_window("02:00", "04:00", SAT), "2026-01-03T02:00", True),
        (_window("02:00", "04:00", SAT), "2026-01-03T03:59", True),
        (_window("02:00", "04:00", SAT), "2026-01-03T04:00", False),
        (_window("02:00", "04:00", SAT), "2026-01-04T03:00", False),
        # Past midnight it is still Saturday's, and Friday's night is not.
        (_window("22:00", "02:00", SAT), "2026-01-03T23:00", True),
        (_window("22:00", "02:00", SAT), "2026-01-04T01:59", True),
        (_window("22:00", "02:00", SAT), "2026-01-03T01:00", False),
        (_window("22:00", "02:00", SUN), "2026-01-05T01:00", True),  # into Monday
        (_window("22:00", "02:00", SAT), "2026-01-03T12:00", False),
        # The same time twice is a whole day.
        (_window("06:00", "06:00", SAT), "2026-01-04T05:59", True),
        (_window("06:00", "06:00", SAT), "2026-01-04T06:00", False),
    ],
)
def test_when_it_is_open(window: MaintenanceWindow, at: str, expected: bool) -> None:
    assert is_open(window, "UTC", datetime.fromisoformat(at).replace(tzinfo=UTC)) is expected


def test_it_is_in_the_time_zone_of_majakka() -> None:
    window = _window("02:00", "04:00", SAT)
    at = datetime(2026, 1, 3, 1, 0, tzinfo=UTC)
    assert is_open(window, "Europe/Helsinki", at) and not is_open(window, "UTC", at)
    # In summer time it is another time in UTC.
    assert is_open(window, "Europe/Helsinki", datetime(2026, 7, 3, 23, 30, tzinfo=UTC))
    assert describe(window, "Europe/Helsinki") == "Sat 02:00 to 04:00 (Europe/Helsinki)"


def test_set_and_remove_it_on_the_host_form(client: TestClient) -> None:
    page = drawer_get(client, "/hosts/new").text
    assert 'name="window_applies_to" value="reboots" checked' in page
    assert _post(client, "/hosts/new", {**FORM, "name": "w1", **FORM_WINDOW}).status_code == 200
    host = _runtime(client).inventory.get("w1")
    assert host is not None and host.maintenance == _window(
        "22:00", "02:00", SAT, SUN, applies_to=MaintenanceScope.ALL
    )
    page = drawer_get(client, "/hosts/w1/edit").text
    assert 'name="window" value="yes" checked' in page
    assert 'name="window_applies_to" value="all" checked' in page
    assert 'name="window_start" value="22:00"' in page
    _post(client, "/hosts/w1/edit", {**FORM, "name": "w1", "window": "no"})
    host = _runtime(client).inventory.get("w1")
    assert host is not None and host.maintenance is None
    assert "maintenance" in _audit(client)[0][2]["changed_settings"]


@pytest.mark.parametrize(
    ("wrong", "problem"),
    [
        ({"window_days": []}, "Days: choose at least one"),
        ({"window_days": ["12"]}, "Days: 0 for Monday"),
        ({"window_start": "25:00"}, "Start:"),
        ({"window_end": ""}, "End:"),
    ],
)
def test_mistakes_are_named(client: TestClient, wrong: dict[str, Any], problem: str) -> None:
    r = _post(client, "/hosts/new", {**FORM, "name": "w2", **FORM_WINDOW, **wrong})
    assert r.status_code == 400 and problem in r.text
    assert 'name="window" value="yes" checked' in r.text  # what was entered stays


def test_the_api_has_it(client: TestClient) -> None:
    window = {"days": [6, 5, 5], "start": "01:00", "end": "03:00"}
    r = client.post("/api/hosts", json={**WEB01, "maintenance": window})
    assert r.status_code == 201, r.text
    host = _runtime(client).inventory.get(r.json()["id"])
    assert host is not None and host.maintenance == _window("01:00", "03:00", SAT, SUN)


# ------------------------------------------------------------------ jobs
def _limit(client: TestClient, window: MaintenanceWindow | None) -> None:
    """t1 comes from a file: set its window as if the file had it."""
    inventory = _runtime(client).inventory
    found = inventory._discovered["t1"]
    inventory._discovered["t1"] = found.model_copy(update={"maintenance": window})


def _run(client: TestClient, kind: JobKind, **params: Any) -> dict[str, Any]:
    rt = _runtime(client)

    async def run() -> str:
        job = await rt.jobs.submit(kind, ["t1"], params, "admin")
        for task in list(rt.jobs._tasks):
            await task
        return job

    job = client.portal.call(run)  # type: ignore[union-attr]
    assert client.get(f"/jobs/{job}").status_code == 200
    return client.get(f"/api/jobs/{job}").json()["results"]["t1"]  # type: ignore[no-any-return]


def _action(client: TestClient, action: str, **inputs: Any) -> dict[str, Any]:
    rt = _runtime(client)

    async def run() -> str:
        host = rt.inventory.get("t1")
        assert host is not None
        job = await rt.jobs.start_action("apt", action, [host], inputs)
        for task in list(rt.jobs._tasks):
            await task
        return job

    job = client.portal.call(run)  # type: ignore[union-attr]
    steps = client.get(f"/api/jobs/{job}").json()["results"]["steps"]
    return steps[0]["hosts"]["t1"]  # type: ignore[no-any-return]


@pytest.fixture
def needs_reboot(client: TestClient, host: FakeHost) -> FakeHost:
    host.state = STATE.replace("@@reboot\n", "@@reboot\nyes\n", 1)
    assert host.state != STATE and DONE
    return host


def _restarts(host: FakeHost) -> list[str]:
    return [c for c in host.changes if "shutdown" in c]


def test_a_restart_waits_for_the_window(client: TestClient, needs_reboot: FakeHost) -> None:
    _limit(client, _closed())
    result = _action(client, "apply", allow_reboot=True)
    assert result["ok"] and _restarts(needs_reboot) == []
    assert "A restart is required. It was not done: outside" in result["message"]
    assert any("dist-upgrade" in c for c in needs_reboot.changes)  # the updates did not wait
    result = _run(client, JobKind.PATCH_APPLY, allow_reboot=True)["result"]
    assert result["reboot_held"] and not result["rebooted"] and _restarts(needs_reboot) == []
    # Nobody wanted a restart: nothing was held.
    assert "not done" not in _action(client, "apply")["message"]
    # Open all the time.
    _limit(client, _window("00:00", "00:00", *range(7)))
    assert "Restarting." in _action(client, "apply", allow_reboot=True)["message"]
    assert len(_restarts(needs_reboot)) == 1
    _limit(client, None)
    assert _run(client, JobKind.PATCH_APPLY, allow_reboot=True)["result"]["rebooted"]


def test_a_window_for_all_jobs_stops_those_that_change_the_host(
    client: TestClient, host: FakeHost
) -> None:
    _limit(client, _closed("all"))
    for result in (_action(client, "apply"), _action(client, "autoremove")):
        assert not result["ok"] and "Outside the maintenance window of t1" in result["message"]
    assert "Outside the maintenance window" in _run(client, JobKind.PATCH_APPLY)["error"]
    assert host.changes == []
    _limit(client, _closed("reboots"))
    assert _action(client, "apply")["ok"]


def test_what_only_reads_runs_at_any_time(client: TestClient, host: FakeHost) -> None:
    _limit(client, _closed("all"))
    assert _action(client, "check")["ok"] and _action(client, "list")["ok"]
    assert _run(client, JobKind.PATCH_CHECK)["ok"]
    # Simulating changes nothing either.
    assert "Only simulated" in _action(client, "apply", dry_run=True)["message"]
    assert _run(client, JobKind.PATCH_APPLY, dry_run=True)["ok"]
    assert not _action(client, "apply", dry_run=False)["ok"]


def test_the_regular_refresh_may_always_read(
    client: TestClient, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also of a plugin from before reads_only."""
    manifest = _plugin(client).manifest
    actions = [a.model_copy(update={"reads_only": False}) for a in manifest.actions]
    monkeypatch.setattr(
        type(_plugin(client)), "manifest", manifest.model_copy(update={"actions": actions})
    )
    _limit(client, _closed("all"))
    assert _action(client, "list")["ok"] and not _action(client, "check")["ok"]


def test_which_actions_only_read(client: TestClient) -> None:
    """Every other one waits for the window: a new action must be added here on purpose."""
    found = {
        i: {a.short_name for a in p.instance.manifest.actions if a.reads_only}
        for i, p in _runtime(client).plugins.plugins.items()
    }
    assert {i: names for i, names in found.items() if names} == {
        "apt": {"check", "list", "search", "plan", "preview"},
        "docker": {"read", "logs", "scan"},
        "msft_dhcp": {"list"},
        "msft_dns": {"list", "read_zone", "check_zone", "check_entry", "compare_zone"},
        "msft_wu": {"check", "list"},
        "namecheap": {"read_records", "check_record", "compare_records"},
        "nginx": {"check_dns", "list"},
        "nginx_ui": {"list"},
        "npm": {"check", "logs", "download"},
        "oxidized": {"list"},
        "proxmox": {"list"},
        "restic": {"list"},
    }


def test_which_actions_install_updates(client: TestClient) -> None:
    """They count for the panel Last patched."""
    found = {
        i: {a.short_name for a in p.instance.manifest.actions if a.patches}
        for i, p in _runtime(client).plugins.plugins.items()
    }
    assert {i: names for i, names in found.items() if names} == {
        "apt": {"apply"},
        "docker": {"pull", "update"},
        "msft_wu": {"apply"},
    }


def test_a_plugin_that_does_not_ask_cannot_restart_either(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[PatchOptions] = []

    async def apply(host: Any, options: PatchOptions) -> PatchResult:
        seen.append(options)
        return PatchResult(host_id="t1", success=True, reboot_required=True)

    monkeypatch.setattr(_plugin(client), "apply", apply)
    _limit(client, _closed())
    assert _run(client, JobKind.PATCH_APPLY, allow_reboot=True)["result"]["reboot_held"]
    assert not seen[0].allow_reboot


# ------------------------------------------------------------------ when it begins
def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


async def _begins(window: MaintenanceWindow | None, *times: str, zone: str = "UTC") -> list[int]:
    """How many events there are after each of the times but the first."""
    bus = EventBus()
    seen: list[tuple[str, str | None]] = []

    async def note(event: Event) -> None:
        seen.append((event.type, event.host_id))

    bus.subscribe("host.", note)
    host = Host(id="a", name="a", connection=Connection(address="192.0.2.1"), maintenance=window)
    watch = MaintenanceWatch(lambda: [host], lambda: zone, bus)
    counts = []
    for since, until in pairwise(map(_at, times)):
        await watch.look(since, until)
        counts.append(len(seen))
    assert set(seen) <= {("host.maintenance", "a")}
    return counts


async def test_an_event_when_it_begins() -> None:
    night = _window("22:00", "02:00", SAT)
    times = ("2026-01-03T21:58", "2026-01-03T21:59", "2026-01-03T22:00", "2026-01-03T22:01")
    assert await _begins(night, *times, "2026-01-04T00:01") == [0, 1, 1, 1]
    assert await _begins(None, *times) == [0, 0, 0]
    # A window that is always open begins each day.
    whole = _window("00:00", "00:00", *range(7))
    days = ("2026-01-03T12:00", "2026-01-03T12:01", "2026-01-04T00:00", "2026-01-05T00:00")
    assert await _begins(whole, *days) == [0, 1, 2]


async def test_it_begins_once_when_the_clock_is_set_back_or_forward() -> None:
    zone = "Europe/Amsterdam"
    back = ("2026-10-25T00:29", "2026-10-25T00:30", "2026-10-25T01:00", "2026-10-25T01:30")
    assert await _begins(_window("02:30", "04:00", SUN), *back, zone=zone) == [1, 1, 1]
    # 02:30 is not there on that day: it is open from 03:00.
    ahead = ("2026-03-29T00:59", "2026-03-29T01:00", "2026-03-29T01:01")
    assert await _begins(_window("02:30", "04:00", SUN), *ahead, zone=zone) == [1, 1]
