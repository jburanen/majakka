"""Dashboard panels: the plugin API, per-user layouts, contents and buttons."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import ValidationError

from conftest import ADMIN_PASSWORD, READER_PASSWORD, csrf_from, login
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
    InputField,
    Node,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginManifest,
    Series,
    Stat,
    Stats,
    Table,
    Text,
)
from majakka.core.plugins.manager import LoadedPlugin, PluginManager
from majakka.web.diagram import layout as diagram_layout
from majakka.web.tables import table_page

EVIL = "<script>alert(1)</script>"


ICON = "<path d='M4 4h16'/>"


class DemoPlugin(Plugin):
    manifest = PluginManifest(
        author="Someone",
        icon=ICON,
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
        ],
    )

    def __init__(self) -> None:
        self.pressed: list[tuple[str, str, dict[str, str]]] = []

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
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
        return ActionResult(message="Restarting.")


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
    assert _shown(client) == ["_core/overview", "_core/jobs", "_core/hosts"]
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
    assert _shown(setup_client) == ["_core/overview", "_core/jobs", "_core/hosts"]


def test_empty_dashboard_stays_empty_until_reset(client: TestClient) -> None:
    _save(client)
    assert _shown(client) == []
    client.post("/dashboard/reset", data={"csrf": csrf_from(client, "/")})
    assert len(_shown(client)) == 3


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
    assert len(_shown(client)) == 3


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
    assert "<h2>Critical &lt;b&gt;</h2>" in grid and "<h2>Group</h2>" in grid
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
    assert resize(place=1, **jobs) == 204  # also if it was still the default layout
    assert 'data-width="5" data-height="7"' in client.get("/").text
    assert _shown(client) == ["_core/overview", "_core/jobs", "_core/hosts"]
    # Another tab has moved it, or it is gone.
    assert resize(place=0, **jobs) == resize(place=9, **jobs) == resize(place=-1, **jobs) == 409
    for bad in ({"width": 13}, {"height": 0}, {"height": ""}):
        assert resize(place=1, **(jobs | bad)) == 400
    assert resize(**jobs) == 400
    assert client.post("/dashboard/size", data={"place": 1, **jobs}).status_code == 400  # no csrf
    # A panel of a plugin that is off now stays.
    _save(client, ("demo/all", 6, 4), ("_core/jobs", 6, 4))
    loaded = _plugins(client).pop("demo")
    assert resize(place=0, **jobs) == 204
    _plugins(client)["demo"] = loaded
    assert sorted(_shown(client)) == ["_core/jobs", "demo/all"]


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


def test_error_details_are_for_read_write_users(
    reader_client: TestClient, demo: DemoPlugin
) -> None:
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
def test_sizes_on_the_page_of_a_plugin(setup_client: TestClient, demo: DemoPlugin) -> None:
    c = setup_client

    def size(**form: Any) -> int:
        data = {"csrf": csrf_from(c, "/"), **form}
        return c.post("/dashboard/panels/demo/all/size", data=data).status_code

    def shown() -> str:
        page = c.get("/plugins/demo").text
        return page[page.index('data-panel="demo/all"') :].split("data-usual")[0]

    login(c, "reader", READER_PASSWORD)  # read-only is enough
    usual = shown()
    assert size(width=7, height=9) == size(width=8, height=9) == 204
    assert 'data-width="8" data-height="9"' in shown()
    assert 'data-width="8" data-height="9"' not in c.get("/").text  # the dashboard has its own
    for bad in ({"width": 13, "height": 1}, {"width": 1, "height": 0}, {"width": 3}):
        assert size(**bad) == 400
    assert c.post("/dashboard/panels/demo/all/size").status_code == 400  # no csrf
    assert c.post("/dashboard/panels/demo/nope/size", data={"csrf": "x"}).status_code >= 400
    c.cookies.clear()
    login(c, "admin", ADMIN_PASSWORD)
    assert shown() == usual
    c.cookies.clear()
    login(c, "reader", READER_PASSWORD)
    assert size() == 204 and shown() == usual


def test_plugins_can_have_a_page_in_the_sidebar(client: TestClient, demo: DemoPlugin) -> None:
    page = client.get("/plugins/demo").text
    assert page.count('aria-current="page"') == 1  # and not Plugins too
    assert 'href="/plugins/demo" title="Demo plugin" aria-current="page"' in page
    assert 'data-short="demo">Demo plugin<' in page
    assert "<small>Demo plugin</small>" not in page  # only on the dashboard
    assert "<small>Demo plugin</small>" in client.get("/").text
    assert "<h1>Demo plugin</h1>" in page and 'data-panel="demo/all"' in page
    assert client.get("/plugins/static_inventory").status_code == 404
    assert client.get("/plugins/nope").status_code == 404
    del _plugins(client)["demo"]
    assert 'href="/plugins/demo"' not in client.get("/").text


# ------------------------------------------------------------------ plugin API
def _ring(values: list[float] | None = None, **changed: Any) -> Chart:
    given = {"kind": "ring", "labels": ["A", "B"], "keys": ["a", "b"], "filter": "kind"} | changed
    return Chart(title="c", series=[Series(name="s", values=values or [1, 2])], **given)


def test_rings() -> None:
    assert _ring().keys == ["a", "b"]
    assert _ring(filter=None, keys=[]).filter is None


async def test_declared_panels_must_be_implemented() -> None:
    class NoPanel(Plugin):
        manifest = PluginManifest(
            author="Someone",
            icon=ICON,
            id="no_panel",
            short_name="x1",
            long_name="x",
            version="1",
            panels=[PanelSpec(id="a", title="A")],
        )

    class NoAction(Plugin):
        manifest = PluginManifest(
            author="Someone",
            icon=ICON,
            id="no_action",
            short_name="x1",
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
        lambda: PanelSpec(id="a", title="A", min_widht=300),
        lambda: PluginManifest(
            author="Someone",
            icon=ICON,
            id="xx",
            short_name="x1",
            long_name="x",
            version="1",
            panels=[PanelSpec(id="a", title="A")] * 2,
        ),
        lambda: PluginManifest(  # the button's action is not declared
            author="Someone",
            icon=ICON,
            id="xx",
            short_name="xx",
            long_name="x",
            version="1",
            panels=[PanelSpec(id="a", title="A", actions=["go"])],
        ),
        lambda: PluginManifest(  # a page needs panels
            author="Someone",
            icon=ICON,
            id="xx",
            short_name="xx",
            long_name="x",
            version="1",
            sidebar=True,
        ),
        lambda: PluginManifest(
            author="Someone", icon=ICON, id="xx", short_name="a.b", long_name="x", version="1"
        ),
        lambda: Stat(label="x", value=1, href="javascript:alert(1)"),
        lambda: Stat(label="x", value=1, href="//evil.example"),
        lambda: Table(columns=["a"], rows=[["1", "2"]]),
        lambda: Chart(title="c", labels=["a"], series=[Series(name="s", values=[1, 2])]),
        lambda: Chart(title="c", labels=["a"], series=[Series(name="s", values=[float("nan")])]),
        lambda: Chart(title="c", labels=["a"], series=[Series(name="s", values=[1])] * 9),
        lambda: PanelSpec(id="a", title="A", multiple=True),
        lambda: PanelSpec(
            id="a", title="A", settings=[InputField(name="p", label="P", type=FieldType.SECRET)]
        ),
        lambda: Cell(text="", status=HealthStatus.OK, dot=True),
        lambda: Cell(text="x", dot=True),
        lambda: _ring(values=[1, -1]),
        lambda: _ring(kind="bar"),
        lambda: _ring(keys=["a"]),
        lambda: _ring(keys=["a", "a"]),
        lambda: _ring(filter=None),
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
