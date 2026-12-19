"""Audit log: what is recorded, who may see it, retention and size."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, csrf_from, login
from majakka.core.audit import AuditLog
from majakka.core.auth.models import RoleMapping
from majakka.core.auth.providers import ProviderType
from majakka.core.db import AuditRecord


def _rt(c: TestClient) -> Any:
    return c.app.state.runtime  # type: ignore[attr-defined]


def _entries(c: TestClient, **params: Any) -> list[dict[str, Any]]:
    r = c.get("/api/audit", params=params)
    assert r.status_code == 200
    return r.json()["entries"]  # type: ignore[no-any-return]


def _post(c: TestClient, path: str, page: str, data: dict[str, Any]) -> Any:
    return c.post(path, data={**data, "csrf": csrf_from(c, page)}, follow_redirects=False)


def _add_old_entries(c: TestClient, count: int, days: int) -> None:
    async def add() -> None:
        async with _rt(c).db.session() as s:
            at = datetime.now(UTC) - timedelta(days=days)
            s.add_all(
                AuditRecord(at=at, actor="old", action="job.submitted", detail={})
                for _ in range(count)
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
    newest, logout, first, failed = _entries(c, category="auth")
    assert newest["action"] == "auth.login" and newest["actor"] == "admin"
    assert logout["action"] == "auth.logout" and logout["actor"] == "admin"
    assert first["detail"] == {"role": "read-write"} and first["client"] == "testclient"
    # The name typed at a failed sign-in is unproven, so it is not the actor.
    assert (failed["actor"], failed["subject"]) == ("anonymous", "mallory")
    assert failed["outcome"] == "failure"
    assert "not-the-password" not in str(failed)


def test_account_changes_name_the_user_and_hide_passwords(client: TestClient) -> None:
    c = client
    new = {"username": "bob", "password": "bob-password-123", "role": "read-only"}
    _post(c, "/settings/auth/users", "/settings/auth", new)
    change = {"role": "read-write", "password": "new-password-456"}
    _post(c, "/settings/auth/users/bob", "/settings/auth/users/bob", change)
    _post(c, "/settings/auth/users/bob/delete", "/settings/auth", {})
    deleted, updated, created = _entries(c, q="bob")
    assert [deleted["action"], updated["action"], created["action"]] == [
        "user.deleted",
        "user.updated",
        "user.created",
    ]
    assert {e["actor"] for e in (deleted, updated, created)} == {"admin"}
    assert updated["detail"] == {"password": "changed", "role": "read-write"}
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
                mapping=RoleMapping(read_write_groups=["lab-admins"]),
            )
        )

    rec = save(None, "first-secret")
    save(rec.id, "second-secret")
    updated, created = _entries(c, category="login_method")
    assert created["detail"]["read_write_groups"] == ["lab-admins"]
    assert updated["detail"]["changed_settings"] == ["client_secret"]
    assert "-secret" not in str([created, updated])
    assert updated["actor"] == "system"  # not made through a request


def test_jobs_are_recorded_with_their_result(client: TestClient) -> None:
    c = client
    r = c.post("/api/jobs", json={"kind": "patch.check", "targets": ["not-there"]})
    job = r.json()["job_id"]

    async def settle() -> None:
        for task in list(_rt(c).jobs._tasks):
            await task

    c.portal.call(settle)  # type: ignore[union-attr]
    finished, submitted = _entries(c, category="job")
    assert submitted["detail"] == {"job": job, "targets": ["not-there"]}
    assert finished["detail"] == {"job": job, "status": "failed"}
    assert finished["outcome"] == "failure" and finished["actor"] == "admin"
    assert f"/jobs/{job}" in c.get("/audit").text
    c.post("/api/targets/refresh")
    assert _entries(c, category="inventory")[0]["detail"] == {"targets": 1}


def test_page_needs_read_write(reader_client: TestClient) -> None:
    c = reader_client
    assert c.get("/audit").status_code == 403
    assert c.get("/api/audit").status_code == 403
    assert c.post("/audit/retention").status_code == 403
    assert 'href="/audit"' not in c.get("/").text


def test_search_and_paging(client: TestClient) -> None:
    c = client
    _add_old_entries(c, 120, days=1)
    first = c.get("/audit?category=job&q=OLD").text
    assert first.count("<td>old</td>") == 100 and ">Older entries<" in first
    last_id = _entries(c, category="job", limit=100)[-1]["id"]
    second = c.get(f"/audit?category=job&before={last_id}").text
    assert second.count("<td>old</td>") == 20 and ">Older entries<" not in second
    # Wildcards are searched for literally.
    assert _entries(c, q="%") == []


def test_retention(client: TestClient) -> None:
    c, audit = client, _rt(client).audit
    _add_old_entries(c, 3, days=40)
    assert c.portal.call(audit.purge) == 0  # type: ignore[union-attr]  # default: 90 days
    for bad in ("-1", "99999", "soon", ""):
        _post(c, "/audit/retention", "/audit", {"days": bad})
        assert "from 0 to 3650" in c.get("/audit").text
    _post(c, "/audit/retention", "/audit", {"days": "30"})
    assert "3 old entries deleted" in c.get("/audit").text
    assert _entries(c, q="old") == []
    changed = _entries(c, category="settings")[0]
    assert changed["detail"] == {"old": 90, "new": 30, "entries_deleted": 3}
    # 0 keeps everything.
    _post(c, "/audit/retention", "/audit", {"days": "0"})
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
    page = c.get("/audit").text
    assert "Size on disk" in page and "KiB" in page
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
    assert client.post("/api/targets/refresh").status_code == 200
    monkeypatch.undo()


def test_times_are_marked_for_the_browsers_time_zone(client: TestClient) -> None:
    page = client.get("/audit").text
    # UTC for the script to convert, and as readable text without it.
    times = re.findall(r'<time datetime="([^"]+)" data-local-time>([^<]+)</time>', page)
    assert len(times) >= 2  # the oldest entry, and each row
    for machine, text in times:
        assert datetime.fromisoformat(machine).strftime("%Y-%m-%d %H:%M:%S UTC") == text
