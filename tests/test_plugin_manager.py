from __future__ import annotations

from pathlib import Path
from typing import Any

from majakka.core.events import EventBus
from majakka.core.plugins import Capability, PluginContext
from majakka.core.plugins.manager import PluginManager
from majakka.core.secrets import SecretStore
from majakka.core.transport import TransportFactory
from majakka.log import get_logger

DROPIN = """
from majakka.core.plugins import Plugin, PluginManifest
from majakka.core.models import Event

class P(Plugin):
    manifest = PluginManifest(id="dropin_test", name="Drop-in", version="0.0.1")
    async def notify(self, event: Event) -> None:
        pass

PLUGIN = P
"""

BAD_API = """
from majakka.core.plugins import Plugin, PluginManifest

class P(Plugin):
    manifest = PluginManifest(id="future", name="Future", version="1", api_version="99.0")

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
    assert Capability.NOTIFIER in pm.plugins["dropin_test"].capabilities
    assert "future" not in pm.plugins
    assert any(e.name == "future" for e in pm.errors)


async def test_disabled_plugin_skipped(tmp_path: Path) -> None:
    pm = PluginManager(_factory(tmp_path), directory=None, disabled=["apt"])
    await pm.load_all()
    assert "apt" not in pm.plugins
    assert "static_inventory" in pm.plugins


TAKEN_KIND = """
from majakka.core.plugins import Plugin, PluginManifest, TargetKindSpec

class P(Plugin):
    manifest = PluginManifest(
        id="clash", name="Clash", version="1",
        target_kinds=[TargetKindSpec(id="linux", label="Other Linux")],
    )

PLUGIN = P
"""


async def test_a_plugin_cannot_replace_a_target_kind(tmp_path: Path) -> None:
    (tmp_path / "clash").mkdir()
    (tmp_path / "clash" / "__init__.py").write_text(TAKEN_KIND)
    pm = PluginManager(_factory(tmp_path), directory=tmp_path, enabled=["clash"])
    await pm.load_all()
    assert "clash" not in pm.plugins
    assert "target kinds already exist" in pm.errors[0].error


UNDECLARED = """
from majakka.core.plugins import Plugin, PluginManifest

class P(Plugin):
    manifest = PluginManifest(id="checker", name="Checker", version="1")
    async def run_checks(self, target):
        return []

PLUGIN = P
"""


async def test_using_targets_must_be_declared(tmp_path: Path) -> None:
    (tmp_path / "checker").mkdir()
    (tmp_path / "checker" / "__init__.py").write_text(UNDECLARED)
    pm = PluginManager(_factory(tmp_path), directory=tmp_path, enabled=["checker"])
    await pm.load_all()
    assert "uses_targets" in pm.errors[0].error
