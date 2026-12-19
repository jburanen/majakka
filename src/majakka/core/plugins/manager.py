"""Discovers, validates, loads and tracks plugins.

Discovery sources, in order:
  1. Python entry points in the ``majakka.plugins`` group (bundled + pip-installed)
  2. Drop-in directory (``settings.plugins.directory``): each subfolder is a
     package whose ``__init__.py`` exposes ``PLUGIN = <Plugin subclass>``.

A plugin failing to load is logged and skipped: one bad plugin must never
take the platform down.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from majakka.core.logbook import CORE_AREAS
from majakka.core.plugins.base import PLUGIN_API_VERSION, Plugin, PluginContext, PluginManifest
from majakka.core.plugins.capabilities import (
    CAPABILITY_PROTOCOLS,
    Capability,
    HealthChecker,
    PatchProvider,
)
from majakka.core.plugins.os_types import CORE_OS_TYPES
from majakka.log import get_logger

ENTRY_POINT_GROUP = "majakka.plugins"
PATCH_ACTIONS = {"check", "apply"}  # what the activity log calls them
log = get_logger(__name__)


@dataclass
class LoadedPlugin:
    instance: Plugin
    source: str  # "entry_point:<dist>" or "directory:<path>"
    capabilities: set[Capability] = field(default_factory=set)

    @property
    def id(self) -> str:
        return self.instance.manifest.id


@dataclass
class PluginLoadError:
    name: str
    source: str
    error: str


class PluginManager:
    def __init__(
        self,
        context_factory: Any,  # Callable[[str, dict], PluginContext]
        plugin_config: dict[str, dict[str, Any]] | None = None,
        enabled: list[str] | None = None,
        disabled: list[str] | None = None,
        directory: Path | None = None,
    ) -> None:
        self._context_factory = context_factory
        self._plugin_config = plugin_config or {}
        self._enabled = set(enabled or [])
        self._disabled = set(disabled or [])
        self._directory = directory
        self.plugins: dict[str, LoadedPlugin] = {}
        self.errors: list[PluginLoadError] = []

    # ------------------------------------------------------------------ discovery
    def discover(self) -> list[tuple[type[Plugin], str]]:
        found: list[tuple[type[Plugin], str]] = []
        for ep in entry_points(group=ENTRY_POINT_GROUP):
            try:
                cls = ep.load()
                found.append((cls, f"entry_point:{ep.value}"))
            except Exception as exc:  # noqa: BLE001
                self.errors.append(PluginLoadError(ep.name, "entry_point", repr(exc)))
        if self._directory and self._directory.is_dir():
            for pkg in sorted(p for p in self._directory.iterdir() if p.is_dir()):
                init = pkg / "__init__.py"
                if not init.is_file():
                    continue
                try:
                    cls = self._load_from_directory(pkg.name, init)
                    found.append((cls, f"directory:{pkg}"))
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(PluginLoadError(pkg.name, "directory", repr(exc)))
        return found

    @staticmethod
    def _load_from_directory(name: str, init: Path) -> type[Plugin]:
        mod_name = f"majakka_dropin_{name}"
        spec = importlib.util.spec_from_file_location(
            mod_name, init, submodule_search_locations=[str(init.parent)]
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot import {init}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        cls = getattr(module, "PLUGIN", None)
        if cls is None:
            raise ImportError(f"{init} does not define PLUGIN")
        return cls  # type: ignore[no-any-return]

    # ------------------------------------------------------------------ loading
    def _is_wanted(self, plugin_id: str) -> bool:
        if plugin_id in self._disabled:
            return False
        return not self._enabled or plugin_id in self._enabled

    @staticmethod
    def _api_compatible(plugin_api: str) -> bool:
        return plugin_api.split(".")[0] == PLUGIN_API_VERSION.split(".")[0]

    async def load_all(self) -> None:
        candidates = self.discover()
        # Simple dependency ordering: plugins with requires go after their deps.
        pending = {cls.manifest.id: (cls, src) for cls, src in candidates}
        ordered: list[tuple[type[Plugin], str]] = []
        visiting: set[str] = set()

        def visit(pid: str) -> None:
            if pid in visiting or any(c.manifest.id == pid for c, _ in ordered):
                return
            visiting.add(pid)
            cls, src = pending[pid]
            for dep in cls.manifest.requires:
                if dep in pending:
                    visit(dep)
            ordered.append((cls, src))

        for pid in pending:
            visit(pid)

        for cls, source in ordered:
            await self._load_one(cls, source)

    async def _load_one(self, cls: type[Plugin], source: str) -> None:
        manifest = getattr(cls, "manifest", None)
        name = getattr(manifest, "id", cls.__name__)
        try:
            if manifest is None or not issubclass(cls, Plugin):
                raise TypeError("not a majakka Plugin subclass with a manifest")
            if not self._is_wanted(manifest.id):
                log.info("plugin.skipped", plugin=manifest.id, reason="not enabled")
                return
            if manifest.id in self.plugins:
                raise ValueError(f"duplicate plugin id {manifest.id!r}")
            if not self._api_compatible(manifest.api_version):
                raise ValueError(
                    f"plugin API {manifest.api_version} incompatible with {PLUGIN_API_VERSION}"
                )
            if issubclass(cls, PatchProvider | HealthChecker) and not manifest.uses_hosts:
                raise TypeError("works with hosts but does not declare uses_hosts")
            names = {p.instance.manifest.short_name.lower() for p in self.plugins.values()}
            if manifest.short_name.lower() in names | CORE_AREAS:
                raise ValueError(f"the short name {manifest.short_name!r} is already in use")
            if issubclass(cls, PatchProvider) and not PATCH_ACTIONS <= {
                a.short_name for a in manifest.actions
            }:
                raise TypeError("a patch provider needs to declare the actions check and apply")
            if any(a.workflow for a in manifest.actions) and cls.run_action is Plugin.run_action:
                raise TypeError("offers actions for workflows but does not implement run_action()")
            if manifest.panels and cls.panel is Plugin.panel:
                raise TypeError("declares dashboard panels but does not implement panel()")
            if any(p.actions for p in manifest.panels) and cls.panel_action is Plugin.panel_action:
                raise TypeError("declares panel actions but does not implement panel_action()")
            taken = {k.id for p in self.plugins.values() for k in p.instance.manifest.os_types}
            twice = (taken | CORE_OS_TYPES.keys()) & {k.id for k in manifest.os_types}
            if twice:
                raise ValueError(f"OS types already exist: {sorted(twice)}")
            missing = [d for d in manifest.requires if d not in self.plugins]
            if missing:
                raise ValueError(f"missing required plugins: {missing}")

            ctx: PluginContext = self._context_factory(
                manifest.id, self._plugin_config.get(manifest.id, {})
            )
            instance = cls(ctx)
            await instance.setup()
            caps = {
                cap for cap, proto in CAPABILITY_PROTOCOLS.items() if isinstance(instance, proto)
            }
            self.plugins[manifest.id] = LoadedPlugin(instance, source, caps)
            log.info(
                "plugin.loaded",
                plugin=manifest.id,
                version=manifest.version,
                tier=manifest.tier,
                capabilities=sorted(caps),
            )
        except Exception as exc:  # noqa: BLE001
            self.errors.append(PluginLoadError(name, source, repr(exc)))
            log.error("plugin.failed", plugin=name, source=source, error=repr(exc))

    async def unload_all(self) -> None:
        for loaded in reversed(list(self.plugins.values())):
            try:
                await loaded.instance.teardown()
            except Exception as exc:  # noqa: BLE001
                log.error("plugin.teardown_failed", plugin=loaded.id, error=repr(exc))
        self.plugins.clear()

    # ------------------------------------------------------------------ queries
    def with_capability(self, cap: Capability) -> list[Plugin]:
        return [p.instance for p in self.plugins.values() if cap in p.capabilities]

    def host_users(self) -> dict[str, PluginManifest]:
        """The loaded plugins that work with hosts."""
        found = {i: p.instance.manifest for i, p in self.plugins.items()}
        return {i: m for i, m in found.items() if m.uses_hosts}

    def get(self, plugin_id: str) -> Plugin | None:
        loaded = self.plugins.get(plugin_id)
        return loaded.instance if loaded else None
