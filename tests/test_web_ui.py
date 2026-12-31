"""App shell (sidebar) and the operations pages."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, READER_PASSWORD, csrf_from, login
from majakka import __version__
from majakka.build import Commit
from majakka.config import Settings
from majakka.core.auth.models import Principal, Role
from majakka.core.db import JobRecord
from majakka.core.plugins import PanelSpec, PluginManifest
from majakka.core.plugins.capabilities import Capability
from majakka.main import create_app
from majakka.web import WEB_DIR, templates
from majakka.web.categories import _LOOKS
from majakka.web.nav import nav_for, new_order


@pytest.mark.parametrize(
    ("path", "label"),
    [
        ("/", "Dashboard"),
        ("/hosts", "Hosts"),
        ("/workflows", "Workflows"),
        ("/jobs", "Jobs"),
        ("/logs", "Logs"),
        ("/plugins", "Plugins"),
        ("/settings", "Settings"),
    ],
)
def test_sidebar_marks_the_current_page(client: TestClient, path: str, label: str) -> None:
    page = client.get(path).text
    assert page.split("</aside>")[0].count('aria-current="page"') == 1
    assert f'href="{path}" title="{label}" aria-current="page"' in page


def test_sidebar_follows_role(reader_client: TestClient) -> None:
    page = reader_client.get("/hosts")
    assert page.status_code == 200 and "t1.example.lan" in page.text
    assert 'href="/settings/auth"' not in page.text
    assert reader_client.get("/settings").status_code == 403
    mine = reader_client.get("/account")
    assert mine.url.path == "/account/profile"
    assert 'href="/settings/general"' not in mine.text
    assert reader_client.get("/plugins").status_code == 200
    assert reader_client.post("/hosts/refresh").status_code == 403


def _sidebar(client: TestClient) -> list[str]:
    nav = (
        client.get("/hosts")
        .text.split('<nav aria-label="Main" class="nav-scroll">')[1]
        .split("</nav>")[0]
    )
    hidden = set(_hidden(client))
    return [h for h in re.findall(r'class="nav-item" href="([^"]+)"', nav) if h not in hidden]


def _hidden(client: TestClient) -> list[str]:
    """Those that are only there to show them again."""
    page = client.get("/hosts").text
    return re.findall(r'class="nav-row off" data-move>\s*<a class="nav-item" href="([^"]+)"', page)


def _arrange(client: TestClient, order: Any, **shown: Any) -> int:
    data = {"csrf": csrf_from(client, "/hosts"), "order": json.dumps(order)}
    if shown:
        data["shown"] = json.dumps({"/" + k.replace("__", "/"): on for k, on in shown.items()})
    return client.post("/sidebar", data=data).status_code


SYSTEM = ["/plugins", "/logs", "/settings"]


def test_each_user_has_their_own_order_of_the_sidebar(setup_client: TestClient) -> None:
    client = setup_client
    login(client, "reader", READER_PASSWORD)  # read-only is enough
    own = [
        "/plugins/apt",
        "/plugins/docker",
        "/plugins/namecheap",
        "/plugins/nginx",
        "/plugins/npm",
        "/plugins/nginx_ui",
        "/plugins/oxidized",
        "/plugins/proxmox",
        "/plugins/restic",
        "/plugins/msft_dhcp",
        "/plugins/msft_dns",
        "/plugins/msft_wu",
    ]
    usual = ["/", "/hosts", "/topology", "/workflows", "/jobs", *own]
    assert _sidebar(client) == [*usual, "/plugins", "/logs"]  # readers: no Settings
    # Entries stay in their section, and the dashboard and System stay as they are. One
    # that is not named goes to the end.
    order = {
        "operate": ["/plugins/apt", "/jobs", "/", "/jobs", "/hosts", "/settings", "//evil.example"],
        "plugins": ["/workflows"],
        "system": ["/logs"],
    }
    assert _arrange(client, order) == 204
    mine = ["/", "/jobs", "/hosts", "/topology", "/workflows", *own, "/plugins", "/logs"]
    assert _sidebar(client) == mine
    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    assert _sidebar(client) == [*usual, *SYSTEM]


def test_order_of_plugin_pages(client: TestClient) -> None:
    def item(plugin_id: str) -> PluginManifest:
        return PluginManifest(
            author="Someone",
            homepage="https://example.com",
            id=plugin_id,
            short_name=plugin_id,
            long_name=plugin_id,
            version="1",
            icon="<path d='M4 4h16'/>",
            capabilities=["networking"],
            sidebar=True,
            panels=[PanelSpec(id="a", title="A")],
        )

    user = Principal(provider="local", username="a", role=Role.READ_ONLY)
    ids = ["aa", "bb", "cc"]
    everything = [item(i) for i in ids]

    def pages(order: dict[str, list[str]], *manifests: PluginManifest) -> list[str]:
        (section,) = [s for s in nav_for(user, list(manifests), order) if s.key == "plugins"]
        return [i.label for i in section.entries]

    wanted = {"plugins": ["/plugins/cc", "/plugins/bb", "/plugins/aa"]}
    order = new_order(nav_for(user, everything), wanted, {})
    assert pages(order, *everything) == ["cc", "bb", "aa"]
    # One that is off now is not forgotten when the others change.
    some = everything[:2]
    swapped = {"plugins": ["/plugins/aa", "/plugins/bb"]}
    order = new_order(nav_for(user, some, order), swapped, order)
    assert pages(order, *some) == ["aa", "bb"]
    assert pages(order, *everything) == ["aa", "bb", "cc"]


def test_reset_the_sidebar(client: TestClient) -> None:
    usual = _sidebar(client)
    assert _arrange(client, {"operate": ["/jobs"]}) == 204
    assert _sidebar(client)[:2] == ["/", "/jobs"]
    assert _arrange(client, {}) == 204
    assert _sidebar(client) == usual


def test_bad_orders_of_the_sidebar(client: TestClient) -> None:
    for order in (None, [], {"operate": "x"}, {"operate": ["x" * 201]}):
        assert _arrange(client, order) == 400
    assert client.post("/sidebar", data={"order": "{}"}).status_code == 400  # no csrf


def test_hide_a_plugin_from_the_sidebar(client: TestClient, settings: Settings) -> None:
    def press(plugin_id: str, shown: str) -> str:
        data = {"csrf": csrf_from(client, "/plugins"), "shown": shown}
        return client.post(f"/plugins/{plugin_id}/sidebar", data=data).text

    assert _arrange(client, {"plugins": ["/plugins/apt"]}) == 204
    assert "/plugins/apt" in _sidebar(client)
    page = press("apt", "no")
    assert "no longer in the sidebar" in page and 'title="Not in the sidebar. Show' in page
    assert "/plugins/apt" not in _sidebar(client)
    assert client.get("/plugins/apt").status_code == 200  # still there
    with TestClient(create_app(settings)) as again:
        login(again, "admin", ADMIN_PASSWORD)
        assert "/plugins/apt" not in _sidebar(again)
    assert client.put("/api/plugins/apt/sidebar", json={"shown": True}).json() == {"shown": True}
    assert "/plugins/apt" in _sidebar(client)
    entries = client.get("/api/audit", params={"area": "settings"}).json()["entries"]
    assert [e["detail"]["new"] for e in entries] == ["shown", "hidden"]
    assert "has no page" in press("static_inventory", "no")
    assert client.put("/api/plugins/nope/sidebar", json={"shown": True}).status_code == 404


def test_hide_entries_while_editing_the_sidebar(setup_client: TestClient) -> None:
    client = setup_client
    login(client, "reader", READER_PASSWORD)
    usual = _sidebar(client)
    order = {"operate": ["/jobs"]}
    # The dashboard and System cannot be hidden, and what does not exist is left out.
    given = {"jobs": False, "": False, "logs": False, "nope": False}
    assert _arrange(client, order, **given) == 204
    assert _hidden(client) == ["/jobs", "/map"] and set(usual) - set(_sidebar(client)) == {"/jobs"}
    assert client.get("/jobs").status_code == 200
    assert _arrange(client, order, hosts=False) == 204  # the rest stays as it was
    assert _hidden(client) == ["/jobs", "/hosts", "/map"]
    assert _arrange(client, order, plugins__apt=False) == 403  # that is for everyone
    page = client.get("/hosts").text
    assert 'title="Show Jobs"' in page and "Apt Packages for all users" not in page

    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    assert _hidden(client) == ["/map"]  # each for themselves
    assert _arrange(client, order, plugins__apt=False) == 204
    assert _hidden(client) == ["/map", "/plugins/apt"]
    page = client.get("/plugins").text
    assert 'title="Show Apt Packages for all users"' in page  # in the sidebar
    assert 'title="Not in the sidebar. Show Apt Packages"' in page  # the same, in the table
    client.cookies.clear()
    login(client, "reader", READER_PASSWORD)
    assert "/plugins/apt" not in _sidebar(client) + _hidden(client)  # they cannot show it
    assert _arrange(client, order, jobs=True) == 204
    assert _hidden(client) == ["/hosts", "/map"]
    assert _arrange(client, {}) == 204  # the defaults
    assert _hidden(client) == ["/map"] and "/plugins/apt" not in _sidebar(client)

    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    assert _arrange(client, order, plugins__apt=True) == 204
    assert "/plugins/apt" in _sidebar(client)
    assert _arrange(client, order, jobs="maybe") == 400


def test_readers_cannot_change_the_sidebar_of_others(reader_client: TestClient) -> None:
    page = reader_client.get("/plugins").text
    assert "/sidebar" not in page and 'title="In the sidebar"' in page
    data = {"csrf": csrf_from(reader_client, "/hosts"), "shown": "no"}
    assert reader_client.post("/plugins/apt/sidebar", data=data).status_code == 403


def test_sidebar_state_comes_from_the_cookie(client: TestClient) -> None:
    assert 'class="nav-collapsed"' not in client.get("/").text
    client.cookies.set("majakka_nav", "collapsed")
    assert 'class="nav-collapsed"' in client.get("/").text


@pytest.mark.parametrize(
    ("display", "given"),
    [
        ("Alice Example", "Alice"),
        ("Example, Alice B.", "Alice"),
        ("Alice,", "Alice"),
        ("alice", "alice"),
        ("", "a1"),
    ],
)
def test_given_name(display: str, given: str) -> None:
    user = Principal(provider="local", username="a1", display_name=display, role=Role.READ_ONLY)
    assert user.given_name == given


def test_no_sidebar_before_sign_in(setup_client: TestClient) -> None:
    assert 'id="sidebar"' not in setup_client.get("/login").text
    r = setup_client.get("/hosts", follow_redirects=False)
    assert r.headers["location"] == "/login?next=/hosts"


def test_hosts_page_has_no_plugin_actions(client: TestClient) -> None:
    page = client.get("/hosts").text
    assert "t1.example.lan" in page
    assert (
        '<button type="button" class="tag" data-tag="apt" aria-pressed="false"' in page
    )  # filters
    assert "for updates" not in page and 'type="checkbox"' not in page
    assert client.post("/hosts/check").status_code in (404, 405)


def test_refresh_inventory(client: TestClient) -> None:
    r = client.post("/hosts/refresh", data={"csrf": csrf_from(client, "/hosts")})
    assert "Inventory refreshed: 1 host(s)." in r.text


def test_job_page_shows_results_per_host(client: TestClient) -> None:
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
                    params={"hosts": ["t1", "gone"]},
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


def test_jobs_on_one_host_show_its_name(client: TestClient) -> None:
    db = client.app.state.runtime.db  # type: ignore[attr-defined]

    async def add() -> None:
        async with db.session() as s:
            for i, hosts in enumerate((["t1"], ["gone"], ["t1", "gone"])):
                params = {"hosts": hosts}
                s.add(JobRecord(id=f"j{i}", kind="patch.check", status="succeeded", params=params))
            await s.commit()

    client.portal.call(add)  # type: ignore[union-attr]
    for page in ("/dashboard/panels/_core/job_list", "/dashboard/panels/_core/jobs"):
        text = client.get(page).text
        for shown in ("t1.example.lan", "gone", "2"):
            assert re.search(rf"<td( class=\"fixed\")?>{shown}</td>", text)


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
    links = re.findall(r'class="(?:about|label site) no-external" href="([^"]+)"', foot)
    assert links == ["https://github.com/jburanen/majakka", "https://majakka.dev/docs"]
    assert 'href="https://github.com/jburanen/majakka"' in page
    assert f'<span class="label">v{__version__}</span>' in page


def test_the_full_build_number_can_be_copied(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for dirty, copied in ((False, "a" * 40), (True, "a" * 40 + "-dirty")):
        monkeypatch.setitem(templates.env.globals, "commit", Commit("a" * 40, dirty))
        page = client.get("/").text
        assert "Development build <button" in page
        assert (
            f'data-copy="{copied}"' in page and f">{'a' * 7}{'+' if dirty else ''}</span>" in page
        )
    monkeypatch.setitem(templates.env.globals, "commit", None)
    page = client.get("/").text  # as in a released image
    assert "data-copy" not in page and "Development build" not in page
    assert 'class="label site no-external" href="https://majakka.dev/docs"' in page


def _add_jobs(client: TestClient) -> None:
    db = client.app.state.runtime.db  # type: ignore[attr-defined]
    steps = [{"plugin": "apt", "action": "check"}]
    jobs = [
        (
            "a",
            "plugin.run",
            "succeeded",
            "admin",
            {"title": "Check", "hosts": ["t1"], "steps": steps},
        ),
        ("b", "patch.check", "failed", "admin", {"hosts": ["t1", "gone"]}),
        ("c", "patch.apply", "succeeded", "scheduler", {"hosts": []}),
    ]

    async def add() -> None:
        async with db.session() as s:
            for job_id, kind, status, by, params in jobs:
                s.add(
                    JobRecord(id=job_id, kind=kind, status=status, requested_by=by, params=params)
                )
            await s.commit()

    client.portal.call(add)  # type: ignore[union-attr]


def _ring(client: TestClient, panel: str, **view: str) -> dict[str, int]:
    from html import unescape

    text = unescape(client.get(f"/dashboard/panels/_core/{panel}", params=view).text)
    match = re.search(r'data-chart="(\{.*\})"', text)
    assert match, text
    chart = json.loads(match[1])
    return dict(zip(chart["labels"], chart["series"][0]["values"], strict=True))


def test_the_jobs_page_has_rings_that_filter(client: TestClient) -> None:
    _add_jobs(client)
    page = client.get("/jobs").text
    for panel in ("job_plugins", "job_hosts", "job_outcomes", "job_requesters", "job_list"):
        assert f'data-panel="_core/{panel}"' in page
    assert 'data-add="_core/job_list"' not in client.get("/").text  # not for the dashboard
    assert _ring(client, "job_plugins") == {"Majakka Core": 2, "Apt Packages": 1}
    assert _ring(client, "job_hosts") == {"t1.example.lan": 2, "gone": 1, "No host": 1}
    assert _ring(client, "job_outcomes") == {"succeeded": 2, "failed": 1}
    assert _ring(client, "job_requesters") == {"admin": 2, "scheduler": 1}
    # A part chosen in one ring filters the others, and the table, but not itself.
    assert _ring(client, "job_outcomes", by="admin") == {"succeeded": 1, "failed": 1}
    assert _ring(client, "job_requesters", by="admin") == {"admin": 2, "scheduler": 1}
    assert _ring(client, "job_plugins", outcome="failed") == {"Majakka Core": 1}
    table = client.get("/dashboard/panels/_core/job_list", params={"plugin": "Apt Packages"}).text
    assert "/jobs/a" in table and "/jobs/b" not in table and "/jobs/c" not in table
    assert "<td>Apt Packages</td>" in table
    # The status first, as only its icon, and the id of the job small and grey.
    assert re.search(
        r'<tr><td class="[^"]*"><span class="status \w+" role="img" title="\w+"', table
    )
    assert '<small class="cell-hint">a</small>' in table


def test_the_job_list_says_how_long_jobs_are_kept(client: TestClient) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    _add_jobs(client)
    table = client.get("/dashboard/panels/_core/job_list").text
    assert "Jobs are kept forever." in table and 'type="search"' in table
    assert "<td>Majakka Core</td>" in table
    client.portal.call(rt.jobs_kept.set_retention_days, 30)  # type: ignore[union-attr]
    table = client.get("/dashboard/panels/_core/job_list").text
    # In the title bar of the panel, not below the search.
    assert 'data-own-subtitle="Jobs are kept for 30 days."' in table
    assert "table-note" not in table


def _age_job(client: TestClient, job_id: str, days: int) -> None:
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update

    db = client.app.state.runtime.db  # type: ignore[attr-defined]
    then = datetime.now(UTC) - timedelta(days=days)

    async def age() -> None:
        async with db.session() as s:
            await s.execute(update(JobRecord).where(JobRecord.id == job_id).values(created_at=then))
            await s.commit()

    client.portal.call(age)  # type: ignore[union-attr]


def test_the_jobs_page_shows_the_jobs_of_a_time(client: TestClient) -> None:
    _add_jobs(client)
    _age_job(client, "c", 10)  # succeeded, 10 days ago
    _age_job(client, "b", 3)  # failed, 3 days ago
    table = client.get("/dashboard/panels/_core/job_list").text
    # Buttons after the search, one pressed at a time: all jobs at first.
    group = table.split('<div class="segmented"', 1)[1].split("</div>", 1)[0]
    found = re.findall(r'data-choose="range" value="(\w+)" aria-pressed="(\w+)">([^<]+)<', group)
    assert [(v, label) for v, _, label in found] == [
        ("1d", "1d"),
        ("7d", "7d"),
        ("30d", "30d"),
        ("120d", "120d"),
        ("all", "Show All"),
    ]
    assert [v for v, pressed, _ in found if pressed == "true"] == ["all"]
    assert all(f"/jobs/{j}" in table for j in "abc")
    week = client.get("/dashboard/panels/_core/job_list", params={"range": "7d"}).text
    assert "/jobs/a" in week and "/jobs/b" in week and "/jobs/c" not in week
    assert 'value="7d" aria-pressed="true"' in week
    day = client.get("/dashboard/panels/_core/job_list", params={"range": "1d"}).text
    assert "/jobs/a" in day and "/jobs/b" not in day
    # The rings count the same jobs.
    assert _ring(client, "job_outcomes", range="7d") == {"succeeded": 1, "failed": 1}
    assert _ring(client, "job_outcomes", range="1d") == {"succeeded": 1}
    assert _ring(client, "job_outcomes", range="nonsense") == {"succeeded": 2, "failed": 1}
    # The job widgets too, on the Jobs page, where they are at first.
    page = client.get("/jobs", params={"range": "7d"}).text
    head = page.split('id="widgets"')[1].split("</div>\n")[0]
    assert re.findall(r'data-widget="([^"]+)"', head) == [
        "_core/active_jobs",
        "_core/failed_jobs",
        "_core/done_jobs",
    ]
    assert 'data-address="range"' in page

    def widget(name: str, page: str = "") -> Any:
        query = {"page": page} if page else {}
        return client.get(f"/dashboard/widgets/_core/{name}", params=query).json()

    # The time stays the user's own: chosen in the address above, or with the buttons.
    assert widget("done_jobs", "_jobs") == {"value": 1, "href": "/jobs", "unit": "/ 7d"}
    assert widget("failed_jobs", "_jobs")["value"] == 1
    assert 'value="7d" aria-pressed="true"' not in client.get("/jobs").text  # drawn by the panel
    assert 'data-settings="{&#34;range&#34;: &#34;7d&#34;}"' in client.get("/jobs").text
    csrf = csrf_from(client, "/jobs")
    assert client.post("/jobs/range", data={"csrf": csrf, "range": "1d"}).status_code == 204
    assert client.post("/jobs/range", data={"csrf": csrf, "range": "1y"}).status_code == 400
    assert widget("failed_jobs", "_jobs")["value"] == 0
    client.post("/jobs/range", data={"csrf": csrf, "range": "all"})
    assert widget("done_jobs", "_jobs")["value"] == 2
    # On the page of a plugin: only the jobs it started, in that time.
    assert widget("done_jobs", "apt")["value"] == 1  # job a
    assert widget("failed_jobs", "apt")["value"] == 0
    assert widget("done_jobs", "docker")["value"] == 0
    client.post("/jobs/range", data={"csrf": csrf, "range": "1d"})
    _age_job(client, "a", 2)
    assert widget("done_jobs", "apt")["value"] == 0
    # On the dashboard too, those of all plugins. The unit says which time it is.
    assert widget("done_jobs") == {"value": 0, "href": "/jobs", "unit": "/ 1d"}
    assert widget("failed_jobs")["value"] == 0
    client.post("/jobs/range", data={"csrf": csrf, "range": "all"})
    assert widget("done_jobs") == {"value": 2, "href": "/jobs", "unit": "/ all"}
    assert widget("active_jobs") == {"value": 0, "href": "/jobs"}  # now, whatever the time


def test_only_select_filters_of_a_table_can_be_buttons() -> None:
    from pydantic import ValidationError

    from majakka.core.plugins import FieldType, InputField
    from majakka.core.plugins.panels import Filters, Table

    def field(kind: FieldType = FieldType.SELECT) -> InputField:
        choices = {"a": "A", "b": "B"} if kind is FieldType.SELECT else {}
        return InputField(name="x", label="X", type=kind, choices=choices, buttons=True)

    Table(columns=["A"], rows=[], filters=[field()])
    with pytest.raises(ValidationError, match="buttons are for a select field"):
        field(FieldType.BOOL)
    with pytest.raises(ValidationError, match="only a form and the filters of a table"):
        Filters(fields=[field()])


def test_the_map_is_hidden_until_shown(client: TestClient) -> None:
    assert _hidden(client) == ["/map"] and "/map" not in _sidebar(client)
    assert client.get("/map").status_code == 200  # there all the same
    order = {"operate": ["/hosts", "/map", "/workflows", "/jobs"]}
    assert _arrange(client, order, map=True) == 204
    assert _hidden(client) == [] and _sidebar(client)[:3] == ["/", "/hosts", "/map"]
    assert _arrange(client, order, map=False) == 204
    assert _hidden(client) == ["/map"]


def test_each_user_keeps_their_own_time_of_jobs(
    setup_client: TestClient, settings: Settings
) -> None:
    """Also a read-only user, after signing out and after a restart of Majakka."""

    def unit(c: TestClient) -> str:
        return str(c.get("/dashboard/widgets/_core/done_jobs").json()["unit"])

    def choose(c: TestClient, chosen: str) -> None:
        data = {"csrf": csrf_from(c, "/jobs"), "range": chosen}
        assert c.post("/jobs/range", data=data).status_code == 204

    login(setup_client, "reader", READER_PASSWORD)
    assert unit(setup_client) == "/ all"
    choose(setup_client, "7d")
    setup_client.cookies.clear()
    login(setup_client, "admin", ADMIN_PASSWORD)
    assert unit(setup_client) == "/ all"  # not what another user chose
    choose(setup_client, "30d")
    with TestClient(create_app(settings)) as again:
        login(again, "reader", READER_PASSWORD)
        assert unit(again) == "/ 7d"
        again.cookies.clear()
        login(again, "admin", ADMIN_PASSWORD)
        assert unit(again) == "/ 30d"


def _tabs(page: str) -> list[str]:
    if '<nav class="plugin-tabs"' not in page:
        return []
    return re.findall(
        r'<a href="([^"]+)"', page.split('<nav class="plugin-tabs"')[1].split("</nav>")[0]
    )


def _current(page: str) -> list[str]:
    return re.findall(r'class="nav-item" href="([^"]+)" title="[^"]*" aria-current="page"', page)


def _choose_view(client: TestClient, view: str) -> int:
    page = "/account/personalization"
    form = {"mode": "dark", "accent": "#f5b841", "plugin_view": view}
    return client.post(page, data={**form, "csrf": csrf_from(client, page)}).status_code


def test_every_capability_has_a_look() -> None:
    assert set(_LOOKS) == set(Capability)
    icons = (WEB_DIR / "templates/_icons.html").read_text(encoding="utf-8")
    assert all(f"  '{icon}': " in icons for _, icon in _LOOKS.values())


def test_plugins_by_category(client: TestClient) -> None:
    link = 'href="/account/personalization#plugin-view"'
    assert link in client.get("/hosts").text  # majakka.js shows it if the sidebar scrolls
    assert _tabs(client.get("/plugins/nginx").text) == []
    usual = _sidebar(client)
    assert _choose_view(client, "nope") == 400 and _choose_view(client, "categories") == 200
    assert link not in client.get("/hosts").text
    shown = [h for h in _sidebar(client) if h.startswith("/categories/")]
    assert {"/categories/dns", "/categories/web-server", "/categories/backup"} <= set(shown)
    assert not any(h.startswith("/plugins/") for h in _sidebar(client))

    # A category opens its first plugin, with the others as tabs.
    dns = client.get("/categories/dns")
    assert dns.url.path == "/plugins/namecheap" and _current(dns.text) == ["/categories/dns"]
    assert _tabs(dns.text) == ["/plugins/namecheap", "/plugins/msft_dns"]
    # A plugin in more than one is in the one that was opened, also on its other pages.
    for name in ("proxy", "web-server"):
        client.get(f"/categories/{name}")
        for path in ("/plugins/nginx", "/plugins/nginx/settings"):
            page = client.get(path).text
            assert _current(page) == [f"/categories/{name}"] and "/plugins/nginx_ui" in _tabs(page)
    # On the plugin's own page they are in the title bar, in place of the title.
    for path, inside in (("/plugins/nginx", True), ("/plugins/nginx/pages/site?site=a", False)):
        page = client.get(path).text
        assert page.count('<nav class="plugin-tabs"') == 1
        assert ('<div class="page-head tabbed">' in page) is inside
        assert ('<h1 class="unseen">Nginx</h1>' in page) is inside
    assert "/categories/networking" not in shown  # Oxidized is only for backups
    # One alone needs no tabs, and has its title.
    dhcp = client.get("/categories/dhcp").text
    assert _tabs(dhcp) == [] and "<h1>Windows DHCP</h1>" in dhcp
    assert client.get("/categories/nope").status_code == 404

    # Their order and visibility are the user's own, and those of the list stay as they are.
    assert _arrange(client, {"categories": ["/categories/dns"]}, categories__dhcp=False) == 204
    mine = [h for h in _sidebar(client) if h.startswith("/categories/")]
    assert mine[0] == "/categories/dns" and "/categories/dhcp" not in mine
    assert _choose_view(client, "list") == 200 and _sidebar(client) == usual
    assert _choose_view(client, "categories") == 200
    assert [h for h in _sidebar(client) if h.startswith("/categories/")] == mine


def test_small_screens(client: TestClient) -> None:
    home = client.get("/").text
    bar = home.split('<nav class="phone-nav"')[1].split("</nav>")[0]
    assert re.findall(r'href="([^"]+)"', bar) == ["/", "/hosts", "/workflows", "/jobs"]
    assert bar.count('aria-current="page"') == 1 and 'id="phone-menu"' in bar
    # Only graphs and links on the dashboard and Hosts; the list of jobs comes before its graphs.
    hosts = client.get("/hosts").text
    assert "data-phone-graphs" in home and "data-phone-graphs" in hosts
    assert 'data-kind="ring"' in hosts and 'data-phone="name"' in hosts
    assert "data-phone-table-first" in client.get("/jobs").text
    assert "data-phone-graphs" not in client.get("/plugins/apt").text
    # What the user hid in the sidebar is not in the bar either.
    assert _arrange(client, {"operate": ["/hosts"]}, jobs=False) == 204
    bar = client.get("/").text.split('<nav class="phone-nav"')[1].split("</nav>")[0]
    assert 'href="/jobs"' not in bar


def test_without_graphs_a_phone_shows_the_other_panels(client: TestClient) -> None:
    layout = json.dumps([{"panel": "_core/jobs", "width": 6, "height": 4}])
    data = {"csrf": csrf_from(client, "/"), "page": "_dashboard", "layout": layout, "widgets": "[]"}
    assert client.post("/dashboard/layout", data=data).status_code == 200
    page = client.get("/").text
    assert 'data-panel="_core/jobs"' in page and "data-phone-graphs" not in page
