"""The dashboard panels Last patched and Failures, from the results of jobs."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from majakka.core.db import JobRecord
from majakka.core.plugins import ActionSpec

NOW = datetime.now(UTC)
OK, BAD = {"ok": True, "message": "Done."}, {"ok": False, "message": "No <b>space</b> left."}


def _job(id: str, days: float, status: str = "succeeded", **fields: Any) -> JobRecord:
    at = NOW - timedelta(days=days)
    return JobRecord(id=id, status=status, created_at=at, finished_at=at, **fields)


def _run(
    id: str, days: float, plugin: str, action: str, hosts: dict[str, Any], **more: Any
) -> JobRecord:
    """A job that a plugin started, or a workflow with one step."""
    inputs, kind = more.pop("inputs", {}), more.pop("kind", "plugin.run")
    step = {"plugin": plugin, "action": action, "hosts": list(hosts), "inputs": inputs}
    params = {"title": action, "workflow": {"name": "Flow"}, "hosts": list(hosts), "steps": [step]}
    results = {"steps": [{"name": f"Run {action}", "status": "", "hosts": hosts}]}
    return _job(id, days, kind=kind, params=params, results=results, **more)


def _add(client: TestClient, *jobs: JobRecord) -> None:
    async def add() -> None:
        async with client.app.state.runtime.db.session() as s:  # type: ignore[attr-defined]
            s.add_all(jobs)
            await s.commit()

    client.portal.call(add)  # type: ignore[union-attr]


def _rows(client: TestClient, panel: str) -> list[str]:
    r = client.get(f"/dashboard/panels/_core/{panel}")
    assert r.status_code == 200
    return re.findall(r"<tr.*?</tr>", r.text.split("<tbody", 1)[1], re.S)


@pytest.fixture
def two_hosts(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    (t1,) = rt.inventory.all()
    hosts = [
        t1.model_copy(update={"id": "a", "name": "web-a"}),
        t1.model_copy(update={"id": "b", "name": "web-b"}),
    ]
    use = {"a": ["apt", "docker"], "b": ["apt", "msft_dns"]}
    monkeypatch.setattr(rt.inventory, "all", lambda: hosts)
    monkeypatch.setattr(rt.inventory, "get", lambda i: next((h for h in hosts if h.id == i), None))
    monkeypatch.setattr(rt.host_use, "plugins_for", lambda h: use[h.id])
    return client


def test_last_patched_counts_updates_of_every_plugin(two_hosts: TestClient) -> None:
    _add(
        two_hosts,
        _run("old", 9, "apt", "apply", {"a": OK, "b": OK}),
        _run("new", 5, "apt", "apply", {"a": OK, "b": BAD}, status="partial"),
        _run("sim", 1, "apt", "apply", {"a": OK, "b": OK}, inputs={"dry_run": True}),
        _run("read", 1, "apt", "check", {"a": OK, "b": OK}),
        _run("other", 1, "docker", "restart", {"a": OK}),
        _run("flow", 3, "docker", "pull", {"a": OK}, kind="workflow.run"),
    )
    rows = _rows(two_hosts, "last_patched")
    found = [
        (re.search(r"web-[ab]", r)[0], re.search(r"/jobs/(\w+)", r)[1])  # type: ignore[index]
        for r in rows
    ]
    assert found == [("web-b", "old"), ("web-a", "new"), ("web-a", "flow")]
    assert "Apt Packages" in rows[0] and "Docker" in rows[2]


def test_last_patched_without_a_job(two_hosts: TestClient) -> None:
    result = {"ok": True, "plugin": "apt", "result": {}}
    params = {"hosts": ["a"]}
    _add(two_hosts, _job("api", 2, kind="patch.apply", params=params, results={"a": result}))
    rows = _rows(two_hosts, "last_patched")
    assert len(rows) == 3 and "/jobs/api" in rows[2]
    assert all("No job on record" in r for r in rows[:2])


def test_last_patched_without_hosts(two_hosts: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = two_hosts.app.state.runtime  # type: ignore[attr-defined]
    monkeypatch.setattr(rt.host_use, "plugins_for", lambda h: [])
    page = two_hosts.get("/dashboard/panels/_core/last_patched").text
    assert "No host is used by a plugin that installs updates yet." in page


def test_failures_say_where_and_why(two_hosts: TestClient) -> None:
    assert "Nothing failed" in two_hosts.get("/dashboard/panels/_core/failures").text
    checked = {"a": {"ok": True, "pending": []}, "b": {"ok": False, "error": "no route"}}
    _add(
        two_hosts,
        _run("step", 1, "docker", "pull", {"a": BAD, "b": OK}, status="partial"),
        _job("check", 2, "partial", kind="patch.check", params={}, results=checked),
        _job("cut", 3, "failed", kind="plugin.run", params={"title": "Cut"}, error="Restarted"),
        _run("gone", 30, "apt", "apply", {"a": BAD}, status="failed"),
        _run("fine", 1, "apt", "apply", {"a": OK}),
    )
    rows = _rows(two_hosts, "failures")
    assert [re.search(r"/jobs/(\w+)", r)[1] for r in rows] == ["step", "check", "cut"]  # type: ignore[index]
    assert "web-a" in rows[0] and "Run pull" in rows[0] and "Docker" in rows[0]
    assert "<b>space" not in rows[0] and "No <b>space</b> left." in unescape(rows[0])
    assert "web-b" in rows[1] and "no route" in rows[1]
    assert "No host" in rows[2] and "Restarted" in rows[2]


def test_only_actions_that_change_hosts_install_updates() -> None:
    ActionSpec(short_name="apply", name="Apply", uses_hosts=True, patches=True)
    for wrong in ({}, {"uses_hosts": True, "reads_only": True}):
        with pytest.raises(ValidationError, match="changes hosts"):
            ActionSpec(short_name="apply", name="Apply", patches=True, **wrong)


def test_the_status_of_jobs_that_have_not_ended(two_hosts: TestClient) -> None:
    """The blue circle, which turns. The clock is for jobs that are planned."""
    _add(
        two_hosts,
        _run("now", 1, "apt", "check", {"a": OK}, status="running"),
        _run("next", 1, "apt", "check", {"a": OK}, status="queued"),
        _run("done", 1, "apt", "check", {"a": OK}),
    )
    done = {
        "/dashboard/panels/_core/jobs": 'class="status ok">',
        "/dashboard/panels/_core/job_list": 'class="status ok" role="img" title="succeeded"',
    }
    for path, ended in done.items():
        page = two_hosts.get(path).text
        for status in ("running", "queued"):
            assert f'class="status running" role="img" title="{status}"' in page, path
        assert ended in page, path
