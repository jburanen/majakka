"""The drawer to reboot a host: what it shows, who can open it, and the job that it starts."""

from __future__ import annotations

from typing import Any, cast
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from fastapi.testclient import TestClient

from conftest import READER_PASSWORD, csrf_from, drawer_get, drawer_post, login
from majakka.core.access import AccessMonitor
from majakka.core.bootstrap import BootstrapService
from majakka.core.jobs import JobKind
from majakka.core.models import Connection, Host
from majakka.core.plugins import Button, DrawerContent, DrawerGroup, Text, reboot_href
from majakka.core.reboot import RebootError, Reboots
from majakka.core.transport import CommandResult, TransportFactory
from test_apt import FakeHost
from test_apt import host as host
from test_impact import STOPPED
from test_impact import docker as docker
from test_maintenance import _action, _closed, _limit, _restarts, _run, _runtime
from test_maintenance import needs_reboot as needs_reboot

URL = "/hosts/t1/reboot"


def _press(client: TestClient, url: str = URL) -> Any:
    r = drawer_post(client, url, {"csrf": csrf_from(client, "/hosts")})

    async def wait() -> None:
        for task in list(_runtime(client).jobs._tasks):
            await task

    client.portal.call(wait)  # type: ignore[union-attr]
    return r


def _last_job(client: TestClient) -> dict[str, Any]:
    return client.get("/api/jobs").json()[0]  # type: ignore[no-any-return]


def test_it_shows_what_stops_and_reboots(client: TestClient, docker: None, host: FakeHost) -> None:
    page = drawer_get(client, URL).text
    assert "Host reboot" in page and "1 Docker project, 3 Docker containers" in page
    for name in ("Shop", "web-app", "web-db", "watcher"):
        assert name in page
    assert "old-app" not in page  # it does not run
    assert _restarts(host) == []  # looking changes nothing
    assert "Started a job to reboot t1.example.lan" in _press(client).text
    assert _restarts(host) == ["shutdown -r +1 'majakka: reboot'"]
    job = _last_job(client)
    assert job["kind"] == "host.reboot" and job["results"]["t1"]["stopped"] == STOPPED
    assert "The restart also stopped 4 items" in client.get(f"/jobs/{job['id']}").text
    assert "host.reboot" in client.get("/logs?log=activity").text


def test_nothing_is_known_to_run_on_it(client: TestClient, host: FakeHost) -> None:
    assert "No plugin knows of anything" in drawer_get(client, URL).text
    assert drawer_get(client, "/hosts/nope/reboot").status_code == 404


def test_plugins_open_it_for_their_hosts_only(client: TestClient, needs_reboot: FakeHost) -> None:
    host = needs_reboot
    href = reboot_href("apt", "t1")
    assert "/reboot" not in unquote(client.get("/dashboard/panels/apt/pending").text)
    _action(client, "check")
    assert parse_qs(urlsplit(href).query)["drawer"] == [f"{URL}?plugin=apt"]
    panel = client.get("/dashboard/panels/apt/pending").text
    assert (
        f'href="{href}"' in panel and 'title="A restart is needed. Reboot t1.example.lan"' in panel
    )
    assert drawer_get(client, f"{URL}?plugin=apt").status_code == 200
    r = client.get(f"{URL}?plugin=apt", follow_redirects=False)  # without the script
    assert r.headers["location"] == href
    _press(client, f"{URL}?plugin=apt")
    assert _last_job(client)["params"]["plugin"] == "apt" and len(_restarts(host)) == 1
    # One that does not use the host, and one that is not there.
    for other in ("docker", "nope"):
        assert drawer_get(client, f"{URL}?plugin={other}").status_code == 404
        assert _press(client, f"{URL}?plugin={other}").status_code == 404
        assert "not set to use" in _run(client, JobKind.HOST_REBOOT, plugin=other)["error"]
    assert len(_restarts(host)) == 1


@pytest.mark.parametrize("scope", ["reboots", "all"])
def test_it_waits_for_the_window(client: TestClient, host: FakeHost, scope: str) -> None:
    _limit(client, _closed(scope))
    page = drawer_get(client, URL).text
    assert "Outside the maintenance window" in page and "disabled" in page
    assert _press(client).status_code == 400
    assert "Outside the maintenance window" in _run(client, JobKind.HOST_REBOOT)["error"]
    assert _restarts(host) == []


def test_the_job_says_what_went_wrong(client: TestClient, host: FakeHost) -> None:
    assert not _run(client, JobKind.HOST_REBOOT, dry_run=True)["ok"]  # never a real one instead
    assert _restarts(host) == []
    host.answers["shutdown"] = CommandResult(1, "", "sudo: a password is required")
    result = _run(client, JobKind.HOST_REBOOT)
    assert not result["ok"] and "sudo: a password is required" in result["error"]


def test_readers_cannot(reader_client: TestClient) -> None:
    assert drawer_get(reader_client, URL).status_code == 403
    assert "/reboot" not in reader_client.get("/hosts").text


def test_readers_see_that_it_is_needed(client: TestClient, needs_reboot: FakeHost) -> None:
    _action(client, "check")
    login(client, "reader", READER_PASSWORD)
    panel = client.get("/dashboard/panels/apt/pending").text
    assert 'title="A restart is needed"' in panel and "/reboot" not in unquote(panel)


async def test_windows_and_hosts_without_a_login() -> None:
    fake = FakeHost()
    can = True

    class Any_:
        async def open(self, host: Host) -> FakeHost:
            return fake

        def can_test(self, host: Host) -> bool:
            return can

        def kind(self, host: Host) -> str | None:
            return None if host.os_type == "other" else host.os_type

    it = Any_()
    reboots = Reboots(
        cast(TransportFactory, it), cast(AccessMonitor, it), cast(BootstrapService, it)
    )
    win = Host(id="w", name="w", os_type="windows", connection=Connection(address="192.0.2.9"))
    await reboots.reboot(win)
    assert fake.changes[0].startswith("shutdown.exe /r /t 60")
    assert not reboots.possible(win.model_copy(update={"os_type": "other"}))
    can = False
    with pytest.raises(RebootError, match="cannot sign in"):
        await reboots.reboot(win)


def test_a_button_does_one_thing() -> None:
    assert Button(reboot="t1", label="Reboot").reboot == "t1"
    with pytest.raises(ValueError, match="needs an action"):
        Button(reboot="t1", action="check", label="Reboot")
    with pytest.raises(ValueError, match="no question"):
        Button(reboot="t1", confirm="Sure?", label="Reboot")
    with pytest.raises(ValueError, match="open no other drawer"):
        DrawerContent(
            columns=[[DrawerGroup(title="G", parts=[Text(text="x")])]],
            save=Button(reboot="t1", label="Reboot"),
        )
