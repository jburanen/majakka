"""What a plugin knows about who asked for something, and a secret of several lines in a drawer."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import csrf_from, drawer_get
from majakka.config import Settings
from majakka.core.events import EventBus, PluginEvents
from majakka.core.logbook import acting_as, current_actor
from majakka.core.models import Event, Host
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
    PanelContent,
    PanelSpec,
    Plugin,
    PluginManifest,
    Rows,
)
from majakka.core.plugins.manager import FoundPlugin

# Not a real key. With an indented line, an empty one, and a line break at the end.
KEY = (
    "-----BEGIN DEMO KEY-----\n  c2VjcmV0LWxpbmUtb25l\n\n"
    "c2VjcmV0LWxpbmUtdHdv+/=\n-----END DEMO KEY-----\n"
)
PARTS = ("DEMO KEY", "c2VjcmV0LWxpbmUtb25l", "c2VjcmV0LWxpbmUtdHdv")
GO = Button(action="go", label="Go")


class Who(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["networking"],
        id="who",
        short_name="who",
        long_name="Who",
        version="1",
        sidebar=True,
        actions=[
            ActionSpec(short_name="go", name="Go", workflow=True),
            ActionSpec(short_name="save", name="Save"),
        ],
        panels=[PanelSpec(id="all", title="All", actions=["go"])],
        drawers=[DrawerSpec(id="key", title="Key", actions=["save"])],
    )

    async def setup(self) -> None:
        self.names: list[tuple[str, str]] = []
        self.keys: list[str] = []
        self.ctx.events.subscribe("job.succeeded", self._heard)
        self._note("setup")
        self.wake = asyncio.Event()
        self.background = asyncio.create_task(self._loop())

    async def teardown(self) -> None:
        self.background.cancel()

    def _note(self, where: str) -> None:
        self.names.append((where, self.ctx.current_user()))

    async def _loop(self) -> None:
        await self.wake.wait()
        self._note("background")

    async def _heard(self, event: Event) -> None:
        self._note("event")

    async def panel(self, panel_id: str) -> PanelContent:
        return PanelContent(blocks=[Buttons(items=[GO])])

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        self._note("button")
        return ActionResult(message="Going.", job_id=await self.ctx.start_job("go"))

    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        field = InputField(name="private_key", label="Private key", type=FieldType.SECRET_TEXT)
        return DrawerContent(
            columns=[[DrawerGroup(title="Key", parts=[Fields(fields=[field])])]],
            save=Button(action="save", label="Save"),
        )

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        self._note("drawer")
        self.keys.append(params["private_key"])
        return ActionResult(message="Saved.")

    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        self._note("action")
        return ActionResult(message="Done.")


def _rt(c: TestClient) -> Any:
    return c.app.state.runtime  # type: ignore[attr-defined]


def _settle(c: TestClient) -> None:
    async def settle() -> None:
        for task in list(_rt(c).jobs._tasks):
            await task

    c.portal.call(settle)  # type: ignore[union-attr]


@pytest.fixture
def who(client: TestClient) -> Iterator[Who]:
    manager = _rt(client).plugins
    manager.found["who"] = FoundPlugin(Who, "test")

    async def enable() -> None:
        with acting_as("admin"):  # as in the request of who enables it
            await manager.enable("who")

    client.portal.call(enable)  # type: ignore[union-attr]
    plugin = manager.get("who")
    assert isinstance(plugin, Who), manager.errors
    assert plugin.names == [("setup", "system")]
    plugin.names.clear()
    yield plugin


def _press(c: TestClient, path: str, **params: str) -> Any:
    data = {"csrf": csrf_from(c, "/hosts"), "params": json.dumps(params)}
    r = c.post(path, data=data)
    assert r.status_code == 200, r.text
    return r


def _workflow(c: TestClient, **more: Any) -> str:
    step = {"plugin": "who", "action": "go", "hosts": [], "inputs": {}}
    r = c.post("/api/workflows", json={"name": "Flow", "steps": [step], **more})
    assert r.status_code == 201, r.text
    return r.json()["id"]  # type: ignore[no-any-return]


# ------------------------------------------------------------------ who asked for it
def test_a_button_and_the_job_it_starts(client: TestClient, who: Who) -> None:
    _press(client, "/dashboard/panels/who/all/actions/go")
    _settle(client)
    # The end of the job is an event: nobody asked the plugin for what it does then.
    assert who.names == [("button", "admin"), ("action", "admin"), ("event", "system")]


def test_a_drawer(client: TestClient, who: Who) -> None:
    _press(client, "/drawers/who/key/actions/save", private_key=KEY)
    assert who.names == [("drawer", "admin")]


def test_a_workflow_run_by_a_user(client: TestClient, who: Who) -> None:
    assert client.post(f"/api/workflows/{_workflow(client)}/run").status_code == 202
    _settle(client)
    assert who.names == [("action", "admin"), ("event", "system")]


def test_a_scheduled_workflow(client: TestClient, who: Who) -> None:
    _workflow(client, triggers=[{"kind": "schedule", "cron": "0 3 * * *"}])
    three = datetime(2030, 1, 5, 3, tzinfo=UTC)

    async def due() -> None:
        with acting_as("admin"):  # also if this is around it: the job says who it is for
            await _rt(client).workflow_triggers.due(three - timedelta(minutes=1), three)

    client.portal.call(due)  # type: ignore[union-attr]
    _settle(client)
    assert who.names == [("action", "system"), ("event", "system")]


def test_a_workflow_started_by_an_event(client: TestClient, who: Who) -> None:
    _workflow(client, triggers=[{"kind": "event", "event": "host.down"}])

    async def publish() -> None:
        with acting_as("admin"):
            await _rt(client).events.publish(Event(type="host.down", source="core", host_id="t1"))

    client.portal.call(publish)  # type: ignore[union-attr]
    _settle(client)
    assert who.names == [("action", "system"), ("event", "system")]


def test_background_work_is_not_for_who_enabled_the_plugin(client: TestClient, who: Who) -> None:
    async def wake() -> None:
        who.wake.set()
        await who.background

    client.portal.call(wake)  # type: ignore[union-attr]
    assert who.names == [("background", "system")]


async def test_subscriptions_of_a_plugin_end() -> None:
    bus, heard = EventBus(), []

    class Listener:
        async def hear(self, event: Event) -> None:
            heard.append((event.type, current_actor()))

    events, one = PluginEvents(bus, "demo"), Listener()
    events.subscribe("a.", one.hear)
    events.subscribe("b.", one.hear)
    with acting_as("admin"):
        await bus.publish(Event(type="a.x", source="core"))
        assert current_actor() == "admin"  # only the handler is not
    events.unsubscribe("a.", one.hear)
    with pytest.raises(ValueError, match="not subscribed"):
        events.unsubscribe("a.", one.hear)
    await bus.publish(Event(type="a.x", source="core"))
    await bus.publish(Event(type="b.x", source="core"))
    events.close()
    await bus.publish(Event(type="b.x", source="core"))
    assert heard == [("a.x", "system"), ("b.x", "system")]


# ------------------------------------------------------------------ a secret of several lines
def test_a_secret_of_several_lines(
    client: TestClient, who: Who, settings: Settings, capfd: pytest.CaptureFixture[str]
) -> None:
    shown = []
    answer = _press(client, "/drawers/who/key/actions/save", private_key=KEY)
    assert answer.json()["ok"] and who.keys == [KEY]
    shown.append(answer.text)

    drawer = drawer_get(client, "/drawers/who/key")
    assert drawer.headers["cache-control"] == "no-store"
    (field,) = re.findall(
        r"<textarea[^>]*data-field=\"private_key\"[^>]*>(.*?)</textarea>", drawer.text, re.S
    )
    assert field == ""
    # A browser would cut off a longer key without a word.
    assert "maxlength" not in drawer.text and 'autocomplete="off"' in drawer.text
    shown.append(drawer.text)

    (entry,) = client.get("/api/activity", params={"area": "who"}).json()["entries"]
    assert (entry["action"], entry["detail"]["params"]) == ("who.save", ["private_key"])
    shown += [client.get(f"/api/{x}").text for x in ("activity", "audit", "jobs")]
    shown += [client.get("/logs").text, client.get("/toasts").text]
    out = capfd.readouterr()
    shown += [out.out, out.err]
    for part in PARTS:
        assert all(part not in text for text in shown)
        for file in Path(settings.data_dir).rglob("*"):  # the database, with all logs and caches
            assert not file.is_file() or part.encode() not in file.read_bytes(), file


def test_which_secrets_a_drawer_can_ask_for() -> None:
    def content(part: Any) -> DrawerContent:
        return DrawerContent(columns=[[DrawerGroup(title="G", parts=[part])]])

    for kind in (FieldType.SECRET, FieldType.SECRET_TEXT):
        content(Fields(fields=[InputField(name="a", label="A", type=kind)]))
    with pytest.raises(ValidationError, match="SECRET_TEXT"):
        content(Fields(fields=[InputField(name="a", label="A", type=FieldType.SSH_KEY)]))
    with pytest.raises(ValidationError, match="one line"):
        Rows(name="r", columns=[InputField(name="a", label="A", type=FieldType.SECRET_TEXT)])
    # Still not in the inputs of an action, which are in the database and the logs.
    with pytest.raises(ValidationError):
        ActionSpec(
            short_name="x",
            name="X",
            inputs=[InputField(name="a", label="A", type=FieldType.SECRET_TEXT)],
        )
