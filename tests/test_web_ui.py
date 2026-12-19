"""App shell (sidebar) and the operations pages."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka import __version__
from majakka.core.db import JobRecord
from majakka.core.jobs import JobEngine


@pytest.fixture
def submitted(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record submitted target ids; jobs never try to reach a host."""
    calls: list[list[str]] = []

    async def no_run(
        self: JobEngine, job_id: str, kind: object, target_ids: list[str], params: object
    ) -> None:
        calls.append(target_ids)

    monkeypatch.setattr(JobEngine, "_run", no_run)
    return calls


@pytest.mark.parametrize(
    ("path", "label"),
    [
        ("/", "Dashboard"),
        ("/targets", "Targets"),
        ("/jobs", "Jobs"),
        ("/plugins", "Plugins"),
        ("/settings/auth", "Authentication"),
    ],
)
def test_sidebar_marks_the_current_page(client: TestClient, path: str, label: str) -> None:
    page = client.get(path).text
    assert page.count('aria-current="page"') == 1
    assert f'href="{path}" title="{label}" aria-current="page"' in page


def test_sidebar_follows_role(reader_client: TestClient) -> None:
    page = reader_client.get("/targets")
    assert page.status_code == 200 and "t1.example.lan" in page.text
    assert 'href="/settings/auth"' not in page.text
    assert "Check selected" not in page.text
    assert reader_client.get("/plugins").status_code == 200
    assert reader_client.post("/targets/check").status_code == 403
    assert reader_client.post("/targets/refresh").status_code == 403


def test_sidebar_state_comes_from_the_cookie(client: TestClient) -> None:
    assert 'class="nav-collapsed"' not in client.get("/").text
    client.cookies.set("majakka_nav", "collapsed")
    assert 'class="nav-collapsed"' in client.get("/").text


def test_no_sidebar_before_sign_in(setup_client: TestClient) -> None:
    assert 'id="sidebar"' not in setup_client.get("/login").text
    r = setup_client.get("/targets", follow_redirects=False)
    assert r.headers["location"] == "/login?next=/targets"


def test_check_from_the_targets_page(client: TestClient, submitted: list[list[str]]) -> None:
    data = {"csrf": csrf_from(client, "/targets"), "target": ["t1", "unknown"]}
    r = client.post("/targets/check", data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/jobs/")
    page = client.get(r.headers["location"]).text
    assert "Check for updates" in page and 'http-equiv="refresh"' in page
    assert r.headers["location"] in client.get("/jobs").text
    assert submitted == [["t1"]]


def test_check_without_a_selection_runs_nothing(
    client: TestClient, submitted: list[list[str]]
) -> None:
    # An empty id list would mean "every target" to the job engine.
    r = client.post("/targets/check", data={"csrf": csrf_from(client, "/targets")})
    assert "Select at least one target" in r.text
    assert client.post("/targets/check", data={"target": "t1"}).status_code == 400  # no CSRF
    assert submitted == []


def test_refresh_inventory(client: TestClient) -> None:
    r = client.post("/targets/refresh", data={"csrf": csrf_from(client, "/targets")})
    assert "Inventory refreshed: 1 target(s)." in r.text


def test_job_page_shows_results_per_target(client: TestClient) -> None:
    db = client.app.state.runtime.db  # type: ignore[attr-defined]
    update = {
        "package": "openssl",
        "current_version": "1",
        "available_version": "2",
        "severity": "security",
    }

    async def add() -> None:
        async with db.session() as s:
            s.add(
                JobRecord(
                    id="job-1",
                    kind="patch.check",
                    status="partial",
                    params={"targets": ["t1", "gone"]},
                    results={
                        "t1": {"ok": True, "pending": [update]},
                        "gone": {"ok": False, "error": "<b>unreachable</b>"},
                    },
                )
            )
            await s.commit()

    client.portal.call(add)  # type: ignore[union-attr]
    page = client.get("/jobs/job-1").text
    assert "t1.example.lan" in page and "openssl" in page
    assert "&lt;b&gt;unreachable" in page  # output from hosts is escaped
    assert 'http-equiv="refresh"' not in page


def test_unknown_job(client: TestClient) -> None:
    assert client.get("/jobs/nope").status_code == 404


def test_assets_load_behind_an_https_proxy(setup_client: TestClient) -> None:
    # Absolute http:// links would be blocked as mixed content on an https page.
    page = setup_client.get("/login", headers={"X-Forwarded-Proto": "https"}).text
    for asset in ("/static/majakka.css", "/static/majakka.js", "/static/favicon.svg"):
        assert f'="{asset}?v=' in page
        assert setup_client.get(asset).status_code == 200


def test_sidebar_links_to_the_project(client: TestClient) -> None:
    page = client.get("/").text
    foot = page[page.index('class="sidebar-foot"') :]
    assert page.count('href="/docs"') == 1
    assert 0 < foot.index('class="about" href="/docs"') < foot.index('href="https://github.com')
    assert 'href="https://github.com/jburanen/majakka"' in page
    assert f'<span class="label">v{__version__}</span>' in page
