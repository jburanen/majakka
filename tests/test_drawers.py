"""Drawers: the plugin API, who can open them, their contents, and what a Save sends and answers."""

from __future__ import annotations

import json
import re
from html import unescape
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import ADMIN_PASSWORD, READER_PASSWORD, csrf_from, drawer_get, login
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    Buttons,
    DrawerContent,
    DrawerGroup,
    DrawerSpec,
    Fields,
    FieldType,
    InputField,
    PageSpec,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginManifest,
    Question,
    Rows,
    Switch,
    Text,
    drawer_href,
    rows_of,
)
from majakka.core.plugins.manager import LoadedPlugin
from majakka.web.drawer_routes import layout_of

EVIL = "<script>alert(1)</script>"
PORTS = Rows(name="ports", columns=[InputField(name="port", label="Port", max_length=8)])
SAVE = Button(action="save", label="Save", params={"id": "7"})


def _content(*parts: Any, **more: Any) -> DrawerContent:
    return DrawerContent(columns=[[DrawerGroup(title="G", parts=list(parts))]], **more)


class DemoPlugin(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["networking"],
        id="demo",
        short_name="demo",
        long_name="Demo plugin",
        version="1",
        actions=[
            ActionSpec(short_name="save", name="Save a VM"),
            ActionSpec(short_name="delete", name="Delete a VM"),
        ],
        sidebar=True,
        pages=[PageSpec(id="vm", title="VM", about="id")],
        panels=[
            PanelSpec(id="all", title="Everything", shares=["on"]),
            PanelSpec(id="one", title="One VM", page="vm"),
        ],
        drawers=[
            DrawerSpec(id="add", title="Add a VM", actions=["save"], button="Add VM"),
            DrawerSpec(
                id="vm",
                title="VM",
                columns=2,
                actions=["save", "delete"],
                button="Edit VM",
                icon="pencil",
                page="vm",
            ),
            DrawerSpec(id="secret", title="Secret", actions=["save", "delete"], admin_only=True),
        ],
    )

    def __init__(self) -> None:
        self.pressed: list[tuple[str, str, dict[str, str]]] = []

    async def panel(self, panel_id: str) -> PanelContent:
        edit = Button(drawer="vm", label="Edit it", icon="pencil", params={"id": "7"})
        return PanelContent(blocks=[Buttons(items=[edit])])

    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        if view.get("id") == "gone":
            raise ValueError(f"There is no VM {EVIL}.")
        if view.get("id") == "broken":
            raise RuntimeError("no route")
        if view.get("id") == "undeclared":
            return _content(save=Button(action="other", label="Save"))
        rows: list[list[str | None]] = [["80"], [None]]
        return _content(
            Text(label="Server", text=EVIL),
            Switch(label="Disk", choices={"a": "First", "b": "Second"}, default="b"),
            Fields(fields=[InputField(name="size", label="Size", default="10")], shown_for="b"),
            PORTS.model_copy(update={"rows": rows}),
            name=view.get("id", ""),
            save=SAVE,
            delete=Button(action="delete", label="Delete VM", confirm="Sure?", danger=True),
        )

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        self.pressed.append((drawer_id, action, params))
        size = params.get("size")
        if size == "bad":
            return ActionResult(ok=False, message="", errors={"size": "Not a size."})
        if size == "crash":
            raise RuntimeError("boom")
        if size == "ask" and params.get("confirmed") != "true":
            return ActionResult(message="Really?", ask=Question(text="Really?"))
        return ActionResult(message="Saved.", href="/plugins/demo")


@pytest.fixture
def demo(setup_client: TestClient) -> DemoPlugin:
    plugin = DemoPlugin()
    plugins = setup_client.app.state.runtime.plugins.plugins  # type: ignore[attr-defined]
    plugins["demo"] = LoadedPlugin(plugin, "test")
    return plugin


def _press(client: TestClient, action: str, drawer: str = "vm", **params: str) -> Any:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    return client.post(f"/drawers/demo/{drawer}/actions/{action}", data=data)


# ------------------------------------------------------------------ the plugin API
@pytest.mark.parametrize(
    "drawers",
    [
        [DrawerSpec(id="a", title="A", actions=["nope"])],
        [DrawerSpec(id="a", title="A"), DrawerSpec(id="a", title="B")],
        [DrawerSpec(id="a", title="A", button="Add", page="nope")],
    ],
)
def test_the_manifest_is_checked(drawers: list[DrawerSpec]) -> None:
    given = DemoPlugin.manifest.model_dump(exclude={"drawers"})
    assert PluginManifest(**given, drawers=DemoPlugin.manifest.drawers).drawers
    with pytest.raises(ValidationError, match="drawer"):
        PluginManifest(**given, drawers=drawers)


def test_contents_are_checked() -> None:
    size = Fields(fields=[InputField(name="size", label="Size")])
    switch = Switch(label="S", choices={"a": "A"})
    assert _content(size, switch, save=SAVE).buttons() == [SAVE]
    for wrong in (
        lambda: _content(size, size),
        lambda: _content(size, Rows(name="size", columns=PORTS.columns)),
        lambda: _content(Fields(fields=[InputField(name="id", label="Id")]), save=SAVE),
        lambda: _content(switch, switch),
        lambda: _content(size.model_copy(update={"shown_for": "a"})),
        lambda: _content(save=Button(drawer="vm", label="Next")),
        lambda: Switch(label="S", choices={"a": "A"}, default="b"),
        lambda: Rows(name="x", columns=PORTS.columns, rows=[["1", "2"]]),
        lambda: Rows(name="x", columns=[InputField(name="n", label="N", type=FieldType.NUMBER)]),
        lambda: DrawerSpec(id="a", title="A", page="vm"),
        lambda: Button(label="Nothing"),
        lambda: ActionResult(errors={"size": "?"}),
    ):
        with pytest.raises(ValidationError):
            wrong()


def test_rows_from_a_browser() -> None:
    assert rows_of({}, PORTS) == []
    assert rows_of({"ports": '[[" 80 "], [""], [null], ["443"]]'}, PORTS) == [["80"], ["443"]]
    two = Rows(name="env", columns=[*PORTS.columns, InputField(name="value", label="Value")])
    assert rows_of({"env": '[["A", null], ["", ""]]'}, two) == [["A", None]]
    for bad in ("x", '{"a": 1}', '[["a", "b"]]', "[[1]]", '["80"]', '[["123456789"]]'):
        with pytest.raises(ValueError, match=r"^(The rows could not|Port: use up to 8)"):
            rows_of({"ports": bad}, PORTS)
    with pytest.raises(ValueError):
        rows_of({"ports": json.dumps([["1"]] * 501)}, PORTS)


def test_the_address_of_a_drawer() -> None:
    href = drawer_href("demo", "vm", {"id": "a&b"}, "/plugins/demo/pages/vm?id=1")
    address = parse_qs(urlsplit(href).query)
    assert address == {"id": ["1"], "drawer": ["/drawers/demo/vm?id=a%26b"]}
    assert drawer_href("demo", "add") == "/plugins/demo?drawer=%2Fdrawers%2Fdemo%2Fadd"


# ------------------------------------------------------------------ in the browser
def test_what_a_drawer_shows(client: TestClient, demo: DemoPlugin) -> None:
    r = drawer_get(client, "/drawers/demo/vm?id=7")
    assert r.status_code == 200 and "<html" not in r.text and "x-majakka-drawer" in r.headers
    assert EVIL not in r.text and "&lt;script&gt;" in r.text
    assert '<span class="name">7</span>' in r.text
    assert re.search(r'value="b" data-switch checked', r.text)
    assert 'data-shown-for="b"' in r.text and "Not shown: type to change it" in r.text
    save, delete = r.text.index('data-action="save"'), r.text.index('data-action="delete"')
    assert save < delete and 'data-confirm="Sure?"' in r.text
    assert f'data-params="{{"id": "{7}"}}"' in unescape(r.text)

    gone = drawer_get(client, "/drawers/demo/vm?id=gone")
    assert gone.status_code == 404 and "There is no VM &lt;script&gt;" in gone.text
    assert "x-majakka-drawer" in gone.headers and "drawer-form" not in gone.text
    for broken in ("broken", "undeclared"):
        r = drawer_get(client, f"/drawers/demo/vm?id={broken}")
        assert r.status_code == 502 and "could not be loaded" in r.text
    assert drawer_get(client, "/drawers/demo/nope").status_code == 404
    assert drawer_get(client, "/drawers/nope/vm").status_code == 404


def test_an_address_opens_the_drawer_over_its_page(client: TestClient, demo: DemoPlugin) -> None:
    r = client.get("/drawers/demo/vm?id=7", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/plugins/demo?drawer=%2Fdrawers%2Fdemo%2Fvm%3Fid%3D7"
    r = client.get("/hosts/new", follow_redirects=False)
    assert r.headers["location"] == "/hosts?drawer=%2Fhosts%2Fnew"


def test_buttons_for_drawers(client: TestClient, demo: DemoPlugin) -> None:
    main = client.get("/plugins/demo").text
    assert "Add VM" in main and "Edit VM" not in main
    # After the widgets, and left of the pencil that customizes the page. Hosts does the same.
    assert main.index('id="widgets"') < main.index("Add VM") < main.index('id="customize"')
    hosts = client.get("/hosts").text
    assert hosts.index('id="widgets"') < hosts.index("Add Host") < hosts.index('id="customize"')
    page = client.get("/plugins/demo/pages/vm?id=7&drawer=/x").text
    assert "Add VM" not in page
    # About what the page is about, so beside its name, and over the same page.
    assert page.index('class="name">7<') < page.index("Edit VM") < page.index('class="actions"')
    href = "/plugins/demo/pages/vm?id=7&amp;drawer=%2Fdrawers%2Fdemo%2Fvm%3Fid%3D7"
    assert f'href="{href}"' in page
    panel = client.get("/dashboard/panels/demo/all").text
    assert 'href="/plugins/demo?drawer=%2Fdrawers%2Fdemo%2Fvm%3Fid%3D7"' in panel


def test_saving(client: TestClient, demo: DemoPlugin) -> None:
    body = _press(client, "save", id="7", size="10").json()
    assert body["ok"] and body["href"] == "/plugins/demo"
    assert body["toast"]["message"] == "Saved."
    assert demo.pressed == [("vm", "save", {"id": "7", "size": "10"})]
    log = client.get("/api/activity", params={"area": "demo"}).json()["entries"]
    assert [x["action"] for x in log] == ["demo.save"]
    assert '"10"' not in json.dumps(log)  # the names of the fields, but not what was entered

    body = _press(client, "save", size="bad").json()
    assert body == {"ok": False, "message": "", "errors": {"size": "Not a size."}}
    body = _press(client, "save", size="ask").json()
    assert body["ok"] and body["ask"]["text"] == "Really?" and "toast" not in body
    assert _press(client, "save", size="ask", confirmed="true").json()["toast"]
    body = _press(client, "save", size="crash").json()
    assert not body["ok"] and "This didn't work" in body["message"]
    # Neither the question nor the wrong field was a change.
    log = client.get("/api/activity", params={"area": "demo"}).json()["entries"]
    assert len(log) == 3


def test_what_is_sent_is_checked(client: TestClient, demo: DemoPlugin) -> None:
    assert _press(client, "delete", drawer="add").status_code == 404  # not one of its actions
    url = "/drawers/demo/vm/actions/save"
    assert client.post(url, data={"params": "{}"}).status_code == 400  # no csrf
    data = {"csrf": csrf_from(client, "/hosts"), "params": '{"a": 1}'}
    assert client.post(url, data=data).status_code == 400
    assert demo.pressed == []


def test_only_for_those_who_may(client: TestClient, demo: DemoPlugin) -> None:
    assert drawer_get(client, "/drawers/demo/secret").status_code == 200
    client.post("/logout", data={"csrf": csrf_from(client, "/hosts")})
    out = drawer_get(client, "/drawers/demo/vm")  # to the sign-in page
    assert "x-majakka-drawer" not in out.headers and "drawer-form" not in out.text
    login(client, "reader", READER_PASSWORD)
    assert drawer_get(client, "/drawers/demo/vm").status_code == 403
    assert _press(client, "save").status_code == 403 and demo.pressed == []
    assert "Add VM" not in client.get("/plugins/demo").text
    assert "drawer=" not in client.get("/dashboard/panels/demo/all").text
    client.post("/logout", data={"csrf": csrf_from(client, "/hosts")})
    login(client, "admin", ADMIN_PASSWORD)


def test_what_a_switch_is_about_is_in_one_frame_with_it() -> None:
    pair = [InputField(name="key", label="Key"), InputField(name="value", label="Value")]
    size = Fields(fields=[InputField(name="size", label="Size")], shown_for="a")
    general = DrawerGroup(title="General", parts=[Text(text="All of it")])
    service = DrawerGroup(title="Service", parts=[Switch(label="S", choices={"a": "A"}), size])
    ports = DrawerGroup(title="Ports", parts=[PORTS.model_copy(update={"shown_for": "a"})])
    env = DrawerGroup(title="Env", parts=[Rows(name="env", columns=pair, shown_for="a")])
    found = layout_of(DrawerContent(columns=[[general], [service], [ports, env]]))
    assert found.columns == [[general]] and found.frame == service
    assert found.beside == [ports] and found.below == [env]
    plain = layout_of(DrawerContent(columns=[[general], [DrawerGroup(title="P", parts=[PORTS])]]))
    assert plain.frame is None and len(plain.columns) == 2
