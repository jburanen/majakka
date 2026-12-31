"""Jobs that change a host or a plugin: what is read again after them, and when."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from majakka.core import refresh_after
from majakka.core.access import AccessMonitor, Known, Uptime
from majakka.core.jobs import JobKind
from majakka.core.models import Host
from majakka.core.plugins.linked import AffectedItem, Impact
from majakka.core.reboot import RebootError
from majakka.core.workflows import StepSpec, WorkflowSpec
from test_apt import FakeHost
from test_apt import host as host
from test_impact import docker as docker
from test_maintenance import _closed, _limit, _runtime
from test_maintenance import needs_reboot as needs_reboot
from test_msft_wu import HOST, Windows
from test_msft_wu import windows as windows

LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)
Started = list[tuple[str, str, list[str], str]]


class Boots:
    """When each host started, as it says at each look. The last one stays; None: no answer."""

    def __init__(self) -> None:
        self.of: dict[str, list[datetime | None]] = {}
        self.looks: list[str] = []

    async def read(self, access: AccessMonitor, host: Host) -> None:
        self.looks.append(host.id)
        answers = self.of.get(host.id, [None])
        since = answers.pop(0) if len(answers) > 1 else answers[0]
        if since:
            now = datetime.now(UTC)
            uptime = Uptime(seconds=int((now - since).total_seconds()), checked_at=now)
            old = access._known.get(host.id) or Known(connection=host.connection)
            access._known[host.id] = old.model_copy(update={"uptime": uptime})


@pytest.fixture
def boots(monkeypatch: pytest.MonkeyPatch) -> Boots:
    found = Boots()

    async def read(self: AccessMonitor, host: Host) -> None:
        await found.read(self, host)

    monkeypatch.setattr(AccessMonitor, "read_facts", read)
    return found


@pytest.fixture
def refreshes(client: TestClient, boots: Boots, monkeypatch: pytest.MonkeyPatch) -> Started:
    """What was started to read hosts again, in place of the jobs: plugin, action, hosts, why."""
    short = {"FIRST": 0, "EVERY": 0.01, "SETTLE": 0.01, "LIMIT": 30, "BLIND": 0.01}
    for name, value in short.items():
        monkeypatch.setattr(refresh_after, name, value)
    jobs = _runtime(client).jobs
    found: Started = []
    real = jobs.start_action

    async def start(
        plugin: str, action: str, hosts: Any = (), inputs: Any = None, **more: str
    ) -> Any:
        if not more.get("trigger"):
            return await real(plugin, action, hosts, inputs)
        found.append((plugin, action, [h.id for h in hosts], more["trigger"]))
        return "job"

    monkeypatch.setattr(jobs, "start_action", start)
    return found


@pytest.fixture
def real_refreshes() -> None:
    """The jobs themselves, see conftest.py."""


def _do(client: TestClient, run: Callable[[], Any]) -> str:
    """Start a job, and wait for it and for all that follows."""
    rt = _runtime(client)

    async def call() -> str:
        job = await run()
        while tasks := [*rt.jobs._tasks, *rt.refresh_after._tasks]:
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.sleep(0)
        return str(job)

    return client.portal.call(call)  # type: ignore[union-attr, no-any-return]


def _apt(client: TestClient, action: str, *hosts: str, **inputs: Any) -> str:
    rt = _runtime(client)
    chosen = [h for h in rt.inventory.all() if h.id in (hosts or ("t1",))]
    return _do(client, lambda: rt.jobs.start_action("apt", action, chosen, inputs))


def _submit(client: TestClient, kind: JobKind, **params: Any) -> str:
    return _do(client, lambda: _runtime(client).jobs.submit(kind, ["t1"], params, "admin"))


def _known(client: TestClient, id: str = "t1", since: datetime = LONG_AGO) -> None:
    """Its uptime was read before."""
    rt = _runtime(client)
    host = rt.inventory.get(id)
    assert host
    now = datetime.now(UTC)
    uptime = Uptime(seconds=int((now - since).total_seconds()), checked_at=now)
    rt.access._known[id] = Known(connection=host.connection, uptime=uptime)


def _second(client: TestClient) -> None:
    inventory = _runtime(client).inventory
    first = inventory._discovered["t1"]
    where = first.connection.model_copy(update={"address": "192.0.2.2"})
    inventory._discovered["t2"] = first.model_copy(
        update={"id": "t2", "name": "t2.example.lan", "connection": where}
    )


def _soon() -> datetime:
    """A start after the restart was asked for."""
    return datetime.now(UTC) + timedelta(minutes=1)


# ------------------------------------------------------------------ without a restart
def test_every_plugin_of_the_host_reads_it(
    client: TestClient, docker: None, host: FakeHost, refreshes: Started
) -> None:
    _apt(client, "autoremove")
    why = "After: Remove unneeded apt packages"
    assert sorted(refreshes) == [("apt", "list", ["t1"], why), ("docker", "read", ["t1"], why)]


@pytest.mark.parametrize(
    ("action", "inputs"),
    [("list", {}), ("check", {}), ("autoremove", {"dry_run": True}), ("apply", {"dry_run": True})],
)
def test_what_changes_nothing_starts_nothing(
    client: TestClient, host: FakeHost, refreshes: Started, action: str, inputs: dict[str, Any]
) -> None:
    _apt(client, action, **inputs)
    _submit(client, JobKind.PATCH_CHECK)
    _submit(client, JobKind.PATCH_APPLY, dry_run=True)
    assert refreshes == []


def test_a_refused_change_starts_nothing(
    client: TestClient, host: FakeHost, refreshes: Started
) -> None:
    _limit(client, _closed("all"))
    _apt(client, "autoremove")
    _submit(client, JobKind.PATCH_APPLY)
    _submit(client, JobKind.HOST_REBOOT)
    assert refreshes == [] and _runtime(client).jobs._changes == {}


def test_a_failed_change_counts(
    client: TestClient, host: FakeHost, refreshes: Started, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> Any:
        raise RuntimeError("oops")

    monkeypatch.setattr(_runtime(client).plugins.get("apt"), "run_action", broken)
    _apt(client, "autoremove")
    assert [r[:3] for r in refreshes] == [("apt", "list", ["t1"])]


def test_updates_through_the_api(client: TestClient, host: FakeHost, refreshes: Started) -> None:
    _submit(client, JobKind.PATCH_APPLY)
    assert refreshes == [("apt", "list", ["t1"], "After: Apply updates")]


def test_once_for_all_hosts_and_steps(
    client: TestClient, host: FakeHost, refreshes: Started
) -> None:
    _second(client)
    _apt(client, "autoremove", "t1", "t2")
    assert [r[:3] for r in refreshes] == [("apt", "list", ["t1", "t2"])]
    refreshes.clear()
    rt = _runtime(client)
    steps = [StepSpec(plugin="apt", action="autoremove", hosts=[h]) for h in ("t1", "t2", "t1")]

    async def run() -> str:
        made = await rt.workflows.create(WorkflowSpec(name="Tidy", steps=steps))
        return await rt.jobs.run_workflow(made, "admin")

    _do(client, run)
    assert refreshes == [("apt", "list", ["t1", "t2"], "After: Workflow: Tidy")]


def test_a_plugin_without_hosts_reads_itself(
    client: TestClient, refreshes: Started, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt = _runtime(client)
    monkeypatch.setattr(rt.plugins.get("oxidized"), "can_refresh", lambda: True)
    _do(client, lambda: rt.jobs.start_action("oxidized", "reload"))
    assert [r[:3] for r in refreshes] == [("oxidized", "list", [])]


def test_the_refresh_is_a_job_of_the_system_and_starts_no_other(
    client: TestClient, host: FakeHost, real_refreshes: None
) -> None:
    before = len(client.get("/api/jobs").json())
    changed = _apt(client, "autoremove")
    jobs = client.get("/api/jobs").json()
    assert len(jobs) == before + 2
    read = next(j for j in jobs if j["id"] != changed)
    assert read["requested_by"] == "system" and read["status"] == "succeeded"
    assert read["params"]["trigger"] == "After: Remove unneeded apt packages"
    assert "After: Remove unneeded apt packages" in client.get(f"/jobs/{read['id']}").text


# ------------------------------------------------------------------ restarts
def test_a_restarted_host_is_read_once_it_is_back(
    client: TestClient, host: FakeHost, refreshes: Started, boots: Boots
) -> None:
    _known(client)
    # Still up, down, and back.
    boots.of["t1"] = [LONG_AGO, LONG_AGO, None, None, _soon()]
    _submit(client, JobKind.HOST_REBOOT)
    assert refreshes == [("apt", "list", ["t1"], "After: Reboot host")]
    assert len(boots.looks) == 6  # and once more, a while after it was back
    assert _runtime(client).refresh_after.waiting() == []


def test_a_restart_after_updates(
    client: TestClient, needs_reboot: FakeHost, refreshes: Started, boots: Boots
) -> None:
    _known(client)
    for run in (
        lambda: _apt(client, "apply", allow_reboot=True),
        lambda: _submit(client, JobKind.PATCH_APPLY, allow_reboot=True),
    ):
        refreshes.clear()
        boots.looks.clear()
        boots.of["t1"] = [LONG_AGO, None, _soon()]
        run()
        assert [r[:3] for r in refreshes] == [("apt", "list", ["t1"])]  # not before it too
        assert len(boots.looks) == 4


def test_hosts_that_ran_on_it_are_read_too(
    client: TestClient,
    host: FakeHost,
    refreshes: Started,
    boots: Boots,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _second(client)
    _known(client)
    _known(client, "t2")

    async def of(_: Host) -> Impact:
        vm = AffectedItem(kind="virtual machine", name="t2", plugin="proxmox", host="t2")
        return Impact(items=(vm,))

    monkeypatch.setattr(_runtime(client).jobs._impact, "of", of)
    boots.of = {"t1": [_soon()], "t2": [None, None, None, _soon()]}
    _submit(client, JobKind.HOST_REBOOT)
    assert [r[:3] for r in refreshes] == [("apt", "list", ["t1"]), ("apt", "list", ["t2"])]


def test_a_failed_reboot_is_not_waited_for(
    client: TestClient, host: FakeHost, refreshes: Started, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(_: Host) -> None:
        raise RebootError("no")

    monkeypatch.setattr(_runtime(client).jobs, "_reboot", refuse)
    _submit(client, JobKind.HOST_REBOOT)
    assert refreshes == []


def test_windows_that_restarts_twice(
    client: TestClient, windows: Windows, refreshes: Started, boots: Boots
) -> None:
    assert client.post("/api/hosts", json=HOST).status_code == 201
    _known(client, "win1")
    rt = _runtime(client)
    host = rt.inventory.get("win1")
    assert host
    _do(client, lambda: rt.jobs.start_action("msft_wu", "list", [host]))
    first, second = _soon(), _soon() + timedelta(minutes=5)
    # Back, gone again while it finishes the updates, back, and then it stays.
    boots.of["win1"] = [LONG_AGO, None, first, None, first, second, second]
    inputs = {"mode": "all", "allow_reboot": True}
    _do(client, lambda: rt.jobs.start_action("msft_wu", "apply", [host], inputs))
    assert windows.restarted
    assert [r[:3] for r in refreshes] == [("msft_wu", "list", ["win1"])]
    assert len(boots.looks) == 8


def test_a_host_that_does_not_come_back(
    client: TestClient,
    host: FakeHost,
    refreshes: Started,
    boots: Boots,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(refresh_after, "LIMIT", 0.2)
    _known(client)
    boots.of["t1"] = [None]
    _submit(client, JobKind.HOST_REBOOT)
    assert refreshes == [] and _runtime(client).refresh_after.waiting() == []
    boots.of["t1"] = [LONG_AGO]  # someone cancelled the restart: it is there all the time
    _submit(client, JobKind.HOST_REBOOT)
    assert [r[:3] for r in refreshes] == [("apt", "list", ["t1"])]


def test_a_host_whose_uptime_is_not_known(
    client: TestClient, host: FakeHost, refreshes: Started, boots: Boots
) -> None:
    _submit(client, JobKind.HOST_REBOOT)
    assert boots.looks == [] and [r[:3] for r in refreshes] == [("apt", "list", ["t1"])]


def test_one_wait_for_each_host_until_majakka_stops(
    client: TestClient,
    host: FakeHost,
    refreshes: Started,
    boots: Boots,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(refresh_after, "FIRST", 60)
    _known(client)
    rt = _runtime(client)
    t1 = rt.inventory.get("t1")
    assert t1

    async def scenario() -> None:
        async def finished() -> None:
            while rt.jobs._tasks:
                await asyncio.gather(*rt.jobs._tasks)
            await asyncio.sleep(0.05)

        for _ in range(2):
            await rt.jobs.submit(JobKind.HOST_REBOOT, ["t1"], {}, "admin")
            await finished()
            assert rt.refresh_after.waiting() == ["t1"] and len(rt.refresh_after._tasks) == 1
        # Another change meanwhile: it is read when it is back.
        await rt.jobs.start_action("apt", "autoremove", [t1])
        await finished()
        assert refreshes == []
        began = time.monotonic()
        await rt.refresh_after.stop()
        assert time.monotonic() - began < 5 and rt.refresh_after.waiting() == []
        await rt.jobs.start_action("apt", "autoremove", [t1])
        await finished()

    client.portal.call(scenario)  # type: ignore[union-attr]
    assert refreshes == []
