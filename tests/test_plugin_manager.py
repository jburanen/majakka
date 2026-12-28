from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from majakka.core.events import EventBus, PluginEvents
from majakka.core.models import Event
from majakka.core.plugins import CAPABILITIES, Capability, PluginContext, PluginManifest
from majakka.core.plugins.manager import PluginManager
from majakka.core.secrets import SecretStore
from majakka.core.transport import TransportFactory
from majakka.log import get_logger
from majakka.plugins.static_inventory import StaticInventoryPlugin

REPO = Path(__file__).parents[1]
ICON = "<path d='M4 4h16'/>"

DROPIN = """
from majakka.core.plugins import NotifierSpec, Plugin, PluginManifest
from majakka.core.models import Notification

class P(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["majakka.notifier"],
        id="dropin_test", short_name="dropin", long_name="Drop-in", version="0.0.1",
        notifier=NotifierSpec(label="Drop-in"),
    )
    async def deliver(self, notification: Notification, to: list[str]) -> None:
        pass

PLUGIN = P
"""

BAD_API = """
from majakka.core.plugins import Plugin, PluginManifest

class P(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["networking"],
        id="future", short_name="future", long_name="Future", version="1", api_version="99.0"
    )

PLUGIN = P
"""


def _factory(tmp: Path) -> Any:
    secrets = SecretStore(tmp)

    def make(pid: str, cfg: dict[str, Any]) -> PluginContext:
        return PluginContext(
            pid, cfg, secrets, EventBus(), TransportFactory(secrets), get_logger(pid)
        )

    return make


async def test_dropin_directory_and_api_check(tmp_path: Path) -> None:
    (tmp_path / "dropin_test").mkdir()
    (tmp_path / "dropin_test" / "__init__.py").write_text(DROPIN)
    (tmp_path / "future").mkdir()
    (tmp_path / "future" / "__init__.py").write_text(BAD_API)

    pm = PluginManager(_factory(tmp_path), directory=tmp_path, enabled=["dropin_test", "future"])
    await pm.load_all()

    assert "dropin_test" in pm.plugins
    assert Capability.MAJAKKA_NOTIFIER in pm.plugins["dropin_test"].capabilities
    assert "future" not in pm.plugins
    assert any(e.name == "future" for e in pm.errors)


async def test_disabled_plugin_skipped(tmp_path: Path) -> None:
    pm = PluginManager(_factory(tmp_path), directory=None, disabled=["apt"])
    await pm.load_all()
    assert "apt" not in pm.plugins
    assert "static_inventory" in pm.plugins


TAKEN_KIND = """
from majakka.core.plugins import Plugin, PluginManifest, OSTypeSpec

class P(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["networking"],
        id="clash", short_name="clash", long_name="Clash", version="1",
        os_types=[OSTypeSpec(id="linux", label="Other Linux")],
    )

PLUGIN = P
"""


async def test_a_plugin_cannot_replace_a_host_kind(tmp_path: Path) -> None:
    (tmp_path / "clash").mkdir()
    (tmp_path / "clash" / "__init__.py").write_text(TAKEN_KIND)
    pm = PluginManager(_factory(tmp_path), directory=tmp_path, enabled=["clash"])
    await pm.load_all()
    assert "clash" not in pm.plugins
    assert "OS types already exist" in pm.errors[0].error


@pytest.mark.parametrize("name", ["APT", "a1", "a_b", "-a", "a-", "a--b", "a b", "", "a" * 25])
def test_short_names_are_letters_and_hyphens(name: str) -> None:
    given: dict[str, Any] = {
        "id": "other",
        "icon": ICON,
        "long_name": "x",
        "version": "1",
        "author": "Someone",
        "homepage": "https://example.com",
        "capabilities": ["dns"],
    }
    assert PluginManifest(**given, short_name="my-plugin").log_name("go") == ("my-plugin.go")
    with pytest.raises(ValidationError, match="short_name"):
        PluginManifest(**given, short_name=name)


MISTAKES = {
    "already in use": 'id="other", short_name="auth", long_name="x", version="1"',
    "run_action()": (
        'id="other", short_name="other", long_name="x", version="1", '
        'actions=[ActionSpec(short_name="go", name="Go", workflow=True)]'
    ),
    "need uses_hosts on the plugin": (
        'id="other", short_name="other", long_name="x", version="1", '
        'actions=[ActionSpec(short_name="go", name="Go", uses_hosts=True)]'
    ),
    "cannot be secrets": (
        'id="other", short_name="other", long_name="x", version="1", '
        'actions=[ActionSpec(short_name="go", name="Go", '
        'inputs=[InputField(name="p", label="P", type="secret")])]'
    ),
}


@pytest.mark.parametrize("problem", MISTAKES)
async def test_mistakes_in_names_and_actions(tmp_path: Path, problem: str) -> None:
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "__init__.py").write_text(
        "from majakka.core.plugins import ActionSpec, InputField, Plugin, PluginManifest\n"
        "class P(Plugin):\n    manifest = PluginManifest(author='Someone', "
        "homepage='https://example.com', "
        f"icon={ICON!r}, capabilities=['dns'], {MISTAKES[problem]})\n"
        "PLUGIN = P\n"
    )
    pm = PluginManager(_factory(tmp_path), directory=tmp_path, enabled=["other"])
    await pm.load_all()
    assert "other" not in pm.plugins and problem in pm.errors[0].error


UNDECLARED = """
from majakka.core.plugins import Plugin, PluginManifest

class P(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["networking"],
        id="checker", short_name="checker", long_name="Checker", version="1",
    )
    async def run_checks(self, host):
        return []

PLUGIN = P
"""


async def test_using_hosts_must_be_declared(tmp_path: Path) -> None:
    (tmp_path / "checker").mkdir()
    (tmp_path / "checker" / "__init__.py").write_text(UNDECLARED)
    pm = PluginManager(_factory(tmp_path), directory=tmp_path, enabled=["checker"])
    await pm.load_all()
    assert "uses_hosts" in pm.errors[0].error


@pytest.mark.parametrize(
    ("given", "body", "problem"),
    [
        ("", "", "capabilities"),
        ("capabilities=[], ", "", "at least 1"),
        ("capabilities=['nope'], ", "", "capabilities"),
        ("capabilities=['dns', 'dns'], ", "", "name each one once"),
        ("capabilities=['patching'], ", "", "does not implement PatchProvider"),
        ("capabilities=['majakka.hosts'], ", "", "does not implement InventorySource"),
        (
            "capabilities=['dns'], ",
            "    async def discover(self):\n        return []\n",
            "does not declare majakka.hosts",
        ),
    ],
)
async def test_capabilities_are_required(
    tmp_path: Path, given: str, body: str, problem: str
) -> None:
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "__init__.py").write_text(
        "from majakka.core.plugins import Plugin, PluginManifest\n"
        "class P(Plugin):\n    manifest = PluginManifest(author='Someone', "
        "homepage='https://example.com', "
        f"icon={ICON!r}, {given}id='other', short_name='other', long_name='x', version='1')\n"
        f"{body}PLUGIN = P\n"
    )
    pm = PluginManager(_factory(tmp_path), directory=tmp_path, enabled=["other"])
    await pm.load_all()
    assert pm.plugins == {} and problem in pm.errors[0].error


PUBLISHER = DROPIN.replace(
    "from majakka.core.plugins import", "from majakka.core.plugins import EventSpec,"
).replace(
    "notifier=NotifierSpec",
    'events=[EventSpec(type="dropin.done", label="Done")],\n        notifier=NotifierSpec',
)


async def test_plugins_publish_only_their_own_events(tmp_path: Path) -> None:
    (tmp_path / "dropin_test").mkdir()
    (tmp_path / "dropin_test" / "__init__.py").write_text(PUBLISHER)
    bus, seen = EventBus(), []

    async def note(event: Event) -> None:
        seen.append(event)

    bus.subscribe("", note)
    secrets = SecretStore(tmp_path)

    def factory(pid: str, cfg: dict[str, Any]) -> PluginContext:
        events = PluginEvents(bus, pid)
        return PluginContext(pid, cfg, secrets, events, TransportFactory(secrets), get_logger(pid))

    pm = PluginManager(factory, directory=tmp_path, enabled=["dropin_test"])
    await pm.load_all()
    assert not pm.errors
    publish = pm.plugins["dropin_test"].instance.ctx.events.publish
    for other in ("auth.failed", "apt.done", "dropin.other"):
        with pytest.raises(ValueError, match="is not in PluginManifest"):
            await publish(Event(type=other, source="core"))
    assert seen == []
    faked = {"title": "x", "plugins": ["core"]}
    await publish(Event(type="dropin.done", source="core", data=faked))
    assert [(e.source, e.data) for e in seen] == [("dropin_test", {"title": "x"})]


def test_every_capability_is_documented() -> None:
    docs = (REPO / "docs" / "plugins.md").read_text(encoding="utf-8")
    table = docs.partition("## Capabilities\n")[2].partition("\n## ")[0]
    assert re.findall(r"^\| `([^`]+)` \|", table, re.MULTILINE) == [c.value for c in Capability]
    assert CAPABILITIES.keys() == set(Capability)


async def test_example_plugin(tmp_path: Path) -> None:
    folder = REPO / "examples" / "plugin-template"
    pm = PluginManager(_factory(tmp_path), directory=folder, enabled=["example"])
    await pm.load_all()
    assert not pm.errors
    plugin = pm.get("example")
    result = await plugin.run_action("greet", None, {"who": "you"})
    assert result.ok and (await plugin.panel("events")).blocks


async def test_inventory_files_with_old_and_new_names(tmp_path: Path) -> None:
    old = tmp_path / "old.yaml"
    old.write_text(
        "targets:\n"
        "  - {id: a, name: a, kind: windows, connection: {address: 192.0.2.1}}\n"
        "  - {id: b, name: b, kind: host, connection: {address: 192.0.2.2}}\n"
    )
    found = {}
    for path in (old, REPO / "config" / "inventory.example.yaml"):
        ctx = _factory(tmp_path)("static_inventory", {"path": str(path)})
        hosts = await StaticInventoryPlugin(ctx).discover()
        found[path.name] = {h.id: h.os_type for h in hosts}
    assert found == {
        "old.yaml": {"a": "windows", "b": "linux"},
        "inventory.example.yaml": {"web01": "linux", "pve01": "linux"},
    }


@pytest.mark.parametrize(
    ("icon", "problem"),
    [
        (None, "icon"),
        ("", "empty"),
        ("plugin.svg", "empty"),
        ("<path d='M4 4h16'>", "not valid SVG"),
        ("</svg><script>alert(1)</script><svg>", "not valid SVG"),
        ("<script>alert(1)</script>", "cannot have"),
        ("<path d='M4 4h16' onclick='alert(1)'/>", "attribute onclick"),
        ("<path d='M4 4h16' fill='#f00'/>", "currentColor"),
        ("<!DOCTYPE x [<!ENTITY a 'b'>]><path d='M4 4h16'/>", "only have SVG shapes"),
    ],
)
async def test_an_icon_is_required(tmp_path: Path, icon: str | None, problem: str) -> None:
    given = "" if icon is None else f"icon={icon!r}, "
    names = "capabilities=['dns'], id='o1', short_name='o1', long_name='x', version='1'"
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "__init__.py").write_text(
        "from majakka.core.plugins import Plugin, PluginManifest\n"
        "class P(Plugin):\n    manifest = PluginManifest(author='Someone', "
        "homepage='https://example.com', "
        f"{given}{names})\nPLUGIN = P\n"
    )
    pm = PluginManager(_factory(tmp_path), directory=tmp_path, enabled=["o1"])
    await pm.load_all()
    assert pm.plugins == {} and problem in pm.errors[0].error
