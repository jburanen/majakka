"""Dashboard panels: the plugin API, per-user layouts, contents and buttons."""

from __future__ import annotations

import asyncio
import json
import re
from html import unescape
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import ValidationError

from conftest import ADMIN_PASSWORD, IN_DRAWER, READER_PASSWORD, csrf_from, drawer_get, login
from majakka.core import dashboard
from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    Buttons,
    Cell,
    Chart,
    Diagram,
    Edge,
    FieldType,
    Filters,
    InputField,
    Node,
    PageSpec,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginManifest,
    Question,
    Series,
    Stat,
    Stats,
    Table,
    Text,
    chosen_keys,
)
from majakka.core.plugins.manager import LoadedPlugin, PluginManager
from majakka.web.diagram import layout as diagram_layout
from majakka.web.tables import table_page

EVIL = "<script>alert(1)</script>"

# The dashboard of a user who never changed it.
DEFAULT = ["_core/jobs", "_core/hosts", "_core/important_cves"]


ICON = "<path d='M4 4h16'/>"


class DemoPlugin(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon=ICON,
        capabilities=["networking"],
        id="demo",
        short_name="demo",
        long_name="Demo plugin",
        version="1",
        actions=[ActionSpec(short_name="restart", name="Restart a VM")],
        sidebar=True,
        panels=[
            PanelSpec(id="all", title="Everything", min_width=444, actions=["restart"]),
            PanelSpec(id="broken", title="Broken"),
            PanelSpec(id="slow", title="Slow"),
            PanelSpec(id="wrong", title="Wrong"),
            PanelSpec(id="undeclared", title="Undeclared action"),
            PanelSpec(
                id="group",
                title="Group",
                settings=[
                    InputField(name="tag", label="Tag", required=True),
                    InputField(name="big", label="Big", type=FieldType.BOOL, default=True),
                ],
                multiple=True,
            ),
            PanelSpec(id="one", title="About a host", per_host=True),
            PanelSpec(id="extra", title="More", page="more", actions=["restart"]),
            PanelSpec(id="page", title="Only on the page", dashboard=False),
        ],
        pages=[PageSpec(id="more", title="Another page")],
        uses_hosts=True,
        default_tag="apt",  # the tag of t1
    )

    def __init__(self) -> None:
        self.pressed: list[tuple[str, str, dict[str, str]]] = []

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        if panel_id == "one":
            return PanelContent(blocks=[Text(text=f"about {view.get('host')}")])
        if panel_id == "extra":
            select = [Button(action="restart", label="Restart them")]
            fields = [InputField(name="why", label="Reason", required=True)]
            table = Table(columns=["VM"], rows=[["x"]], keys=["x"], select=select, fields=fields)
            return PanelContent(blocks=[Text(text=f"id {view.get('id')}"), table], reload_seconds=2)
        if panel_id == "group":
            return PanelContent(blocks=[Text(text=f"{view['tag']} big={view['big']}")])
        return await self.panel(panel_id)

    async def panel(self, panel_id: str) -> PanelContent:
        button = Button(action="restart", label="Restart it", params={"vm": 'a"b'}, confirm="Sure?")
        if panel_id == "broken":
            raise RuntimeError("no route to nas.example.lan")
        if panel_id == "slow":
            await asyncio.sleep(30)
        if panel_id == "wrong":
            return "<b>html</b>"  # type: ignore[return-value]
        if panel_id == "undeclared":
            return PanelContent(blocks=[Buttons(items=[button])])
        return PanelContent(
            blocks=[
                Text(heading="Note", text=EVIL, status=HealthStatus.WARNING),
                Stats(items=[Stat(label="VMs", value=42, href="/hosts")]),
                Table(
                    columns=["Name", "State"],
                    rows=[[EVIL, Cell(text="up", status=HealthStatus.OK)], ["b", None]],
                ),
                Chart(
                    title="Load", labels=["a", EVIL], series=[Series(name="s", values=[1, None])]
                ),
                Diagram(
                    title="Net",
                    nodes=[Node(id="a", label=EVIL), Node(id="b", label="switch")],
                    edges=[Edge(source="a", target="b")],
                ),
                Buttons(items=[button]),
            ]
        )

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        self.pressed.append((panel_id, action, params))
        if params.get("vm") == "bad":
            raise RuntimeError("boom")
        href = "/jobs" if panel_id == "extra" else None
        return ActionResult(message="Restarting.", href=href)


def _plugins(client: TestClient) -> dict[str, LoadedPlugin]:
    return client.app.state.runtime.plugins.plugins  # type: ignore[attr-defined,no-any-return]


@pytest.fixture
def demo(setup_client: TestClient) -> DemoPlugin:
    plugin = DemoPlugin()
    _plugins(setup_client)["demo"] = LoadedPlugin(plugin, "test")
    return plugin


def _save(client: TestClient, *items: tuple[str, int, int]) -> Response:
    layout = [{"panel": p, "width": w, "height": h} for p, w, h in items]
    data = {"csrf": csrf_from(client, "/"), "layout": json.dumps(layout)}
    return client.post("/dashboard/layout", data=data)


def _shown(client: TestClient) -> list[str]:
    """Panels on the dashboard itself, not those offered in the picker."""
    grid = client.get("/").text.split('id="dashboard"')[1]
    return [part.split('"')[0] for part in grid.split('data-panel="')[1:]]


# ------------------------------------------------------------------ layouts
def test_new_users_get_the_built_in_panels(client: TestClient) -> None:
    assert _shown(client) == DEFAULT
    assert 'data-add="apt/pending"' in client.get("/").text  # offered by a bundled plugin


def test_plugin_panels_are_offered_with_their_minimum_width(
    client: TestClient, demo: DemoPlugin
) -> None:
    page = client.get("/").text
    assert 'data-add="demo/all"' in page and 'data-min-width="444"' in page
    del _plugins(client)["demo"]
    assert "demo/all" not in client.get("/").text


def test_each_user_has_their_own_dashboard(setup_client: TestClient, demo: DemoPlugin) -> None:
    login(setup_client, "reader", READER_PASSWORD)  # read-only is enough
    assert "Dashboard saved." in _save(setup_client, ("demo/all", 7, 4), ("_core/jobs", 5, 4)).text
    assert _shown(setup_client) == ["demo/all", "_core/jobs"]
    assert 'data-width="7" data-height="4"' in setup_client.get("/").text
    setup_client.cookies.clear()
    login(setup_client, "admin", ADMIN_PASSWORD)
    assert _shown(setup_client) == DEFAULT


def test_empty_dashboard_stays_empty_until_reset(client: TestClient) -> None:
    _save(client)
    assert _shown(client) == []
    client.post("/dashboard/reset", data={"csrf": csrf_from(client, "/")})
    assert len(_shown(client)) == len(DEFAULT)


def test_panels_return_when_their_plugin_does(client: TestClient, demo: DemoPlugin) -> None:
    _save(client, ("demo/all", 6, 4), ("_core/jobs", 6, 4))
    loaded = _plugins(client).pop("demo")
    assert _shown(client) == ["_core/jobs"]
    _save(client, ("_core/overview", 12, 2))  # editing meanwhile keeps the hidden one
    _plugins(client)["demo"] = loaded
    assert _shown(client) == ["_core/overview", "demo/all"]


@pytest.mark.parametrize(
    "layout",
    [
        "",
        "nonsense",
        '{"a": 1}',
        '[{"panel": "_core/jobs", "width": 13, "height": 2}]',
        '[{"panel": "_core/jobs", "width": 4, "height": 0}]',
        '[{"panel": "nope/none", "width": 4, "height": 2}]',
        '[{"panel": "_core/jobs", "width": 4, "height": 2},'
        ' {"panel": "_core/jobs", "width": 4, "height": 2}]',
    ],
)
def test_bad_layouts_are_refused(client: TestClient, layout: str) -> None:
    r = client.post("/dashboard/layout", data={"csrf": csrf_from(client, "/"), "layout": layout})
    assert "could not be saved" in r.text
    assert len(_shown(client)) == len(DEFAULT)


def test_a_panel_more_than_once_with_its_own_settings(client: TestClient, demo: DemoPlugin) -> None:
    def save(*panels: dict[str, Any]) -> str:
        size = {"panel": "demo/group", "width": 4, "height": 2}
        layout = json.dumps([size | p for p in panels])
        data = {"csrf": csrf_from(client, "/"), "layout": layout}
        return client.post("/dashboard/layout", data=data).text

    critical = {"title": " Critical <b> ", "settings": {"tag": "critical", "big": "false"}}
    page = save(critical, {"settings": {"tag": "lab", "gone": "x"}})
    assert "Dashboard saved." in page and _shown(client) == ["demo/group"] * 2
    grid = page.split('id="dashboard"')[1]
    link = '<h2><a href="/plugins/demo">'
    assert f"{link}Critical &lt;b&gt;</a></h2>" in grid and f"{link}Group</a></h2>" in grid
    assert "&#34;big&#34;: &#34;false&#34;" in grid and "gone" not in grid
    assert "Group: Tag: enter a value." in save({})
    assert "could not be saved" in save({"settings": {"tag": "x" * 501}})
    assert "can only be added once: Everything" in save(*[{"panel": "demo/all"}] * 2)

    url = "/dashboard/panels/demo/group"
    assert "critical big=false" in client.get(url, params=critical["settings"]).text
    assert " big=true" in client.get(url).text  # the defaults


def test_resize_one_panel_of_the_dashboard(client: TestClient, demo: DemoPlugin) -> None:
    def resize(**form: Any) -> int:
        data = {"csrf": csrf_from(client, "/"), **form}
        return client.post("/dashboard/size", data=data).status_code

    jobs = {"panel": "_core/jobs", "width": 5, "height": 7}
    assert resize(place=0, **jobs) == 204  # also if it was still the default layout
    assert 'data-width="5" data-height="7"' in client.get("/").text
    assert _shown(client) == DEFAULT
    # Another tab has moved it, or it is gone.
    assert resize(place=1, **jobs) == resize(place=9, **jobs) == resize(place=-1, **jobs) == 409
    assert resize(place=0, **(jobs | {"width": 5.5, "height": 7.5})) == 204  # halves
    assert 'data-width="5.5" data-height="7.5"' in client.get("/").text
    assert "--w: 33; --h: 45" in client.get("/").text  # in sixths
    assert resize(place=0, **(jobs | {"width": 16 / 3, "height": 7 + 2 / 3})) == 204  # thirds
    assert 'data-width="5.33333" data-height="7.66667"' in client.get("/").text
    assert "--w: 32; --h: 46" in client.get("/").text
    assert resize(place=0, **(jobs | {"width": "5.33333"})) == 204  # as the page has it
    assert resize(place=0, **(jobs | {"width": 5.25})) == 400
    # Chosen by the user, even if it is the usual size: PanelSpec.fit does not apply then.
    assert 'data-chosen data-panel="_core/jobs"' not in client.get("/").text
    assert resize(place=0, **jobs, chosen="true") == 204
    assert 'data-chosen data-panel="_core/jobs"' in client.get("/").text
    assert resize(place=0, **jobs, chosen="false") == 204
    assert 'data-chosen data-panel="_core/jobs"' not in client.get("/").text
    assert resize(place=0, **jobs, chosen="maybe") == 400
    for bad in ({"width": 13}, {"height": 0}, {"height": ""}, {"width": 5.25}, {"width": "nan"}):
        assert resize(place=0, **(jobs | bad)) == 400
    assert resize(**jobs) == 400
    assert client.post("/dashboard/size", data={"place": 1, **jobs}).status_code == 400  # no csrf
    # A panel of a plugin that is off now stays.
    _save(client, ("demo/all", 6, 4), ("_core/jobs", 6, 4))
    loaded = _plugins(client).pop("demo")
    assert resize(place=0, **jobs) == 204
    _plugins(client)["demo"] = loaded
    assert sorted(_shown(client)) == ["_core/jobs", "demo/all"]


def test_move_the_panels_of_the_dashboard(client: TestClient, demo: DemoPlugin) -> None:
    def move(places: Any, panels: Any) -> int:
        data = {"places": json.dumps(places), "panels": json.dumps(panels)}
        data["csrf"] = csrf_from(client, "/")
        return client.post("/dashboard/order", data=data).status_code

    jobs, hosts, cves = DEFAULT
    assert move([1, 0, 2], [hosts, jobs, cves]) == 204  # also the default layout
    assert _shown(client) == [hosts, jobs, cves]
    # Another tab has moved them, or the request is wrong.
    assert move([1, 0, 2], [hosts, jobs, cves]) == 409
    assert move([0, 1], [hosts, jobs]) == move([0, 0, 1], [hosts, hosts, jobs]) == 409
    assert move([0, 1, -1], [hosts, jobs, cves]) == 409
    assert move(["x"], [hosts]) == move([0], "x") == 400
    assert client.post("/dashboard/order", data={"places": "[]", "panels": "[]"}).status_code == 400
    assert _shown(client) == [hosts, jobs, cves]
    data = {"csrf": csrf_from(client, "/"), "places": "[0, 1, 2]", "new_rows": "[1]"}
    data["panels"] = json.dumps([hosts, jobs, cves])
    assert client.post("/dashboard/order", data=data).status_code == 204
    grid = client.get("/").text.split('id="dashboard"')[1]
    assert re.findall(r'data-new-row data-panel="([^"]+)"', grid) == [jobs]
    assert client.post("/dashboard/order", data=data | {"new_rows": '["x"]'}).status_code == 400
    saved = [{"panel": jobs, "width": 4, "height": 4, "new_row": True}]  # with Customize
    form = {"csrf": csrf_from(client, "/"), "layout": json.dumps(saved)}
    assert "data-new-row" in client.post("/dashboard/layout", data=form).text
    # One that is there twice keeps its own settings and size.
    twice = [
        {"panel": "demo/group", "width": w, "height": 2, "settings": {"tag": tag}}
        for w, tag in ((3, "a"), (5, "b"))
    ]
    data = {"csrf": csrf_from(client, "/"), "layout": json.dumps(twice)}
    client.post("/dashboard/layout", data=data)
    assert move([1, 0], ["demo/group"] * 2) == 204
    grid = client.get("/").text.split('id="dashboard"')[1]
    assert re.findall(r'data-width="(\d)"', grid) == ["5", "3"]


def test_saving_needs_sign_in_and_csrf(client: TestClient) -> None:
    assert client.post("/dashboard/layout", data={"layout": "[]"}).status_code == 400
    assert client.post("/dashboard/reset").status_code == 400
    client.cookies.clear()
    r = client.get("/dashboard/panels/_core/jobs", follow_redirects=False)
    assert r.status_code == 303


# ------------------------------------------------------------------ contents
def test_built_in_panels(client: TestClient) -> None:
    assert "in inventory" in client.get("/dashboard/panels/_core/overview").text
    assert "No jobs yet" in client.get("/dashboard/panels/_core/jobs").text
    assert "Linux" in client.get("/dashboard/panels/_core/hosts").text
    assert client.get("/dashboard/panels/_core/nope").status_code == 404
    assert client.get("/dashboard/panels/nope/jobs").status_code == 404


def test_every_content_type_is_drawn_and_escaped(client: TestClient, demo: DemoPlugin) -> None:
    html = client.get("/dashboard/panels/demo/all").text
    assert "<script" not in html and "&lt;script&gt;" in html
    for part in (
        "42",
        "<table data-table-id=",
        "data-chart=",
        "<svg",
        "Restart it",
        'data-confirm="Sure?"',
    ):
        assert part in html


@pytest.mark.parametrize("panel", ["broken", "slow", "wrong", "undeclared"])
def test_a_failing_panel_only_fails_itself(
    client: TestClient, demo: DemoPlugin, monkeypatch: pytest.MonkeyPatch, panel: str
) -> None:
    monkeypatch.setattr(dashboard, "PANEL_TIMEOUT", 0.05)
    r = client.get(f"/dashboard/panels/demo/{panel}")
    assert r.status_code == 200 and "could not be loaded" in r.text
    assert "<b>html" not in r.text


def test_error_details_are_for_operators(reader_client: TestClient, demo: DemoPlugin) -> None:
    r = reader_client.get("/dashboard/panels/demo/broken")
    assert "could not be loaded" in r.text and "nas.example.lan" not in r.text


# ------------------------------------------------------------------ buttons
def _press(client: TestClient, path: str, params: Any = None) -> Response:
    data = {"csrf": csrf_from(client, "/"), "params": json.dumps(params or {})}
    return client.post(f"/dashboard/panels/{path}", data=data)


def _activity(client: TestClient) -> list[dict[str, Any]]:
    assert client.get("/api/audit", params={"area": "demo"}).json()["entries"] == []
    entries = client.get("/api/activity", params={"area": "demo"}).json()["entries"]
    return entries  # type: ignore[no-any-return]


def test_button_runs_the_action_and_is_logged(client: TestClient, demo: DemoPlugin) -> None:
    r = _press(client, "demo/all/actions/restart", {"vm": "web01"})
    body = r.json()
    assert body["ok"] is True and body["toast"]["message"] == "Restarting."
    assert (body["toast"]["level"], body["toast"]["persistent"]) == ("success", False)
    assert demo.pressed == [("all", "restart", {"vm": "web01"})]
    assert _press(client, "demo/all/actions/restart", {"vm": "bad"}).json()["ok"] is False
    failed, worked = _activity(client)
    assert (worked["actor"], worked["action"]) == ("admin", "demo.restart")
    assert worked["detail"] == {"panel": "Everything", "params": ["vm"]}  # names, not values
    assert (worked["outcome"], failed["outcome"]) == ("success", "failure")


def test_button_refusals(client: TestClient, demo: DemoPlugin) -> None:
    assert _press(client, "demo/all/actions/format_disk").status_code == 404
    assert _press(client, "demo/all/actions/restart", [1]).status_code == 400
    assert client.post("/dashboard/panels/demo/all/actions/restart").status_code == 400
    assert demo.pressed == []


def test_read_only_users_get_no_buttons(reader_client: TestClient, demo: DemoPlugin) -> None:
    assert "Restart it" not in reader_client.get("/dashboard/panels/demo/all").text
    assert _press(reader_client, "demo/all/actions/restart").status_code == 403
    assert demo.pressed == []


def test_refresh_inventory_from_the_dashboard(client: TestClient) -> None:
    r = _press(client, "_core/hosts/actions/refresh")
    assert r.json()["toast"]["message"] == "Inventory refreshed: 1 host(s)."


def test_buttons_in_rows_are_checked_too() -> None:
    table = Table(columns=["a", ""], rows=[["x", Button(action="go", label="Go")]], search=True)
    assert [b.action for b in PanelContent(blocks=[table]).buttons()] == ["go"]
    assert table_page(table, 0, {"search.0": "go"}).total == 0  # the label is not searched


# ------------------------------------------------------------------ page of a plugin
def _on_page(client: TestClient, path: str = "/plugins/demo") -> list[str]:
    grid = client.get(path).text.split('id="dashboard"')[1]
    return re.findall(r'data-panel="([^"]+)"', grid)


def test_sizes_on_the_page_of_a_plugin(setup_client: TestClient, demo: DemoPlugin) -> None:
    c = setup_client

    def size(**form: Any) -> int:
        data = {"csrf": csrf_from(c, "/"), "page": "demo", "place": 0, "panel": "demo/all", **form}
        return c.post("/dashboard/size", data=data).status_code

    def shown() -> str:
        grid = c.get("/plugins/demo").text.split('id="dashboard"')[1]
        return grid[grid.index('data-panel="demo/all"') :].split("data-usual")[0]

    login(c, "reader", READER_PASSWORD)  # read-only is enough
    usual = shown()
    assert size(width=8.5, height=9) == 204 and 'data-width="8.5" data-height="9"' in shown()
    assert size(width=7, height=9) == size(width=8, height=9) == 204
    assert 'data-width="8" data-height="9"' in shown()
    assert 'data-width="8" data-height="9"' not in c.get("/").text  # the dashboard has its own
    for bad in ({"width": 13, "height": 1}, {"width": 1, "height": 0}, {"width": 3}):
        assert size(**bad) == 400
    assert size(width=8, height=9, place=1) == 409
    for page in ("nope", "_core", "static_inventory", ""):
        assert size(width=8, height=9, page=page) == 404
    c.cookies.clear()
    login(c, "admin", ADMIN_PASSWORD)
    assert shown() == usual


def test_customize_the_page_of_a_plugin(
    client: TestClient, demo: DemoPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    def post(what: str, page: str, host: str = "", **form: str) -> Response:
        data = {"csrf": csrf_from(client, "/"), "page": page, "host": host, **form}
        return client.post(f"/dashboard/{what}", data=data)

    def save(*panels: dict[str, Any], page: str = "demo", host: str = "") -> Response:
        layout = json.dumps([{"width": 4, "height": 4} | p for p in panels])
        return post("layout", page, host, layout=layout)

    usual = _on_page(client)
    html = client.get("/plugins/demo").text
    assert 'id="customize"' in html and 'data-add="demo/page"' in html  # also those only for here
    assert 'data-add="_core/jobs"' not in html and 'data-add="demo/one"' not in html

    tagged = {"panel": "demo/group", "title": "Lab", "settings": {"tag": "lab"}}
    other = {"panel": "demo/group", "settings": {"tag": "x"}, "new_row": True}
    r = save({"panel": "demo/page"}, tagged, other)
    assert r.url.path == "/plugins/demo" and "Page saved." in r.text
    assert "<h2>Lab</h2>" in r.text and "data-new-row" in r.text
    assert _on_page(client) == ["demo/page", "demo/group", "demo/group"]
    assert _shown(client) == DEFAULT
    for bad in ("_core/jobs", "apt/pending", "demo/one"):
        assert "These panels are not available" in save({"panel": bad}).text
    assert "can only be added once" in save(*[{"panel": "demo/all"}] * 2).text

    # What was removed stays so, but a panel that the plugin gets later is shown.
    new = PanelSpec(id="new", title="New")
    monkeypatch.setattr(demo.manifest, "panels", [*demo.manifest.panels, new])
    assert _on_page(client) == ["demo/page", "demo/new", "demo/group", "demo/group"]
    save()
    assert _on_page(client) == []
    r = post("reset", "demo")
    assert r.url.path == "/plugins/demo" and _on_page(client) == [*usual, "demo/new"]

    # The pages of hosts have a layout together, and go back to the host.
    r = save(page="demo/hosts", host="t1")
    assert r.url.path == "/plugins/demo/hosts/t1" and _on_page(client, r.url.path) == []
    assert _on_page(client) == [*usual, "demo/new"]
    assert post("reset", "demo/hosts", "t1").url.path == "/plugins/demo/hosts/t1"
    assert _on_page(client, "/plugins/demo/hosts/t1") == ["demo/one"]
    r = post("reset", "demo/hosts", "//evil.example/x")
    assert r.url.host == "testserver"
    assert save(page="nope").status_code == post("reset", "nope").status_code == 404


def test_add_a_panel_from_the_page_of_its_plugin(
    setup_client: TestClient, demo: DemoPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = setup_client
    login(c, "reader", READER_PASSWORD)  # read-only is enough

    def button(panel: str) -> str:
        page = c.get("/plugins/demo").text.split('id="dashboard"')[1]
        head = page[page.index(f'data-panel="demo/{panel}"') :].split("</header>")[0]
        found = re.search(r'class="panel-add".*?title="([^"]+)"', head)
        return found[1] if found else ""

    def add(panel: str) -> Response:
        return c.post("/dashboard/add", data={"csrf": csrf_from(c, "/"), "panel": panel})

    usual = _shown(c)
    assert button("all") == button("group") == "Add to dashboard" and button("page") == ""
    assert "panel-add" not in c.get("/plugins/demo/hosts/t1").text
    assert "demo/page" not in c.get("/").text  # not offered there either
    said = {"ok": True, "message": "Added Everything to your dashboard."}
    assert add("demo/all").json() == said | {"everywhere": True}
    assert _shown(c) == [*usual, "demo/all"] and button("all") == "On your dashboard"
    for panel in ("demo/all", "demo/page", "demo/one", "nope/x", ""):
        assert add(panel).status_code == 409
    assert "needs settings" in add("demo/group").json()["message"]  # one without a default
    group = next(p for p in demo.manifest.panels if p.id == "group")
    tag, *others = group.settings
    with_default = tag.model_copy(update={"default": "lab"})
    monkeypatch.setattr(group, "settings", [with_default, *others])
    assert add("demo/group").status_code == add("demo/group").status_code == 200
    assert _shown(c) == [*usual, "demo/all", "demo/group", "demo/group"]
    assert button("group") == "Add to dashboard"  # again, with other settings
    assert c.post("/dashboard/add", data={"panel": "demo/broken"}).status_code == 400  # no csrf


def test_order_on_the_page_of_a_plugin(setup_client: TestClient, demo: DemoPlugin) -> None:
    c = setup_client

    def move(places: list[int], panels: list[str], page: str = "demo", **more: str) -> int:
        data = {"csrf": csrf_from(c, "/"), "page": page, "panels": json.dumps(panels), **more}
        return c.post("/dashboard/order", data=data | {"places": json.dumps(places)}).status_code

    login(c, "reader", READER_PASSWORD)  # read-only is enough
    usual = _on_page(c)
    same, back = list(range(len(usual))), list(range(len(usual)))[::-1]
    assert len(usual) > 2 and move(back, usual[::-1]) == 204
    assert _on_page(c) == usual[::-1]
    assert move([0], ["demo/one"], "demo/hosts") == 204  # the pages of hosts have their own
    assert _on_page(c) == usual[::-1]
    assert move(back, usual, new_rows="[1]") == 204
    page = c.get("/plugins/demo").text
    assert re.findall(r'data-new-row data-panel="([^"]+)"', page) == [usual[1]]
    assert move(same, usual) == 204 and "data-new-row" not in c.get("/plugins/demo").text
    assert move(back, usual) == move([], []) == move(same[1:], usual[1:]) == 409
    c.cookies.clear()
    login(c, "admin", ADMIN_PASSWORD)
    assert _on_page(c) == usual


def test_the_author_can_fix_the_panels_on_the_page(
    client: TestClient, demo: DemoPlugin, monkeypatch: pytest.MonkeyPatch
) -> None:
    def post(what: str, **form: Any) -> Response:
        data = {"csrf": csrf_from(client, "/"), "page": "demo", **form}
        return client.post(f"/dashboard/{what}", data=data)

    order = _on_page(client)
    size = {"place": 0, "panel": "demo/all", "width": 7, "height": 9}
    moved = {"places": json.dumps([1, 0, *range(2, len(order))])}
    moved["panels"] = json.dumps([order[1], order[0], *order[2:]])
    assert post("size", **size).status_code == post("order", **moved).status_code == 204
    page = client.get("/plugins/demo").text
    for part in ('class="panel-move"', 'class="panel-resize"', 'id="customize"', 'id="picker"'):
        assert part in page
    monkeypatch.setattr(demo.manifest, "customizable", False)
    for path in ("/plugins/demo", "/plugins/demo/hosts/t1"):
        page = client.get(path).text
        for part in ("panel-move", "panel-resize", "customize", "picker", "layout-form"):
            assert f'"{part}"' not in page
    page = client.get("/plugins/demo").text
    assert _on_page(client) == order  # not what was chosen before
    assert 'data-width="7" data-height="9"' not in page
    assert post("size", **size).status_code == post("order", **moved).status_code == 409
    assert "cannot be changed" in post("layout", layout="[]").text
    assert "cannot be changed" in post("reset").text
    _save(client, ("demo/all", 6, 4))  # the dashboard is up to its user
    assert 'class="panel-move"' in client.get("/").text.split('id="dashboard"')[1]


def test_plugins_can_have_a_page_in_the_sidebar(client: TestClient, demo: DemoPlugin) -> None:
    page = client.get("/plugins/demo").text
    assert page.count('aria-current="page"') == 1  # and not Plugins too
    assert 'href="/plugins/demo" title="Demo plugin" aria-current="page"' in page
    assert 'data-short="demo">Demo plugin<' in page
    assert (
        "Demo plugin</a></small>" not in page and "<small>Demo plugin" not in page
    )  # dashboard only
    assert '<small><a href="/plugins/demo">Demo plugin</a></small>' in client.get("/").text
    # The icon of where a panel is from is on every page.
    source = page.split('<span class="panel-source" title="Demo plugin">')[1]
    assert ICON in source.split("</span>")[0]
    assert '<span class="panel-source" title="Majakka Core"><svg' in client.get("/hosts").text
    assert "<small>Majakka Core</small>" in client.get("/").text
    assert "<small>Majakka Core</small>" not in client.get("/hosts").text
    assert 'id="panel-search"' in page and 'id="panel-search"' in client.get("/").text
    assert "<h1>Demo plugin</h1>" in page and 'data-panel="demo/all"' in page
    assert client.get("/plugins/static_inventory").status_code == 404
    assert client.get("/plugins/nope").status_code == 404
    del _plugins(client)["demo"]
    assert 'href="/plugins/demo"' not in client.get("/").text


def test_plugins_can_have_a_page_for_each_host(client: TestClient, demo: DemoPlugin) -> None:
    for path in ("/", "/plugins/demo"):  # it is on neither
        assert "demo/one" not in client.get(path).text
    assert "These panels are not available: demo/one" in _save(client, ("demo/one", 4, 4)).text
    page = client.get("/plugins/demo/hosts/t1").text
    assert 'data-panel="demo/one"' in page and 'data-panel="demo/all"' not in page
    assert 'data-settings="{&#34;host&#34;: &#34;t1&#34;}"' in page
    assert (
        '<a href="/plugins/demo">Demo plugin</a>' in page
        and 'Host <span class="name">t1.example.lan</span>' in page
    )
    assert page.count('aria-current="page"') == 1
    content = client.get("/dashboard/panels/demo/one", params={"host": "t1"}).text
    assert "about t1" in content
    data: dict[str, Any] = {"csrf": csrf_from(client, "/"), "page": "demo/hosts"}
    data |= {"place": 0, "panel": "demo/one", "width": 7, "height": 9}
    assert client.post("/dashboard/size", data=data).status_code == 204
    assert 'data-width="7" data-height="9"' in client.get("/plugins/demo/hosts/t1").text
    for path in ("demo/hosts/nope", "static_inventory/hosts/t1", "nope/hosts/t1"):
        assert client.get(f"/plugins/{path}").status_code == 404


def test_plugins_can_have_more_pages(client: TestClient, demo: DemoPlugin) -> None:
    for path in ("/", "/plugins/demo", "/plugins/demo/hosts/t1"):
        assert "demo/extra" not in client.get(path).text
    path = "/plugins/demo/pages/more?id=a%26b"
    page = client.get(path).text
    assert _on_page(client, path) == ["demo/extra"]
    assert "Another page</h1>" in page and '<a href="/plugins/demo">Demo plugin</a>' in page
    assert 'data-settings="{&#34;id&#34;: &#34;a\\u0026b&#34;}"' in page
    for missing in ("demo/pages/nope", "apt/pages/more", "nope/pages/more"):
        assert client.get(f"/plugins/{missing}").status_code == 404

    html = client.get("/dashboard/panels/demo/extra", params={"id": "7"}).text
    assert "id 7" in html and 'data-reload="2"' in html and 'data-field="why"' in html
    assert "data-reload" not in client.get("/dashboard/panels/demo/all").text
    assert _press(client, "demo/extra/actions/restart", {"why": "x"}).json()["href"] == "/jobs"

    # Customizing goes back to the same address.
    data = {"csrf": csrf_from(client, "/"), "page": "demo/pages/more", "query": "id=a%26b"}
    item = {"panel": "demo/extra", "width": 7, "height": 9}
    r = client.post("/dashboard/layout", data=data | {"layout": json.dumps([item])})
    assert "Page saved." in r.text and str(r.url).endswith(path)
    assert 'data-width="7" data-height="9"' in r.text
    assert str(client.post("/dashboard/reset", data=data).url).endswith(path)


# ------------------------------------------------------------------ plugin API
def _ring(values: list[float] | None = None, **changed: Any) -> Chart:
    given = {"kind": "ring", "labels": ["A", "B"], "keys": ["a", "b"], "filter": "kind"} | changed
    return Chart(title="c", series=[Series(name="s", values=values or [1, 2])], **given)


def _with_pages(pages: list[PageSpec], page: str | None) -> PluginManifest:
    panels = [PanelSpec(id="a", title="A"), PanelSpec(id="c", title="C", page=page)]
    about: dict[str, Any] = {
        "author": "Someone",
        "homepage": "https://example.com",
        "icon": ICON,
        "version": "1",
        "sidebar": True,
    }
    about["capabilities"] = ["dns"]
    names = {"id": "demo", "short_name": "demo", "long_name": "Demo"}
    return PluginManifest(**about, **names, panels=panels, pages=pages)


def _with_field(name: str) -> Table:
    select = [Button(action="a", label="A", params={"vm": "1"})]
    fields = [InputField(name=name, label="B")]
    return Table(columns=["a"], rows=[["x"]], keys=["x"], select=select, fields=fields)


def test_pages_and_fields() -> None:
    assert _with_pages([PageSpec(id="b", title="B")], page="b").pages[0].id == "b"
    assert _with_field("why").fields[0].name == "why"


def test_rings() -> None:
    assert _ring().keys == ["a", "b"]
    assert _ring(filter=None, keys=[]).filter is None
    many = [str(i) for i in range(2000)]
    assert len(_ring(values=[1.0] * 2000, labels=many, keys=many).labels) == 2000


def test_chosen_parts_of_a_ring() -> None:
    keys = ["a", "b", "c"]
    assert chosen_keys("a", keys) == {"a"}
    assert chosen_keys("!\na", keys) == {"b", "c"}  # the others, next to a
    assert chosen_keys("!\na\ngone", keys) == {"b", "c"}
    for nothing in ("", "!", "gone", "a\nb"):
        assert chosen_keys(nothing, keys) is None


async def test_declared_panels_must_be_implemented() -> None:
    class NoPanel(Plugin):
        manifest = PluginManifest(
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["networking"],
            id="no_panel",
            short_name="xx",
            long_name="x",
            version="1",
            panels=[PanelSpec(id="a", title="A")],
        )

    class NoAction(Plugin):
        manifest = PluginManifest(
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["networking"],
            id="no_action",
            short_name="xx",
            long_name="x",
            version="1",
            actions=[ActionSpec(short_name="go", name="Go")],
            panels=[PanelSpec(id="a", title="A", actions=["go"])],
        )

        async def panel(self, panel_id: str) -> PanelContent:
            return PanelContent(blocks=[])

    manager = PluginManager(lambda *_: None)
    await manager._load_one(NoPanel, "test")
    await manager._load_one(NoAction, "test")
    assert manager.plugins == {}
    assert "panel()" in manager.errors[0].error and "panel_action()" in manager.errors[1].error


@pytest.mark.parametrize(
    "make",
    [
        lambda: PanelSpec(id="a", title="A", min_width=5),
        lambda: PanelSpec(id="a", title="A", width=2.25),
        lambda: PanelSpec(id="a", title="A", page="b", per_host=True),
        lambda: _with_pages([PageSpec(id="b", title="B")], page=None),
        lambda: _with_pages([], page="b"),
        lambda: _with_pages([PageSpec(id="b", title="B")] * 2, page="b"),
        lambda: ActionResult(message="x", href="https://example.com/"),
        lambda: Table(columns=["a"], rows=[], fields=[InputField(name="b", label="B")]),
        lambda: _with_field("selected"),
        lambda: _with_field("vm"),
        lambda: PanelSpec(id="a", title="A", min_widht=300),
        lambda: PluginManifest(
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["networking"],
            id="xx",
            short_name="xx",
            long_name="x",
            version="1",
            panels=[PanelSpec(id="a", title="A")] * 2,
        ),
        lambda: PluginManifest(  # the button's action is not declared
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["networking"],
            id="xx",
            short_name="xx",
            long_name="x",
            version="1",
            panels=[PanelSpec(id="a", title="A", actions=["go"])],
        ),
        lambda: PluginManifest(  # a page needs panels
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["networking"],
            id="xx",
            short_name="xx",
            long_name="x",
            version="1",
            sidebar=True,
        ),
        lambda: PluginManifest(
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["dns"],
            id="xx",
            short_name="a.b",
            long_name="x",
            version="1",
        ),
        lambda: Stat(label="x", value=1, href="javascript:alert(1)"),
        lambda: Stat(label="x", value=1, href="//evil.example"),
        lambda: Table(columns=["a"], rows=[["1", "2"]]),
        lambda: Chart(title="c", labels=["a"], series=[Series(name="s", values=[1, 2])]),
        lambda: Chart(title="c", labels=["a"], series=[Series(name="s", values=[float("nan")])]),
        lambda: Chart(title="c", labels=["a"], series=[Series(name="s", values=[1])] * 9),
        lambda: PanelSpec(id="a", title="A", multiple=True),
        lambda: PanelSpec(
            id="a", title="A", dashboard=False, settings=[InputField(name="p", label="P")]
        ),
        lambda: PluginManifest(  # a panel that would be nowhere
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["networking"],
            id="xx",
            short_name="xx",
            long_name="x",
            version="1",
            panels=[PanelSpec(id="a", title="A", dashboard=False)],
        ),
        lambda: PanelSpec(
            id="a", title="A", per_host=True, settings=[InputField(name="p", label="P")]
        ),
        lambda: PluginManifest(  # its own page needs a panel too
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["networking"],
            id="xx",
            short_name="xx",
            long_name="x",
            version="1",
            uses_hosts=True,
            sidebar=True,
            panels=[PanelSpec(id="a", title="A", per_host=True)],
        ),
        lambda: PluginManifest(  # without hosts there is nothing to show
            author="Someone",
            homepage="https://example.com",
            icon=ICON,
            capabilities=["networking"],
            id="xx",
            short_name="xx",
            long_name="x",
            version="1",
            sidebar=True,
            panels=[PanelSpec(id="a", title="A"), PanelSpec(id="b", title="B", per_host=True)],
        ),
        lambda: PanelSpec(
            id="a", title="A", settings=[InputField(name="p", label="P", type=FieldType.SECRET)]
        ),
        lambda: Cell(text="", status=HealthStatus.OK, dot=True),
        lambda: Cell(text="x", dot=True),
        lambda: Cell(text="x", icon=True),
        lambda: Table(columns=["A"], rows=[], fixed=["B"]),
        lambda: Filters(fields=[InputField(name="a", label="A")], buttons=True),
        lambda: Cell(text="x", status=HealthStatus.OK, icon=True, dot=True),
        lambda: Cell(text="x", status=HealthStatus.OK, dot=True, note="y"),
        lambda: _ring(values=[1, -1]),
        lambda: _ring(kind="bar"),
        lambda: _ring(keys=["a"]),
        lambda: _ring(keys=["a", "a"]),
        lambda: _ring(filter=None),
        lambda: _ring(keys=["a", "b\nc"]),
        lambda: _ring(colors=["red"]),  # one per label
        lambda: _ring(colors=["red", "pink"]),
        lambda: _ring(kind="bar", filter=None, keys=[], colors=["red", "grey"]),
        lambda: _ring(values=[1.0] * 1001, labels=["x"] * 1001, kind="line", filter=None, keys=[]),
        lambda: Diagram(
            title="d", nodes=[Node(id="a", label="A")], edges=[Edge(source="a", target="b")]
        ),
    ],
)
def test_mistakes_in_panels_are_reported(make: Any) -> None:
    with pytest.raises(ValidationError):
        make()


def test_diagram_columns_follow_the_arrows_even_in_a_loop() -> None:
    edges = [("a", "b"), ("b", "c"), ("a", "c"), ("c", "a"), ("d", "d")]
    drawing = diagram_layout(
        Diagram(
            title="d",
            nodes=[Node(id=i, label=i) for i in "abcd"],
            edges=[Edge(source=s, target=t) for s, t in edges],
        )
    )
    x = {b.node.id: b.x for b in drawing.boxes}
    assert x["a"] == x["d"] < x["b"] < x["c"]
    assert len(drawing.paths) == len(edges)
    spots = {(b.x, b.y) for b in drawing.boxes}
    assert len(spots) == 4


def test_diagram_boxes_are_as_wide_as_their_labels() -> None:
    long = "authentik-postgresql · postgres:16-alpine"
    drawing = diagram_layout(
        Diagram(
            title="d",
            nodes=[Node(id="a", label=long), Node(id="b", label="b"), Node(id="c", label="c")],
            edges=[Edge(source="a", target="b"), Edge(source="b", target="c")],
        )
    )
    box = {b.node.id: b for b in drawing.boxes}
    assert box["a"].w >= len(long) * 8 and box["b"].w == box["c"].w == 150
    assert box["b"].x == box["a"].x + box["a"].w + 56  # the next column starts after it
    assert drawing.width == box["c"].x + box["c"].w + 4


def test_a_vertical_diagram_goes_down() -> None:
    drawing = diagram_layout(
        Diagram(
            title="d",
            vertical=True,
            nodes=[Node(id=i, label=i) for i in "abc"],
            edges=[Edge(source="a", target="b"), Edge(source="b", target="c")],
        )
    )
    a, b, c = drawing.boxes
    assert a.x == b.x == c.x and a.y < b.y < c.y
    assert drawing.height == c.y + 36 + 4 and drawing.width == a.w + 8
    assert len(drawing.arrows) == len(drawing.paths) == 2


# ------------------------------------------------------------------ Hosts page
def test_panels_on_the_hosts_page(client: TestClient) -> None:
    usual = [
        "_core/reachable",
        "_core/systems",
        "_core/plugin_use",
        "_core/patches",
        "_core/important_cves",
    ]
    html = client.get("/hosts").text
    assert _on_page(client, "/hosts") == usual and 'id="customize"' in html
    grid = html.split('id="dashboard"')[1]
    sizes = re.findall(r'data-width="(\S+)" data-height="(\S+)" data-usual="([^"]+)"', grid)
    assert sizes == [("2.66667", "2", "2.66667 2")] + [("2.33333", "2.5", "2.33333 2.5")] * 4
    assert 'data-fit-screen="hosts"' in html and "table-resize" in html
    assert 'data-add="_core/jobs"' not in html and 'class="panel-add"' in html
    assert _shown(client) == DEFAULT

    def post(what: str, **form: Any) -> Response:
        data = {"csrf": csrf_from(client, "/hosts"), "page": "_hosts", **form}
        return client.post(f"/dashboard/{what}", data=data)

    moved = [usual[2], usual[0], usual[1], usual[3], usual[4]]
    order = {"places": "[2, 0, 1, 3, 4]", "panels": json.dumps(moved), "new_rows": "[1]"}
    assert post("order", **order).status_code == 204
    assert post("size", place=0, panel=usual[2], width=6.5, height=4).status_code == 204
    assert _on_page(client, "/hosts") == moved
    assert 'data-width="6.5" data-height="4"' in client.get("/hosts").text
    layout = json.dumps([{"panel": usual[1], "width": 4, "height": 3}])
    r = post("layout", layout=layout)
    assert r.url.path == "/hosts" and "Page saved." in r.text
    assert _on_page(client, "/hosts") == [usual[1]]
    r = post("reset")
    assert r.url.path == "/hosts" and _on_page(client, "/hosts") == usual
    assert post("add", panel=usual[1]).json()["ok"]
    assert _shown(client)[-1] == usual[1]


def test_what_the_panels_on_the_hosts_page_show(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    (t1,) = rt.inventory.all()

    def hosts(*facts: dict[str, str], plugins: list[str]) -> None:
        more = [{"id": f"h{i}", "facts": f, "plugins": plugins} for i, f in enumerate(facts)]
        found = [t1.model_copy(update={**m, "tags": []}) for m in more]
        monkeypatch.setattr(rt.inventory, "all", lambda: found)

    def panel(name: str) -> str:
        return unescape(client.get(f"/dashboard/panels/_core/{name}").text)

    def ring(name: str) -> dict[str, int]:
        match = re.search(r'data-chart="(\{.*\})"', panel(name))
        assert match
        chart = json.loads(match[1])
        return dict(zip(chart["labels"], chart["series"][0]["values"], strict=True))

    up, down = {"os": "Debian 12", "ping": "up"}, {"os": "Ubuntu 24.04", "ping": "down"}
    hosts(up, up, down, {}, plugins=["apt"])
    page = panel("reachable")
    assert "<strong>4</strong>" in page and "<strong>1</strong>" in page
    assert "no answer to a ping, 1 not checked" in page and "critical" in page
    assert ring("systems") == {"Debian 12": 2, "Not known": 1, "Ubuntu 24.04": 1}
    assert ring("plugin_use") == {"Apt Packages": 4}

    # A host counts for each of its plugins.
    use = {"h0": ["One", "Two"], "h1": ["Two"]}
    apt = rt.plugins.host_users()["apt"]
    names = {n: apt.model_copy(update={"long_name": n}) for n in use["h0"]}
    monkeypatch.setattr(rt.plugins, "host_users", lambda: names)
    monkeypatch.setattr(rt.host_use, "plugins_for", lambda h: use.get(h.id, []))
    assert ring("plugin_use") == {"Two": 2, "One": 1}
    monkeypatch.setattr(rt.host_use, "plugins_for", lambda h: [])
    assert "No host is used by a plugin yet." in panel("plugin_use")

    # Critical and High security updates together, by host, as the plugins reported them.
    assert "No plugin reports security updates yet." in panel("important_cves")
    assert "No plugin reports updates yet." in panel("patches")
    reported = [
        {"data": {"updates": 9, "security.critical": 2, "security.high": 1}},
        {"data": {"updates": 3, "security.high": 1}},
        {"data": {"updates": 1, "security.critical": 0, "security.low": 4}},
    ]
    found = [
        t1.model_copy(update={"id": f"d{i}", "name": f"d{i}", "facts": f})
        for i, f in enumerate(reported)
    ]
    monkeypatch.setattr(rt.inventory, "all", lambda: found)
    assert ring("important_cves") == {"d0": 3, "d1": 1}
    assert ring("patches") == {"d0": 9, "d1": 3, "d2": 1}  # all updates, as in Patches
    monkeypatch.setattr(rt.inventory, "all", lambda: found[2:])
    assert "No host has Critical or High security updates." in panel("important_cves")

    hosts(*({"os": f"OS {i}"} for i in range(10)), plugins=[])  # more than a ring has parts
    parts = ring("systems")
    assert len(parts) == 10  # the browser shows what fits, see dashboard.js
    assert "critical" not in panel("reachable")
    hosts(up, up, plugins=[])  # all answer: nothing to mark
    assert "status ok" not in panel("reachable")


def test_a_plugin_panel_links_to_its_plugin(client: TestClient) -> None:
    assert _save(client, ("apt/pending", 4, 3), ("_core/jobs", 4, 3)).status_code == 200
    page = client.get("/").text
    head = page.split('data-panel="apt/pending"', 1)[1].split("</header>", 1)[0]
    assert head.count('href="/plugins/apt"') == 3  # the icon, the title and the name of the plugin
    core = page.split('data-panel="_core/jobs"', 1)[1].split("</header>", 1)[0]
    assert "href=" not in core
    plugin_page = client.get("/plugins/apt").text  # not on the page of the plugin itself
    head = plugin_page.split('data-panel="apt/pending"', 1)[1].split("</header>", 1)[0]
    assert 'href="/plugins/apt"' not in head


def test_the_picker_filters_by_plugin(client: TestClient) -> None:
    page = client.get("/").text
    tools = page.split('class="picker-sources"', 1)[1].split("</div>", 1)[0]
    sources = re.findall(r'data-source="([^"]+)" aria-pressed="false" title="([^"]+)"', tools)
    names = dict(sources)
    assert names["_core"] == "Majakka Core" and "apt" in names  # the name is the tooltip
    assert re.search(r'data-add="apt/pending"[^>]* data-source="apt"', page)


def _widgets(client: TestClient) -> list[str]:
    head = client.get("/").text.split('id="widgets"')[1].split("</div>\n")[0]
    return re.findall(r'data-widget="([^"]+)"', head)


def test_widgets_in_the_title_bar(client: TestClient) -> None:
    usual = [
        "_core/hosts",
        "_core/active_jobs",
        "_core/done_jobs",
        "_core/failed_jobs",
        "_core/plugins",
    ]
    assert _widgets(client) == usual
    hosts = client.get("/dashboard/widgets/_core/hosts").json()
    assert isinstance(hosts["value"], int) and hosts["href"] == "/hosts"
    assert client.get("/dashboard/widgets/_core/nothing").status_code == 404
    # Saved with the panels: in another order, and without one.
    data = {"csrf": csrf_from(client, "/"), "layout": json.dumps([])}
    order = ["_core/plugins", "_core/hosts"]
    client.post("/dashboard/layout", data={**data, "widgets": json.dumps(order)})
    assert _widgets(client) == order
    # Saving only the panels keeps them; twice the same, or an unknown one, is refused.
    client.post("/dashboard/layout", data=data)
    assert _widgets(client) == order
    twice = client.post(
        "/dashboard/layout", data={**data, "widgets": '["_core/hosts", "_core/hosts"]'}
    )
    assert "could not be saved" in twice.text
    unknown = client.post("/dashboard/layout", data={**data, "widgets": '["x/y"]'})
    assert "not available" in unknown.text
    client.post("/dashboard/reset", data={"csrf": csrf_from(client, "/")})
    assert _widgets(client) == usual


def test_panels_to_add_show_their_kind(client: TestClient) -> None:
    from majakka.core.dashboard import kind_of
    from majakka.core.plugins import Chart, PanelContent, Series, Stat, Stats, Text

    r = client.get("/?edit=1")
    assert 'aria-label="Glance"' in r.text  # Overview, not on the page but to add
    ring = Chart(title="t", kind="ring", labels=["a"], series=[Series(name="n", values=[1])])
    assert kind_of(PanelContent(blocks=[ring])) == "ring"
    assert kind_of(PanelContent(blocks=[Stats(items=[Stat(label="a", value="1")])])) == "glance"
    assert kind_of(PanelContent(blocks=[Text(text="Nothing read yet.")])) == ""


def test_a_question_comes_before_the_action() -> None:
    from pydantic import ValidationError

    box = InputField(name="force", label="Force", type=FieldType.BOOL)
    ask = Question(text="Go on?", options=[box])
    assert ActionResult(message="", ask=ask).ask == ask
    with pytest.raises(ValidationError):  # it has not done anything yet
        ActionResult(message="", ask=ask, job_id="1")
    for wrong in (InputField(name="x", label="X"), box.model_copy(update={"name": "confirmed"})):
        with pytest.raises(ValidationError):
            Question(text="Go on?", options=[wrong])


# ------------------------------------------------------------------ several dashboards
def _tabs(client: TestClient, *rows: tuple[str, str]) -> Response:
    data = {
        "csrf": csrf_from(client, "/"),
        "id": [i for i, _ in rows],
        "name": [n for _, n in rows],
    }
    return client.post("/dashboard/tabs", data=data, headers=IN_DRAWER)


def _panels_at(client: TestClient, address: str) -> list[str]:
    page = client.get(address).text.partition('id="dashboard"')[2]
    return re.findall(r'<section class="panel"[^>]* data-panel="([^"]+)"', page)


def test_several_dashboards_are_tabs(client: TestClient) -> None:
    page = client.get("/").text
    assert "<h1>Dashboard</h1>" in page and 'aria-label="Dashboards"' not in page
    assert 'value="Dashboard"' in drawer_get(client, "/dashboard/tabs").text
    storage = _tabs(client, ("main", "Home"), ("", " Storage  <b> ")).json()["page"]
    page = client.get(storage).text
    assert "Storage &lt;b&gt;</a>" in page and '<a href="/">Home</a>' in page
    assert re.search(r'href="/" title="Dashboard"\s+aria-current="page"', page)  # in the sidebar
    assert _panels_at(client, storage) == [] and _panels_at(client, "/") == DEFAULT

    # Each has its own panels, and the buttons say which they are about.
    tab = storage.rpartition("/")[2]
    where = {"csrf": csrf_from(client, storage), "page": f"_dashboard/{tab}"}
    links = [{"panel": "_core/links", "width": 3, "height": 3}]
    r = client.post("/dashboard/layout", data=where | {"layout": json.dumps(links)})
    assert r.url.path == storage and "Dashboard saved." in r.text
    assert _panels_at(client, storage) == ["_core/links"] and _panels_at(client, "/") == DEFAULT
    panel = re.findall(r'data-id="([0-9a-f]{16})"', r.text)[0]
    data = {"csrf": where["csrf"], "title": "Lab", "url": "https://example.com", "text": "Wiki"}
    data |= {"note": "", "icon": ""}
    assert client.post(f"/dashboard/links/{panel}", data=data, headers=IN_DRAWER).json()["done"]
    assert "Wiki" in client.get(storage).text and "Wiki" not in client.get("/").text

    # A panel of another page is added to one of them, until it is on all.
    def add(**to: str) -> Any:
        given = {"csrf": where["csrf"], "panel": "_core/reachable"} | to
        return client.post("/dashboard/add", data=given)

    assert "data-dashboards=" in client.get("/hosts").text
    said = add(to=where["page"]).json()
    assert "to the dashboard Storage" in said["message"] and not said["everywhere"]
    assert add(to=where["page"]).status_code == 409 and add().json()["everywhere"]
    assert add(to="_dashboard/nope").status_code == 404

    # Another first one opens at /, and one that is deleted takes its panels along.
    assert _tabs(client, (tab, "Storage"), ("main", "Home")).json() == {"done": True}
    assert _panels_at(client, "/") == ["_core/links", "_core/reachable"]
    assert client.get(storage).url.path == "/"
    assert "_core/jobs" in _panels_at(client, "/dashboards/main")
    assert _tabs(client, ("main", "Home")).json() == {"done": True}
    assert client.get(storage).url.path == "/" and "_core/jobs" in _panels_at(client, "/")
    r = client.post("/dashboard/layout", data=where | {"layout": "[]"})
    assert r.status_code == 404


@pytest.mark.parametrize(
    ("rows", "why"),
    [
        ([], "at least one"),
        ([("main", "")], "needs a name"),
        ([("main", "A"), ("", "a")], "same name"),
        ([("main", "A"), ("main", "B")], "changed meanwhile"),
        ([("main", "A"), ("deadbeef", "B")], "changed meanwhile"),
        ([("main", "x" * 41)], "40 characters"),
        ([("main", "A"), *(("", f"n{i}") for i in range(12))], "up to 12"),
    ],
)
def test_dashboards_that_are_refused(
    client: TestClient, rows: list[tuple[str, str]], why: str
) -> None:
    r = _tabs(client, *rows)
    assert r.status_code == 400 and why in unescape(r.text)
    assert "<h1>Dashboard</h1>" in client.get("/").text
