"""Audit and activity log: what is recorded where, who may see it, retention and size."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from functools import partial
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from conftest import ADMIN_PASSWORD, csrf_from, login
from majakka import web
from majakka.core import logbook
from majakka.core.auth.models import RoleMapping
from majakka.core.auth.providers import ProviderType
from majakka.core.db import AuditRecord
from majakka.core.logbook import ACTIVITY_ACTIONS, AUDIT_ACTIONS, AuditLog
from majakka.core.models import Host, PatchOptions, PatchResult, PendingUpdate
from majakka.plugins.apt import AptPlugin


def _rt(c: TestClient) -> Any:
    return c.app.state.runtime  # type: ignore[attr-defined]


def _entries(c: TestClient, **params: Any) -> list[dict[str, Any]]:
    r = c.get("/api/audit", params=params)
    assert r.status_code == 200
    return r.json()["entries"]  # type: ignore[no-any-return]


def _activity(c: TestClient, **params: Any) -> list[dict[str, Any]]:
    r = c.get("/api/activity", params=params)
    assert r.status_code == 200
    return r.json()["entries"]  # type: ignore[no-any-return]


def _post(c: TestClient, path: str, page: str, data: dict[str, Any]) -> Any:
    return c.post(path, data={**data, "csrf": csrf_from(c, page)}, follow_redirects=False)


def _add_old_entries(c: TestClient, count: int, days: int) -> None:
    async def add() -> None:
        async with _rt(c).db.session() as s:
            at = datetime.now(UTC) - timedelta(days=days)
            s.add_all(
                AuditRecord(at=at, actor="old", action="user.edit", detail={}) for _ in range(count)
            )
            await s.commit()

    c.portal.call(add)  # type: ignore[union-attr]


def test_sign_ins_are_recorded(setup_client: TestClient) -> None:
    c = setup_client
    bad = {"username": "mallory", "password": "not-the-password"}
    _post(c, "/login", "/login", bad)
    login(c, "admin", ADMIN_PASSWORD)
    _post(c, "/logout", "/", {})
    login(c, "admin", ADMIN_PASSWORD)
    newest, logout, first, failed = _entries(c, area="auth")
    assert newest["action"] == "auth.login" and newest["actor"] == "admin"
    assert logout["action"] == "auth.logout" and logout["actor"] == "admin"
    assert first["detail"] == {"role": "administrator"} and first["client"] == "testclient"
    # The name typed at a failed sign-in is unproven, so it is not the actor.
    assert (failed["actor"], failed["subject"]) == ("anonymous", "mallory")
    assert failed["outcome"] == "failure"
    assert "not-the-password" not in str(failed)


def test_account_changes_name_the_user_and_hide_passwords(client: TestClient) -> None:
    c = client
    new = {"username": "bob", "password": "bob-password-123", "role": "read-only"}
    _post(c, "/settings/auth/users", "/settings/auth", new)
    change = {"role": "administrator", "password": "new-password-456"}
    _post(c, "/settings/auth/users/bob", "/settings/auth/users/bob", change)
    _post(c, "/settings/auth/users/bob/delete", "/settings/auth", {})
    deleted, updated, created = _entries(c, q="bob")
    assert [deleted["action"], updated["action"], created["action"]] == [
        "user.delete",
        "user.edit",
        "user.add",
    ]
    assert {e["actor"] for e in (deleted, updated, created)} == {"admin"}
    assert updated["detail"] == {"password": "changed", "role": "administrator"}
    assert "password-" not in str([updated, created])


def test_login_method_changes_never_show_secrets(client: TestClient) -> None:
    c, auth = client, _rt(client).auth

    def save(provider_id: int | None, secret: str) -> Any:
        return c.portal.call(  # type: ignore[union-attr]
            lambda: auth.save_provider(
                provider_id,
                type_=ProviderType.OIDC,
                name="Lab IdP",
                preset="generic",
                enabled=True,
                config={"discovery_url": "https://idp.example.lan/x", "client_id": "majakka"},
                new_secrets={"client_secret": secret},
                mapping=RoleMapping(administrator_groups=["lab-admins"]),
            )
        )

    rec = save(None, "first-secret")
    save(rec.id, "second-secret")
    updated, created = _entries(c, area="provider")
    assert created["detail"]["administrator_groups"] == ["lab-admins"]
    assert updated["detail"]["changed_settings"] == ["client_secret"]
    assert "-secret" not in str([created, updated])
    assert updated["actor"] == "system"  # not made through a request


def _settle(c: TestClient) -> None:
    async def settle() -> None:
        for task in list(_rt(c).jobs._tasks):
            await task

    c.portal.call(settle)  # type: ignore[union-attr]


def test_actions_on_hosts_are_in_the_activity_log_only(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client
    before = len(_entries(c))

    async def check(self: AptPlugin, host: Host) -> list[PendingUpdate]:
        return [PendingUpdate(package="curl")]

    async def apply(self: AptPlugin, host: Host, options: PatchOptions) -> PatchResult:
        raise RuntimeError("no route")

    monkeypatch.setattr(AptPlugin, "check", check)
    monkeypatch.setattr(AptPlugin, "apply", apply)
    r = c.post("/api/jobs", json={"kind": "patch.check", "hosts": ["t1"]})
    _settle(c)
    c.post("/api/jobs", json={"kind": "patch.apply", "hosts": ["t1"], "params": {"dry_run": True}})
    _settle(c)
    c.post("/api/hosts/refresh")
    job = r.json()["job_id"]
    refresh, applied, _, checked, started = _activity(c)
    assert (started["action"], started["subject"], started["job_id"]) == (
        "job.start",
        "patch.check",
        job,
    )
    assert started["detail"] == {"hosts": ["t1"]}
    # Named after the plugin that did it, for each host.
    assert (checked["action"], checked["host_id"], checked["subject"]) == (
        "apt.check",
        "t1",
        "t1.example.lan",
    )
    assert (checked["actor"], checked["outcome"], checked["job_id"]) == ("admin", "success", job)
    assert checked["detail"] == {"updates": 1}
    assert (applied["action"], applied["outcome"]) == ("apt.apply", "failure")
    assert applied["detail"] == {"dry_run": True, "reason": "RuntimeError('no route')"}
    assert (refresh["action"], refresh["detail"]) == ("inventory.refresh", {"hosts": 1})
    assert len(_entries(c)) == before

    assert {e["action"] for e in _activity(c, host="t1")} == {"apt.check", "apt.apply"}
    page = c.get("/logs?host=t1").text
    assert "<code>apt.check</code>" in page and "Check for apt updates" in page
    assert f'href="/jobs/{job}?from=/logs%3Fhost%3Dt1"' in page
    assert "job.start</code>" not in page
    assert (
        '<a href="/logs">Logs</a>' in page
        and 'Host <span class="name">t1.example.lan</span>' in page
    )  # back to all hosts


def test_the_host_of_a_job_is_in_the_host_column(client: TestClient) -> None:
    def row(**entry: Any) -> str:
        client.portal.call(partial(_rt(client).activity.record, **entry))  # type: ignore[union-attr]
        page = client.get("/logs?log=activity").text
        cells = page[page.index("<tbody>") :].split("<td")[5:8]  # host, details, job
        return " ".join("".join(cells).split())

    start: Any = {"action": "job.start", "subject": "apt.check", "job": "j-1"}
    one = row(**start, detail={"hosts": ["t1"], "dry_run": True})
    assert '<a href="/logs?host=t1">t1.example.lan</a>' in one
    assert "action:</span> apt.check" in one and "dry run:</span> yes" in one
    assert "hosts:" not in one
    two = row(**start, detail={"hosts": ["t1", "gone"]})
    assert 'href="/jobs/j-1?from=/logs%3Flog%3Dactivity" title="Show the hosts">2</a>' in two
    run = row(action="workflow.run", subject="Nightly", job="j-2", detail={"hosts": ["gone"]})
    assert "workflow:</span> Nightly" in run and ">gone</a>" in run
    assert "> 3</td>" in row(action="inventory.refresh", detail={"hosts": 3}).replace(">3", "> 3")


def test_links_back(client: TestClient) -> None:
    job = client.post("/api/jobs", json={"kind": "patch.check", "hosts": ["t1"]}).json()["job_id"]
    _settle(client)

    def back(address: str) -> str:
        page = client.get(f"/jobs/{job}", params={"from": address} if address else {}).text
        return page.partition('<h1 class="crumbs">')[2].partition("<span")[0]

    assert back("") == '<a href="/jobs">Jobs</a>'
    assert back("/logs?q=a&area=job") == '<a href="/logs?q=a&amp;area=job">Logs</a>'
    assert back("/") == '<a href="/">Dashboard</a>'
    page = "/plugins/apt/hosts/t1"
    assert back(page) == f'<a href="{page}">Apt Packages</a>'
    for other in ("https://evil.example/logs", "//evil.example/jobs", "/nope", "javascript:a"):
        assert back(other) == '<a href="/jobs">Jobs</a>'
    page = client.get(f"/jobs/{job}").text
    assert '<span class="tag">t1.example.lan</span>' in page
    assert '<a href="/hosts">Hosts</a>' in client.get("/hosts/new").text
    assert '<a href="/settings/auth">Authentication</a>' in client.get("/settings/auth/add").text
    page = client.get("/plugins/apt/settings?from=/plugins/apt").text
    assert '<a href="/plugins/apt">Apt Packages</a>' in page and "</span>Settings</h1>" in page


def test_a_host_no_plugin_can_patch_is_logged(client: TestClient) -> None:
    client.put("/api/plugins/apt/tag", json={"tag": None})
    client.post("/api/jobs", json={"kind": "patch.check", "hosts": ["t1"]})
    _settle(client)
    entry = _activity(client)[0]
    assert (entry["action"], entry["outcome"]) == ("patch.check", "failure")
    assert "No patch plugin" in entry["detail"]["reason"]


def test_plugins_can_record_their_own_actions(client: TestClient) -> None:
    plugin = _rt(client).plugins.get("apt")
    host = _rt(client).inventory.get("t1")
    call = client.portal.call  # type: ignore[union-attr]
    call(lambda: plugin.ctx.record("check", host, success=False, reason="offline"))
    entry = _activity(client)[0]
    assert (entry["action"], entry["actor"], entry["host_id"]) == ("apt.check", "system", "t1")
    assert (entry["outcome"], entry["detail"]) == ("failure", {"reason": "offline"})
    with pytest.raises(ValueError, match="actions"):
        call(lambda: plugin.ctx.record("format_disk"))


def test_every_core_action_has_a_short_name(client: TestClient) -> None:
    for action in (*AUDIT_ACTIONS, *ACTIVITY_ACTIONS):
        assert re.fullmatch(r"[a-z]+\.[a-z_]+", action)
    package = Path(logbook.__file__).parents[1]
    source = "".join(
        f.read_text(encoding="utf-8")
        for f in package.rglob("*.py")
        # Plugins record their own actions, named in their manifests.
        if "migrations" not in f.parts and package / "plugins" not in f.parents
    )
    recorded = set(re.findall(r"\.record\(\s*\"([^\"]+)\"", source))
    assert recorded and recorded <= AUDIT_ACTIONS.keys() | ACTIVITY_ACTIONS.keys()


def test_readers_see_activity_without_addresses(reader_client: TestClient) -> None:
    c = reader_client
    _rt(c)
    c.portal.call(lambda: _rt(c).activity.record("inventory.refresh"))  # type: ignore[union-attr]
    assert "client" not in _activity(c)[0]
    c.portal.call(lambda: _rt(c).audit.record("host.add", "secret-box"))  # type: ignore[union-attr]
    for query in ("", "?log=audit", "?log=audit&log=activity", "?q=secret-box", "?audit_before=99"):
        page = c.get(f"/logs{query}").text
        assert "inventory.refresh" in page or "q=" in query
        assert "secret-box</td>" not in page and "host.add" not in page, query
        assert "Audit" not in page and 'data-column="Address"' not in page
        assert "/settings/logging" not in page


def _save_days(c: TestClient, **days: str) -> Response:
    data = {"csrf": csrf_from(c, "/settings/logging"), **days}
    return c.post("/settings/logging", data=data)


def test_activity_has_its_own_retention(client: TestClient) -> None:
    c = client
    _save_days(c, activity_days="30")
    assert c.get("/api/activity").json()["retention_days"] == 30
    assert c.get("/api/audit").json()["retention_days"] == 90
    entry = _entries(c, area="settings")[0]
    assert entry["subject"] == "Activity log retention (days)"


def test_page_needs_administrator(reader_client: TestClient) -> None:
    c = reader_client
    assert c.get("/api/audit").status_code == 403
    assert c.post("/settings/logging", data={"audit_days": "1"}).status_code == 403
    assert c.get("/settings/logging").status_code == 403


def test_search_and_paging(client: TestClient) -> None:
    c = client
    _add_old_entries(c, 120, days=1)
    first = c.get("/logs?log=audit&area=user&q=OLD").text
    assert first.count("<td>old</td>") == 100 and ">Older entries<" in first
    last_id = _entries(c, area="user", q="old", limit=100)[-1]["id"]
    second = c.get(f"/logs?log=audit&area=user&q=old&audit_before={last_id}").text
    assert second.count("<td>old</td>") == 20 and ">Older entries<" not in second
    # Wildcards are searched for literally.
    assert _entries(c, q="%") == []


def test_both_logs_on_one_page(client: TestClient) -> None:
    c, rt = client, _rt(client)
    call = c.portal.call  # type: ignore[union-attr]
    for i in range(130):
        book = rt.activity if i % 3 else rt.audit
        call(partial(book.record, "inventory.refresh" if i % 3 else "host.add", subject=f"n{i}"))

    def names(page: str) -> list[int]:
        return [int(n) for n in re.findall(r"<td>n(\d+)</td>", page)]

    page = c.get("/logs").text
    older = re.search(r'<a href="([^"]+)">Older entries', page)
    assert older
    rest = c.get(unescape(older[1])).text
    assert names(page) + names(rest) == [*range(129, -1, -1)]  # none twice, and none left out
    assert set(names(c.get("/logs?log=audit").text)) == {i for i in range(130) if i % 3 == 0}
    assert all(i % 3 for i in names(c.get("/logs?log=activity").text))
    assert len(names(c.get("/logs?log=activity&log=audit").text)) == 100
    assert 'value="audit" checked' in c.get("/logs?log=audit").text
    for old, new in (("/audit?q=x", "/logs?log=audit&q=x"), ("/activity", "/logs?log=activity")):
        assert c.get(old, follow_redirects=False).headers["location"] == new


def test_retention(client: TestClient) -> None:
    c, audit = client, _rt(client).audit
    _add_old_entries(c, 3, days=40)
    assert c.portal.call(audit.purge) == 0  # type: ignore[union-attr]  # default: 90 days
    for bad in ("-1", "99999", "soon", ""):
        r = _save_days(c, audit_days=bad)
        assert r.status_code == 400 and "Audit log: enter a number of days from 0 to 3650" in r.text
    assert "3 old log entries deleted" in _save_days(c, audit_days="30").text
    assert _entries(c, q="old") == []
    changed = _entries(c, area="settings")[0]
    assert changed["detail"] == {"old": 90, "new": 30, "entries_deleted": 3}
    # 0 keeps everything.
    _save_days(c, audit_days="0")
    _add_old_entries(c, 1, days=3000)
    assert c.portal.call(audit.purge) == 0  # type: ignore[union-attr]


def test_size_grows_with_the_log(client: TestClient) -> None:
    c = client
    before = c.get("/api/audit").json()
    _add_old_entries(c, 2000, days=1)
    after = c.get("/api/audit").json()
    assert after["total_entries"] == before["total_entries"] + 2000
    assert after["size_bytes"] > before["size_bytes"] + 2000 * 50
    stats = c.portal.call(_rt(c).audit.stats)  # type: ignore[union-attr]
    assert stats.database_size > stats.size > 0
    page = c.get("/logs").text
    assert "Activity log: size on disk" in page and "Audit log: size on disk" in page
    assert ("estimated" in page) is not stats.size_exact


def test_failed_write_does_not_break_the_action(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit: AuditLog = _rt(client).audit

    def broken() -> Any:
        raise OSError("disk full")

    class BrokenDatabase:
        session = staticmethod(broken)

    monkeypatch.setattr(audit, "_db", BrokenDatabase())
    assert client.post("/api/hosts/refresh").status_code == 200
    monkeypatch.undo()


def test_times_are_marked_for_the_browsers_time_zone(client: TestClient) -> None:
    page = client.get("/logs").text
    # UTC for the script to convert, and as readable text without it.
    times = re.findall(r'<time datetime="([^"]+)" data-local-time>([^<]+)</time>', page)
    assert len(times) >= 2  # the oldest entry, and each row
    for machine, text in times:
        assert datetime.fromisoformat(machine).strftime("%Y-%m-%d %H:%M:%S UTC") == text


def test_no_page_shows_utc_to_the_browser(client: TestClient) -> None:
    """Every time is marked for majakka.js, in texts and in tooltips."""
    host = {"name": "box", "address": "192.0.2.10", "os_type": "linux", "ping": True, "tags": []}
    settings = {"username": "majakka", "auth": "password", "password": "CHANGEME"}
    assert client.post("/api/hosts", json={**host, "settings": settings}).status_code < 300
    client.portal.call(_rt(client).pings.check_all)  # type: ignore[union-attr]
    time = r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d"
    shown = 0
    for path in ("/hosts", "/settings/auth", "/logs"):
        r = client.get(path)
        assert r.status_code == 200
        marked = r"<time [^>]*data-local-time>[^<]*</time>|<[^>]* data-local-title>"
        shown += len(re.findall(time, r.text))
        assert not re.search(time, re.sub(marked, "", r.text)), path
    assert shown


def test_templates_do_not_format_times_themselves() -> None:
    templates = Path(web.__file__).parent / "templates"
    for file in templates.rglob("*.html"):
        text = file.read_text(encoding="utf-8")
        assert ".strftime(" not in text, file.name
        if re.search(r"\| *utc\b", text):
            assert "data-local-title" in text, file.name


def test_the_logging_page_shows_sizes(client: TestClient) -> None:
    page = client.get("/settings/logging").text
    for title in ("Activity log: size on disk", "Audit log: size on disk", "Jobs: size on disk"):
        assert title in page
    assert "Whole database" in page and 'name="job_days"' in page and 'value="0"' in page
    general = client.get("/settings/general").text
    assert 'name="log_level"' not in general and 'name="audit_days"' not in general
    assert 'name="session_hours"' not in general
    assert 'name="session_hours"' in client.get("/settings/auth").text


def test_jobs_have_their_own_retention(client: TestClient) -> None:
    from datetime import UTC, datetime, timedelta

    from majakka.core.db import JobRecord

    c = client
    old = datetime.now(UTC) - timedelta(days=40)

    async def add() -> None:
        async with _rt(c).db.session() as s:
            for job_id, status, at in (
                ("old", "succeeded", old),
                ("stuck", "running", old),  # never deleted while it runs
                ("new", "failed", datetime.now(UTC)),
            ):
                s.add(JobRecord(id=job_id, kind="patch.check", status=status, created_at=at))
            await s.commit()

    c.portal.call(add)  # type: ignore[union-attr]
    assert "jobs deleted" not in _save_days(c, job_days="0").text  # forever, as before
    assert "1 old jobs deleted." in _save_days(c, job_days="30").text
    assert c.get("/jobs/old").status_code == 404
    assert c.get("/jobs/stuck").status_code == c.get("/jobs/new").status_code == 200
    entry = _entries(c, area="settings")[0]
    assert entry["subject"] == "Jobs retention (days)" and entry["detail"]["jobs_deleted"] == 1
    assert "Jobs: enter a number of days" in _save_days(c, job_days="99999").text


def test_jobs_cut_off_by_a_restart_are_failed(client: TestClient) -> None:
    from majakka.core.db import JobRecord
    from majakka.core.jobs import INTERRUPTED

    c = client
    steps = [{"status": "succeeded"}, {"status": "running"}, {"status": "queued"}]

    async def add() -> None:
        async with _rt(c).db.session() as s:
            for job_id, status in (("q", "queued"), ("r", "running"), ("done", "succeeded")):
                s.add(JobRecord(id=job_id, kind="plugin.run", status=status, params={"title": "T"}))
            (await s.get(JobRecord, "r")).results = {"steps": steps}  # type: ignore[union-attr]
            await s.commit()

    async def restart() -> tuple[int, dict[str, JobRecord]]:
        count = await _rt(c).jobs.fail_interrupted()
        async with _rt(c).db.session() as s:
            return count, {j: await s.get(JobRecord, j) for j in ("q", "r", "done")}

    c.portal.call(add)  # type: ignore[union-attr]
    count, jobs = c.portal.call(restart)  # type: ignore[union-attr]
    assert count == 2
    for job_id in ("q", "r"):
        job = jobs[job_id]
        assert job.status == "failed" and job.error == INTERRUPTED and job.finished_at
    assert [st["status"] for st in jobs["r"].results["steps"]] == ["succeeded", "failed", "skipped"]
    assert jobs["done"].status == "succeeded" and jobs["done"].error is None
    assert INTERRUPTED in c.get("/jobs/q").text


def test_accepted_issues_have_a_log_of_their_own(reader_client: TestClient) -> None:
    c = reader_client
    rt = _rt(c)
    host = Host(id="web-01", name="web-01", connection={"address": "192.0.2.10"})  # type: ignore[arg-type]

    async def accept() -> None:
        await rt.exceptions.record("restic", host, "/srv: Missing: 2026-12-20", reason="Was off")
        await rt.exceptions.record("restic", host, "/srv: Missing: 2026-12-20", accepted=False)

    c.portal.call(accept)  # type: ignore[union-attr]
    found = c.get("/api/exceptions", params={"host": "web-01"}).json()
    assert found["retention_days"] == 365
    assert [e["action"] for e in found["entries"]] == ["restic.withdraw", "restic.accept"]
    assert found["entries"][1]["detail"]["reason"] == "Was off"
    assert "client" not in found["entries"][0]
    assert not c.get("/api/exceptions", params={"host": "web-02"}).json()["entries"]
    assert "restic.accept" not in c.get("/api/activity").text
    for query in ("log=exceptions", "host=web-01", "q=web-01"):
        assert "restic.accept" in c.get(f"/logs?{query}").text
    assert "restic.accept" not in c.get("/logs?log=activity").text


def test_the_exception_log_has_its_own_retention(client: TestClient) -> None:
    _save_days(client, exception_days="30")
    assert client.get("/api/exceptions").json()["retention_days"] == 30
    assert client.get("/api/activity").json()["retention_days"] == 90
