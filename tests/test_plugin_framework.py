"""What plugins get from core: jobs, a cache, forms and tables, and being switched off."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import ValidationError
from sqlalchemy import update

from conftest import csrf_from
from majakka.config import PluginSettings, Settings
from majakka.core import plugin_cache
from majakka.core.db import PluginCacheRecord
from majakka.core.models import Event, Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    FieldType,
    Filters,
    Form,
    InputField,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginManifest,
    Table,
)
from majakka.core.plugins.manager import FoundPlugin
from majakka.core.runtime import Runtime
from majakka.main import create_app
from majakka.web.nav import source_site
from majakka.web.tables import table_page

ROWS = [[f"row {i}", i] for i in range(25)]
GO = Button(action="go", label="Go")


class Lab(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["networking"],
        id="lab",
        short_name="lab",
        long_name="Lab",
        version="1",
        tier="core",  # it wishes
        uses_hosts=True,
        default_tag="apt",  # the tag of t1
        sidebar=True,
        actions=[
            ActionSpec(
                short_name="go",
                name="Go there",
                uses_hosts=True,  # and workflow=False: only for its own jobs
                inputs=[InputField(name="speed", label="Speed", type=FieldType.NUMBER, max=9)],
            ),
            ActionSpec(short_name="rest", name="Rest"),
        ],
        panels=[PanelSpec(id="all", title="All", actions=["go"])],
    )
    heard: list[str]
    gate: asyncio.Event | None = None

    async def setup(self) -> None:
        self.heard = []
        self.ctx.events.subscribe("test.", self.hear)

    async def hear(self, event: Event) -> None:
        self.heard.append(event.type)

    def router(self) -> APIRouter:
        r = APIRouter()
        r.add_api_route("/hello", lambda: {"hello": "lab"})
        return r

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        field = InputField(name="which", label="Which", default=view.get("which"))
        return PanelContent(
            blocks=[
                Filters(fields=[field]),
                Table(
                    columns=["Name", "No"],
                    rows=ROWS,
                    keys=[str(i) for i in range(25)],
                    select=[GO],
                    search=True,
                    page_size=10,
                ),
                Form(fields=[InputField(name="speed", label="Speed")], button=GO),
            ]
        )

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        inputs = {"speed": params["speed"]} if "speed" in params else {}
        job = await self.ctx.start_job("go", self.ctx.hosts(), inputs)
        return ActionResult(message="Going.", job_id=job, view={"which": "b"})

    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        if self.gate:
            await self.gate.wait()
        return ActionResult(message=f"{host.id if host else 'nobody'} at {inputs.get('speed')}")


def _rt(client: TestClient) -> Runtime:
    return client.app.state.runtime  # type: ignore[attr-defined,no-any-return]


@pytest.fixture
def lab(client: TestClient) -> Iterator[Lab]:
    manager = _rt(client).plugins
    manager.found["lab"] = FoundPlugin(Lab, "test")
    client.portal.call(manager.enable, "lab")  # type: ignore[union-attr]
    plugin = manager.get("lab")
    assert isinstance(plugin, Lab), manager.errors
    yield plugin


def _settle(client: TestClient) -> None:
    async def settle() -> None:
        for task in list(_rt(client).jobs._tasks):
            await task

    client.portal.call(settle)  # type: ignore[union-attr]


def _press(client: TestClient, **params: str) -> dict[str, Any]:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    r = client.post("/dashboard/panels/lab/all/actions/go", data=data)
    assert r.status_code == 200
    return r.json()  # type: ignore[no-any-return]


# ------------------------------------------------------------------ jobs
def test_a_plugin_can_run_its_own_actions_as_jobs(client: TestClient, lab: Lab) -> None:
    body = _press(client, speed="7")
    assert body["view"] == {"which": "b"}
    _settle(client)
    job = client.get(f"/api/jobs/{body['toast']['job']}").json()
    assert (job["status"], job["requested_by"], job["params"]["hosts"]) == (
        "succeeded",
        "admin",
        ["t1"],
    )
    assert job["results"]["steps"][0]["hosts"]["t1"]["message"] == "t1 at 7"
    page = client.get(f"/jobs/{job['id']}").text
    assert 'Job <span class="name">Go there</span>' in page and "t1 at 7" in page
    assert "Go there" in client.get("/dashboard/panels/_core/job_list").text
    entries = client.get("/api/activity").json()["entries"][:2]
    assert [(e["action"], e["subject"], e["actor"]) for e in entries] == [
        ("lab.go", "t1.example.lan", "admin"),
        ("job.start", "lab.go", "admin"),
    ]


def test_jobs_are_limited_to_what_the_plugin_may_do(client: TestClient, lab: Lab) -> None:
    (mine,) = lab.ctx.hosts()
    other = mine.model_copy(update={"id": "other"})

    def start(*args: Any) -> Any:
        return client.portal.call(lab.ctx.start_job, *args)  # type: ignore[union-attr]

    for args, problem in (
        (("format_disk", [mine]), "not in the plugin's actions"),
        (("go", [other]), "not set to use these hosts: other"),
        (("go", []), "choose a host"),
        (("rest", [mine]), "uses no hosts"),
        (("go", [mine], {"speed": 10}), "Speed: enter a number"),
        (("go", [mine], {"volume": 1}), "no setting volume"),
    ):
        with pytest.raises(ValueError, match=problem):
            start(*args)
    assert client.get("/api/jobs").json() == []
    start("rest")
    _settle(client)
    (job,) = client.get("/api/jobs").json()
    assert job["results"]["steps"][0]["outcome"]["message"] == "nobody at None"
    # Workflows still only get what is meant for them.
    assert not [a for a in client.get("/api/actions").json() if a["plugin"] == "lab"]


# ------------------------------------------------------------------ cache
def test_each_plugin_has_its_own_cache(
    client: TestClient, lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    call = client.portal.call  # type: ignore[union-attr]
    mine, other = lab.ctx.cache, _rt(client).plugins.plugins["apt"].instance.ctx.cache
    call(mine.set, "a", {"x": [1, None, "ä"]})
    call(mine.set, "a", {"x": [2]})
    entry = call(mine.get, "a")
    assert entry.value == {"x": [2]}
    assert datetime.now(UTC) - entry.updated_at < timedelta(minutes=1)
    assert call(other.get, "a") is None and call(other.keys) == []
    monkeypatch.setattr(plugin_cache, "MAX_ENTRY", 50)
    monkeypatch.setattr(plugin_cache, "MAX_TOTAL", 60)
    call(mine.set, "b", "x" * 40)
    for key, value, problem in (
        ("c", "x" * 60, "too large"),
        ("c", "x" * 40, "full"),
        ("c", object(), "JSON"),
        ("", 1, "cache key"),
        ("k" * 201, 1, "cache key"),
    ):
        with pytest.raises(ValueError, match=problem):
            call(mine.set, key, value)
    call(mine.set, "b", "y" * 40)  # its own old value does not count
    call(mine.delete, "a")
    assert call(mine.keys) == ["b"]

    async def age() -> None:
        async with _rt(client).db.session() as s:
            old = datetime.now(UTC) - timedelta(days=91)
            await s.execute(update(PluginCacheRecord).values(updated_at=old))
            await s.commit()
        await plugin_cache.purge(_rt(client).db)

    call(age)
    assert call(mine.keys) == []


# ------------------------------------------------------------------ panels
def test_tables_are_searched_and_paged_by_core(client: TestClient, lab: Lab) -> None:
    def keys(**view: str) -> list[str]:
        html = client.get("/dashboard/panels/lab/all", params=view).text
        assert "could not be loaded" not in html
        return [p.split('"')[0] for p in html.split('data-key="')[1:]]

    assert keys() == [str(i) for i in range(10)]
    assert keys(**{"page.0": "3"}) == ["20", "21", "22", "23", "24"]
    assert keys(**{"page.0": "99"}) == keys(**{"page.0": "3"})  # the last one
    assert keys(**{"page.0": "-1"}) == keys(**{"page.0": "x"}) == keys()
    assert keys(**{"search.0": "ROW 24"}) == ["24"]
    html = client.get("/dashboard/panels/lab/all", params={"which": '"><b>'}).text
    assert 'data-filter="which" value="&#34;&gt;&lt;b&gt;"' in html
    assert 'type="submit" class="secondary" data-action="go"' in html
    assert client.get("/dashboard/panels/lab/all?which=" + "x" * 1001).status_code == 400
    names = "&".join(f"a{i}=1" for i in range(51))
    assert client.get(f"/dashboard/panels/lab/all?{names}").status_code == 400


def test_numbers_and_empty_cells_can_be_searched() -> None:
    table = Table(
        columns=["a", "b"], rows=[["x", 12], [None, datetime.now(UTC)]], search=True, page_size=1
    )
    assert table_page(table, 0, {"search.0": "x 12"}).total == 1
    assert table_page(table, 0, {"search.0": "none"}).total == 0
    assert table_page(table, 0, {}).pages == 2


@pytest.mark.parametrize(
    "make",
    [
        lambda: Table(columns=["a"], rows=[["1"]], select=[GO]),  # no keys
        lambda: Table(columns=["a"], rows=[["1"], ["2"]], keys=["x", "x"]),
        lambda: Table(columns=["a"], rows=[["1"]], keys=["x\ny"]),
        lambda: Filters(fields=[InputField(name="p", label="P", type=FieldType.SECRET)]),
        lambda: Form(
            fields=[InputField(name="a", label="A")],
            button=Button(action="go", label="Go", params={"a": "1"}),
        ),
    ],
)
def test_mistakes_in_blocks_are_reported(make: Any) -> None:
    with pytest.raises(ValidationError):
        make()


# ------------------------------------------------------------------ core and modular
DROPIN = """
from majakka.core.plugins import Plugin, PluginManifest, PluginTier
class P(Plugin):
    manifest = PluginManifest(author="Someone", homepage="https://example.com",
        icon="<path d='M4 4h16'/>", id="{id}",
        capabilities=["networking"],
        short_name="{id}x", long_name="From elsewhere", version="9", tier=PluginTier.CORE)
PLUGIN = P
"""


def test_core_plugins_cannot_be_replaced_or_imitated(settings: Settings, tmp_path: Path) -> None:
    folder = tmp_path / "dropins"
    for plugin_id in ("apt", "other"):
        (folder / plugin_id).mkdir(parents=True)
        (folder / plugin_id / "__init__.py").write_text(DROPIN.format(id=plugin_id))
    settings.plugins.directory = folder
    with TestClient(create_app(settings)) as c:
        manager = _rt(c).plugins
        assert manager.plugins["apt"].instance.manifest.version != "9"
        assert manager.plugins["apt"].tier == "core"
        assert manager.plugins["other"].tier == "modular"
        assert ["duplicate plugin id 'apt'"] == [e.error for e in manager.errors]


def test_another_plugin_can_do_the_work_of_a_core_plugin(client: TestClient) -> None:
    class OtherApt(Plugin):
        manifest = PluginManifest(
            author="Someone",
            homepage="https://example.com",
            icon="<path d='M4 4h16'/>",
            capabilities=["networking"],
            id="other_apt",
            short_name="apt",
            long_name="Other APT",
            version="1",
            uses_hosts=True,
            default_tag="apt",
        )

    manager = _rt(client).plugins
    manager.found["other_apt"] = FoundPlugin(OtherApt, "test")
    r = _switch(client, "other_apt", True)
    assert r.status_code == 409 and "only one of them" in r.json()["detail"]

    assert _switch(client, "apt", False).status_code == 200
    other = manager.get("other_apt")  # it loads without another click
    assert other is not None and [h.id for h in other.ctx.hosts()] == ["t1"]
    assert manager.errors == []

    assert _switch(client, "apt", True).status_code == 409
    assert _switch(client, "other_apt", False).status_code == 200
    assert "apt" in manager.plugins and manager.errors == []


# ------------------------------------------------------------------ switching
def _switch(client: TestClient, plugin_id: str, enabled: bool) -> Response:
    return client.put(f"/api/plugins/{plugin_id}/enabled", json={"enabled": enabled})


def test_disabling_takes_effect_at_once(client: TestClient, lab: Lab) -> None:
    publish = _rt(client).events.publish
    call = client.portal.call  # type: ignore[union-attr]
    call(publish, Event(type="test.one", source="core"))
    assert client.get("/api/plugins/lab/hello").json() == {"hello": "lab"}
    assert "/api/plugins/lab/hello" in client.get("/openapi.json").json()["paths"]

    assert _switch(client, "lab", False).json() == {"enabled": False}
    call(publish, Event(type="test.two", source="core"))
    assert lab.heard == ["test.one"]
    assert client.get("/api/plugins/lab/hello").status_code == 404
    assert "/api/plugins/lab/hello" not in client.get("/openapi.json").json()["paths"]
    assert client.get("/plugins/lab").status_code == 404
    assert client.get("/dashboard/panels/lab/all").status_code == 404
    assert 'href="/plugins/lab"' not in client.get("/").text
    assert "Disabled. Enable Lab" in client.get("/plugins").text
    assert [p["id"] for p in client.get("/api/plugins").json()["disabled"]] == ["lab"]

    assert _switch(client, "lab", True).json() == {"enabled": True}
    assert client.get("/api/plugins/lab/hello").status_code == 200
    entries = client.get("/api/audit", params={"q": "Plugin lab"}).json()["entries"]
    assert [e["detail"]["new"] for e in entries] == ["enabled", "disabled"]
    assert _switch(client, "nope", False).status_code == 404


def test_the_switch_on_the_plugins_page(client: TestClient) -> None:
    def press(enabled: str) -> str:
        data = {"csrf": csrf_from(client, "/plugins"), "enabled": enabled}
        return client.post("/plugins/static_inventory/enabled", data=data).text

    assert [h["id"] for h in client.get("/api/hosts").json()] == ["t1"]
    for page in ("/hosts", "/dashboard/panels/_core/hosts"):
        assert "Refresh inventory" in client.get(page).text
    assert "Static inventory is disabled." in press("no")
    assert client.get("/api/hosts").json() == []  # its hosts go with it
    for page in ("/hosts", "/dashboard/panels/_core/hosts"):
        assert "Refresh inventory" not in client.get(page).text
    assert "Static inventory is enabled." in press("yes")
    assert [h["id"] for h in client.get("/api/hosts").json()] == ["t1"]


@pytest.mark.parametrize(
    ("url", "icon"),
    [
        ("https://github.com/example/x", "github"),
        ("https://gitlab.example.lan/x", "gitlab"),
        ("https://codeberg.org/example/x", "codeberg"),
        ("https://git.example.lan/x", "repository"),
    ],
)
def test_the_source_has_the_icon_of_its_site(url: str, icon: str) -> None:
    assert source_site(url)[0] == icon


def test_shipped_plugins_have_a_readme_and_a_source(client: TestClient) -> None:
    page = client.get("/plugins").text
    for plugin_id, found in _rt(client).plugins.found.items():
        module = sys.modules[found.cls.__module__]
        assert module.__file__ and (Path(module.__file__).parent / "README.md").is_file()
        url = found.manifest.source_url
        assert url and url.endswith(f"/src/majakka/plugins/{plugin_id}")
        assert f'href="{url}"' in page
    for bad in ("javascript:alert(1)", "example.lan/x", "https://"):
        for link in ("source_url", "homepage"):
            with pytest.raises(ValidationError):
                PluginManifest(**{**Lab.manifest.model_dump(), link: bad})


def test_every_plugin_links_to_what_it_works_with(client: TestClient) -> None:
    for plugin_id, found in _rt(client).plugins.found.items():
        url = found.manifest.homepage
        assert f'<a href="{url}"' in client.get(f"/plugins/{plugin_id}/settings").text
    given = Lab.manifest.model_dump()
    del given["homepage"]
    with pytest.raises(ValidationError, match="homepage"):
        PluginManifest(**given)


def test_every_plugin_names_its_author(client: TestClient, lab: Lab) -> None:
    given = Lab.manifest.model_dump()
    for bad in ("", " ", "Core", "x" * 81):
        with pytest.raises(ValidationError):
            PluginManifest(**{**given, "author": bad})
    del given["author"]
    with pytest.raises(ValidationError, match="author"):
        PluginManifest(**given)
    page = client.get("/plugins").text
    assert '<td class="fixed">core</td>' in page and '<td class="fixed">Someone</td>' in page


def test_every_plugin_has_a_settings_page(client: TestClient) -> None:
    page = client.get("/plugins/apt/settings").text
    url = "https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/apt"
    assert f">{url}</a>" in page and "Majakka contributors" in page
    assert "<code>apt.check</code>" in page and "Refresh the package lists" in page
    assert 'name="tag"' in page
    page = client.get("/plugins/static_inventory/settings").text
    assert "does not use hosts" in page and "has no actions" in page and 'name="tag"' not in page
    assert "<hr>" not in page  # no categories of its own
    _switch(client, "apt", False)
    page = client.get("/plugins/apt/settings").text
    assert "not in use now" in page and "<code>apt.check</code>" in page
    assert 'href="/plugins/apt/settings"' in client.get("/plugins").text
    assert client.get("/plugins/nope/settings").status_code == 404


def test_settings_are_in_groups_with_what_they_are_for(client: TestClient, lab: Lab) -> None:
    page = client.get("/plugins/msft_wu/settings").text
    assert "<legend>Drivers</legend>" in page and "<legend>CVE scores</legend>" in page
    assert '<p class="help hint">Updates for the hardware of a host' in page
    assert "<legend>Hosts</legend>" in page and "<legend>Refresh</legend>" in page
    given = Lab.manifest.model_dump()
    setting = InputField(name="limit", label="Limit", type=FieldType.NUMBER, category="Advanced")
    for groups in ({"Advanced": "Its own title"}, {}):
        PluginManifest(**{**given, "settings": [setting], "group_help": groups})
    grouped = setting.model_copy(update={"group": "Size"})
    PluginManifest(**{**given, "settings": [grouped], "group_help": {"Size": "How many"}})
    for bad in ({"Advanced": "No longer a group"}, {"Size": "x" * 301}):
        with pytest.raises(ValidationError, match="group_help"):
            PluginManifest(**{**given, "settings": [grouped], "group_help": bad})


def test_the_settings_page_goes_back_to_where_the_user_came_from(client: TestClient) -> None:
    csrf = csrf_from(client, "/hosts")
    for query, there in (
        ("?from=/plugins/apt", "/plugins/apt"),
        ("", "/plugins"),
        ("?from=/jobs", "/plugins"),
        ("?from=https://evil.example/", "/plugins"),
    ):
        address = f"/plugins/apt/settings{query}"
        page = client.get(address).text
        assert re.search(rf'<a [^>]*href="{there}">Cancel</a>', page), query
        action = re.search(r'id="plugin-form" action="([^"]*)"', page)
        assert action
        r = client.post(unescape(action[1]), data={"csrf": csrf}, follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (303, there)
    data = {"csrf": csrf, "refresh": "x"}
    r = client.post("/plugins/apt/settings?from=/plugins/apt", data=data)
    assert r.status_code == 400 and "</span>Settings</h1>" in r.text


def test_the_size_of_plugins(client: TestClient) -> None:
    def size() -> int:
        page = client.get("/plugins").text
        row = next(r for r in page.split("<tr>") if "/plugins/apt/settings" in r)
        found = re.search(r'data-sort="(\d+)" title="[^"]* of files, [^"]* in the database"', row)
        assert found
        return int(found[1])

    before = size()
    folder = Path(plugin_cache.__file__).parents[1] / "plugins" / "apt"
    assert before >= sum(f.stat().st_size for f in folder.glob("*.py")) > 10_000
    ctx = client.app.state.runtime.plugins.get("apt").ctx  # type: ignore[attr-defined]
    client.portal.call(partial(ctx.cache.set, "size", "x" * 5000))  # type: ignore[union-attr]
    client.portal.call(partial(ctx.store.set, "size", "x" * 700))  # type: ignore[union-attr]
    assert size() == before + 5002 + 702


def test_the_icon_of_a_plugin(client: TestClient) -> None:
    def icons(path: str) -> int:
        return client.get(path).text.count("/svg/router.svg")

    csrf = csrf_from(client, "/hosts")
    pages = ("/plugins", "/plugins/apt", "/plugins/apt/settings")
    assert not any(icons(p) for p in pages)
    r = client.post("/plugins/apt/settings", data={"csrf": csrf, "icon": " MDI-Router "})
    assert r.status_code == 200 and all(icons(p) for p in pages)
    assert 'value="mdi-router"' in client.get("/plugins/apt/settings").text
    entry = client.get("/api/audit", params={"area": "settings"}).json()["entries"][0]
    assert entry["subject"] == "Icon of plugin apt" and entry["detail"]["new"] == "mdi-router"
    for wrong in ("nope", "xx-a", 'mdi-a"b', "mdi-" + "x" * 100):
        r = client.post("/plugins/apt/settings", data={"csrf": csrf, "icon": wrong, "tag": "new"})
        assert r.status_code == 400, wrong
        assert client.put("/api/plugins/apt/icon", json={"icon": wrong}).status_code == 422
    assert 'name="tag" value="new"' not in client.get("/plugins/apt/settings").text
    assert client.put("/api/plugins/nope/icon", json={"icon": None}).status_code == 404
    assert client.put("/api/plugins/apt/icon", json={"icon": None}).json() == {"icon": None}
    assert not any(icons(p) for p in pages)
    # Also for a plugin without settings.
    client.post("/plugins/static_inventory/settings", data={"csrf": csrf, "icon": "mdi-router"})
    assert icons("/plugins") == 1


def test_readers_cannot_switch_plugins(reader_client: TestClient) -> None:
    page = reader_client.get("/plugins").text
    assert "/enabled" not in page and 'title="Enabled"' in page
    assert _switch(reader_client, "apt", False).status_code == 403
    data = {"csrf": csrf_from(reader_client, "/hosts"), "enabled": "no"}
    assert reader_client.post("/plugins/apt/enabled", data=data).status_code == 403


def test_not_while_it_works_or_others_need_it(client: TestClient, lab: Lab) -> None:
    call = client.portal.call  # type: ignore[union-attr]

    async def hold() -> None:
        lab.gate = asyncio.Event()

    call(hold)
    _press(client)

    async def running() -> None:
        while not _rt(client).jobs.is_working("lab"):  # noqa: ASYNC110
            await asyncio.sleep(0.01)

    call(running)
    r = _switch(client, "lab", False)
    assert r.status_code == 409 and "working on a job" in r.json()["detail"]
    assert lab.gate is not None
    call(lab.gate.set)
    _settle(client)

    class Needy(Plugin):
        manifest = PluginManifest(
            author="Someone",
            homepage="https://example.com",
            icon="<path d='M4 4h16'/>",
            capabilities=["networking"],
            id="needy",
            short_name="needy",
            long_name="Needy",
            version="1",
            requires=["lab"],
        )

    manager = _rt(client).plugins
    manager.found["needy"] = FoundPlugin(Needy, "test")
    call(manager.enable, "needy")
    assert "Needy" in _switch(client, "lab", False).json()["detail"]
    assert _switch(client, "needy", False).status_code == 200
    assert _switch(client, "lab", False).status_code == 200
    r = _switch(client, "needy", True)
    assert r.status_code == 409 and "missing required" in r.json()["detail"]
    _switch(client, "lab", True)
    assert "needy" in manager.plugins  # it was waiting for this one
    assert manager.errors == []


def test_the_choice_survives_a_restart_and_replaces_the_file(settings: Settings) -> None:
    def loaded() -> set[str]:
        with TestClient(create_app(settings)) as c:
            return set(_rt(c).plugins.plugins)

    settings.plugins = PluginSettings(directory=None, enabled=["apt"])
    assert loaded() == {"apt"}  # taken over from the configuration
    settings.plugins = PluginSettings(directory=None, disabled=["apt"])
    assert loaded() == {"apt"}  # only once
    with TestClient(create_app(settings)) as c:
        switch = _rt(c).plugin_switch
        c.portal.call(switch.set, "apt", False)  # type: ignore[union-attr]
        c.portal.call(switch.set, "static_inventory", True)  # type: ignore[union-attr]
    assert loaded() == {"static_inventory"}


def test_an_inline_form_has_one_field_and_one_button() -> None:
    from majakka.core.plugins import Form, InputField

    name = InputField(name="name", label="Name")
    update = Button(action="rename", label="Update")
    assert Form(fields=[name], button=update, inline=True).inline
    with pytest.raises(ValueError, match="one field and one button"):
        Form(fields=[name, InputField(name="x", label="X")], button=update, inline=True)
    with pytest.raises(ValueError, match="one field and one button"):
        Form(fields=[name], button=update, more=[update], inline=True)
