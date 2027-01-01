"""Discovers, validates, loads and tracks plugins.

Discovery sources, in order:
  1. Python entry points in the ``majakka.plugins`` group (bundled + pip-installed)
  2. Drop-in directory (``settings.plugins.directory``): each subfolder is a
     package whose ``__init__.py`` exposes ``PLUGIN = <Plugin subclass>``.
  3. The plugins that an administrator imported in the web UI, see ``core/plugin_import.py``.
     The same, in a directory that Majakka writes itself.

Core plugins are the ones that ship with Majakka and say so. They use the same API
as any other plugin. No other plugin can take the id of one, but any can do the same
work under its own id, next to a core plugin or with that one disabled.

A plugin failing to load is logged and skipped: one bad plugin must never
take the platform down.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from majakka.core.events import PluginEvents
from majakka.core.logbook import CORE_AREAS, SYSTEM, acting_as
from majakka.core.plugins.base import (
    PLUGIN_API_VERSION,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
)
from majakka.core.plugins.capabilities import (
    CAPABILITY_PROTOCOLS,
    Capability,
    HealthChecker,
    Notifier,
)
from majakka.core.plugins.os_types import CORE_OS_TYPES
from majakka.log import get_logger

ENTRY_POINT_GROUP = "majakka.plugins"
PATCH_ACTIONS = {"check", "apply"}  # what the activity log calls them
IMPORTED = "imported:"  # how the source of an imported plugin starts
RESERVED_IDS = frozenset({"import"})  # /plugins/import is a page of Majakka
log = get_logger(__name__)


def ships_with_majakka(cls: type) -> bool:
    return getattr(cls, "__module__", "").startswith("majakka.plugins.")


def members(protocol: type) -> set[str]:
    """The methods that a plugin needs for it."""
    return {name for name in vars(protocol) if not name.startswith("_")}


def api_problem(plugin_api: str) -> str:
    """Why this version of Majakka cannot use a plugin that was written for ``plugin_api``."""
    if plugin_api.split(".")[0] == PLUGIN_API_VERSION.split(".")[0]:
        return ""
    return f"plugin API {plugin_api} incompatible with {PLUGIN_API_VERSION}"


def contract_problems(manifest: PluginManifest, methods: Set[str]) -> list[str]:
    """What a plugin says in its manifest but does not do, or the other way around. ``methods``:
    those that its class has itself. The import checks the same before any code of it runs."""
    problems = []
    if manifest.id in RESERVED_IDS:
        problems.append(f"the id {manifest.id!r} is reserved")
    offered = {p for p in (*CAPABILITY_PROTOCOLS.values(), HealthChecker) if members(p) <= methods}
    patches = CAPABILITY_PROTOCOLS[Capability.PATCHING] in offered
    if (patches or HealthChecker in offered) and not manifest.uses_hosts:
        problems.append("works with hosts but does not declare uses_hosts")
    if manifest.short_name.lower() in CORE_AREAS:
        problems.append(f"the short name {manifest.short_name!r} is already in use")
    for cap, protocol in CAPABILITY_PROTOCOLS.items():
        if protocol in offered and cap not in manifest.capabilities:
            problems.append(f"implements {protocol.__name__} but does not declare {cap}")
        if cap in manifest.capabilities and protocol not in offered:
            missing = ", ".join(f"{m}()" for m in sorted(members(protocol) - methods))
            problems.append(
                f"declares {cap} but does not implement {protocol.__name__}: it needs {missing}"
            )
    if (Notifier in offered) != (manifest.notifier is not None):
        problems.append("a notifier implements deliver() and declares manifest.notifier")
    if patches and not PATCH_ACTIONS <= {a.short_name for a in manifest.actions}:
        problems.append("a patch provider needs to declare the actions check and apply")
    runs = manifest.refresh or any(a.workflow for a in manifest.actions)
    if runs and "run_action" not in methods:
        problems.append("offers actions for workflows but does not implement run_action()")
    if manifest.panels and not {"panel", "panel_view"} & methods:
        problems.append("declares dashboard panels but does not implement panel()")
    if any(p.actions for p in manifest.panels) and "panel_action" not in methods:
        problems.append("declares panel actions but does not implement panel_action()")
    return problems


def clash_problems(manifest: PluginManifest, others: Iterable[PluginManifest]) -> list[str]:
    """Why it cannot be in use together with ``others``, those that are."""
    others = list(others)
    problems = [
        f"{other.long_name} has the same short name, {other.short_name!r}: "
        "only one of them can be enabled"
        for other in others
        if manifest.short_name.lower() == other.short_name.lower()
    ]
    taken = {k.id for other in others for k in other.os_types} | CORE_OS_TYPES.keys()
    if twice := taken & {k.id for k in manifest.os_types}:
        problems.append(f"OS types already exist: {sorted(twice)}")
    if missing := [d for d in manifest.requires if d not in {other.id for other in others}]:
        problems.append(f"missing required plugins: {missing}")
    return problems


def _methods(cls: type[Plugin]) -> set[str]:
    return {
        name
        for name in dir(cls)
        if not name.startswith("_")
        and (found := getattr(cls, name, None)) is not None
        and found is not getattr(Plugin, name, None)
    }


def tier_of(cls: type[Plugin]) -> PluginTier:
    """What the manifest says, but a plugin from elsewhere is never core."""
    return cls.manifest.tier if ships_with_majakka(cls) else PluginTier.MODULAR


@dataclass(frozen=True)
class FoundPlugin:
    """A plugin that is installed, whether it is enabled or not."""

    cls: type[Plugin]
    source: str

    @property
    def manifest(self) -> PluginManifest:
        return self.cls.manifest

    @property
    def tier(self) -> PluginTier:
        return tier_of(self.cls)


@dataclass
class LoadedPlugin:
    instance: Plugin
    source: str  # "entry_point:<dist>", "directory:<path>" or "imported:<path>"

    @property
    def id(self) -> str:
        return self.instance.manifest.id

    @property
    def capabilities(self) -> set[Capability]:
        return set(self.instance.manifest.capabilities)

    @property
    def tier(self) -> PluginTier:
        return tier_of(type(self.instance))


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
        imported: Path | None = None,
    ) -> None:
        self._context_factory = context_factory
        self._plugin_config = plugin_config or {}
        self._enabled = set(enabled or [])
        self._disabled = set(disabled or [])
        self._directory = directory
        self._imported = imported
        self._discovered = False
        self.found: dict[str, FoundPlugin] = {}
        # Called with each plugin before it is in use, and after it no longer is.
        self.on_load: Callable[[LoadedPlugin], None] = lambda _: None
        self.on_unload: Callable[[LoadedPlugin], None] = lambda _: None
        self.plugins: dict[str, LoadedPlugin] = {}
        self.errors: list[PluginLoadError] = []

    # ------------------------------------------------------------------ discovery
    def discover(self) -> None:
        """Fill ``found``. Looks once: new plugins need a restart, except for imported ones."""
        if self._discovered:
            return
        self._discovered = True
        candidates: list[tuple[Any, str]] = []
        for ep in entry_points(group=ENTRY_POINT_GROUP):
            try:
                candidates.append((ep.load(), f"entry_point:{ep.value}"))
            except Exception as exc:  # noqa: BLE001
                self.errors.append(PluginLoadError(ep.name, "entry_point", repr(exc)))
        for directory, kind in ((self._directory, "directory"), (self._imported, "imported")):
            if directory is None or not directory.is_dir():
                continue
            for pkg in sorted(p for p in directory.iterdir() if p.is_dir()):
                init = pkg / "__init__.py"
                if not init.is_file() or pkg.name.startswith("."):
                    continue
                try:
                    cls = self.load_class(_module(kind, pkg.name), init)
                    candidates.append((cls, f"{kind}:{pkg}"))
                except Exception as exc:  # noqa: BLE001
                    self.errors.append(PluginLoadError(pkg.name, kind, repr(exc)))
        # Majakka's own first, so that no other plugin can take the id of one.
        for cls, source in sorted(candidates, key=lambda c: not ships_with_majakka(c[0])):
            manifest = getattr(cls, "manifest", None)
            if not isinstance(manifest, PluginManifest):
                name = getattr(cls, "__name__", repr(cls))
                error = "not a majakka Plugin subclass with a manifest"
            elif manifest.id in self.found:
                name, error = manifest.id, f"duplicate plugin id {manifest.id!r}"
            else:
                self.found[manifest.id] = FoundPlugin(cls, source)
                continue
            self.errors.append(PluginLoadError(name, source, error))
            log.error("plugin.failed", plugin=name, source=source, error=error)

    @staticmethod
    def load_class(mod_name: str, init: Path) -> type[Plugin]:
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

    # ------------------------------------------------------------------ imported plugins
    def is_imported(self, plugin_id: str) -> bool:
        found = self.found.get(plugin_id)
        return found is not None and found.source.startswith(IMPORTED)

    def add_imported(self, plugin_id: str, folder: Path) -> FoundPlugin:
        """Run its code and put it in ``found``, without loading it. Raises what its code does."""
        cls = self.load_class(_module("imported", plugin_id), folder / "__init__.py")
        manifest = getattr(cls, "manifest", None)
        if not (isinstance(cls, type) and issubclass(cls, Plugin)) or not isinstance(
            manifest, PluginManifest
        ):
            raise TypeError("PLUGIN is not a majakka Plugin subclass with a manifest")
        if manifest.id != plugin_id:
            raise ValueError(f"the plugin says that its id is {manifest.id!r}")
        found = self.found[plugin_id] = FoundPlugin(cls, f"{IMPORTED}{folder}")
        return found

    async def drop_imported(self, plugin_id: str) -> None:
        """Unload it and forget its code, so that another version can take its place. Raises
        ValueError if a loaded plugin requires it."""
        self._check_unneeded(plugin_id)
        if loaded := self.plugins.pop(plugin_id, None):
            await self._unload(loaded)
        self.found.pop(plugin_id, None)
        self.errors = [e for e in self.errors if e.name != plugin_id]
        module = _module("imported", plugin_id)
        for name in [n for n in sys.modules if n == module or n.startswith(f"{module}.")]:
            del sys.modules[name]

    # ------------------------------------------------------------------ loading
    def _is_wanted(self, plugin_id: str) -> bool:
        if plugin_id in self._disabled:
            return False
        return not self._enabled or plugin_id in self._enabled

    def disable_only(self, plugin_ids: Iterable[str]) -> None:
        """What was set in the web UI, in place of the configuration file."""
        self._enabled = set()
        self._disabled = set(plugin_ids)

    def want(self, plugin_id: str) -> None:
        """No longer disabled, without loading it now."""
        self._disabled.discard(plugin_id)

    def unwanted(self) -> set[str]:
        """The plugins found that are not to load."""
        return {i for i in self.found if not self._is_wanted(i)}

    async def load_all(self) -> None:
        self.discover()
        # Simple dependency ordering: plugins with requires go after their deps.
        ordered: list[str] = []
        visiting: set[str] = set()

        def visit(pid: str) -> None:
            if pid in visiting:
                return
            visiting.add(pid)
            for dep in self.found[pid].manifest.requires:
                if dep in self.found:
                    visit(dep)
            ordered.append(pid)

        for pid in self.found:
            visit(pid)
        for pid in ordered:
            await self._load_one(self.found[pid].cls, self.found[pid].source)

    async def enable(self, plugin_id: str) -> None:
        """Load it now, and the plugins that were waiting for it. If that fails, the
        reason is in ``errors``."""
        self._disabled.discard(plugin_id)
        if self._enabled:
            self._enabled.add(plugin_id)
        waiting = [i for i, f in self.found.items() if plugin_id in f.manifest.requires]
        for i in (plugin_id, *waiting):
            if i not in self.plugins and self._is_wanted(i):
                found = self.found[i]
                self.errors = [e for e in self.errors if (e.name, e.source) != (i, found.source)]
                await self._load_one(found.cls, found.source)

    async def disable(self, plugin_id: str) -> None:
        """Unload it now, and load the plugins that could not while it was in use: those
        with the same short name or OS types. Raises ValueError if a loaded plugin
        requires it."""
        self._check_unneeded(plugin_id)
        self._disabled.add(plugin_id)
        found = self.found[plugin_id]
        self.errors = [e for e in self.errors if (e.name, e.source) != (plugin_id, found.source)]
        if loaded := self.plugins.pop(plugin_id, None):
            await self._unload(loaded)
            log.info("plugin.unloaded", plugin=plugin_id)
            await self.enable_waiting(found.manifest)

    async def enable_waiting(self, gone: PluginManifest) -> None:
        """Load the plugins that could not while ``gone`` was in use."""
        for i, other in list(self.found.items()):
            clash = _clash(other.manifest, gone)
            if clash and i not in self.plugins and self._is_wanted(i):
                await self.enable(i)

    def needed_by(self, plugin_id: str) -> list[str]:
        """The names of the loaded plugins that require it."""
        manifests = (p.instance.manifest for p in self.plugins.values())
        return [m.long_name for m in manifests if plugin_id in m.requires]

    def _check_unneeded(self, plugin_id: str) -> None:
        if needed_by := self.needed_by(plugin_id):
            raise ValueError(f"Disable these first, they need it: {', '.join(needed_by)}.")

    async def _load_one(self, cls: type[Plugin], source: str) -> None:
        manifest = getattr(cls, "manifest", None)
        name = getattr(manifest, "id", cls.__name__)
        ctx: PluginContext | None = None
        try:
            if manifest is None or not issubclass(cls, Plugin):
                raise TypeError("not a majakka Plugin subclass with a manifest")
            if not self._is_wanted(manifest.id):
                log.info("plugin.skipped", plugin=manifest.id, reason="not enabled")
                return
            if manifest.id in self.plugins:
                raise ValueError(f"duplicate plugin id {manifest.id!r}")
            others = [p.instance.manifest for p in self.plugins.values()]
            if problem := api_problem(manifest.api_version):
                raise ValueError(problem)
            if problems := contract_problems(manifest, _methods(cls)):
                raise TypeError("; ".join(problems))
            if problems := clash_problems(manifest, others):
                raise ValueError("; ".join(problems))

            if manifest.tier is PluginTier.CORE and not ships_with_majakka(cls):
                log.warning("plugin.not_core", plugin=manifest.id, using=PluginTier.MODULAR)
            ctx = self._context_factory(manifest.id, self._plugin_config.get(manifest.id, {}))
            if isinstance(ctx.events, PluginEvents):
                ctx.events.declare(e.type for e in manifest.events)
            # Not the administrator who enables it: what it starts here goes on by itself.
            with acting_as(SYSTEM):
                instance = cls(ctx)
                await instance.setup()
            loaded = LoadedPlugin(instance, source)
            self.on_load(loaded)
            self.plugins[manifest.id] = loaded
            log.info(
                "plugin.loaded",
                plugin=manifest.id,
                version=manifest.version,
                tier=loaded.tier,
                capabilities=sorted(manifest.capabilities),
            )
        except Exception as exc:  # noqa: BLE001
            _end_subscriptions(ctx)
            self.errors.append(PluginLoadError(name, source, repr(exc)))
            log.error("plugin.failed", plugin=name, source=source, error=repr(exc))

    async def unload_all(self) -> None:
        for loaded in reversed(list(self.plugins.values())):
            await self._unload(loaded)
        self.plugins.clear()

    async def _unload(self, loaded: LoadedPlugin) -> None:
        self.on_unload(loaded)
        _end_subscriptions(getattr(loaded.instance, "ctx", None))
        try:
            await loaded.instance.teardown()
        except Exception as exc:  # noqa: BLE001
            log.error("plugin.teardown_failed", plugin=loaded.id, error=repr(exc))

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


def _module(kind: str, name: str) -> str:
    return f"majakka_{'imported' if kind == 'imported' else 'dropin'}_{name}"


def _clash(a: PluginManifest, b: PluginManifest) -> bool:
    """Whether only one of the two can be loaded."""
    same_name = a.short_name.lower() == b.short_name.lower()
    return same_name or bool({k.id for k in a.os_types} & {k.id for k in b.os_types})


def _end_subscriptions(ctx: PluginContext | None) -> None:
    if ctx is not None and isinstance(ctx.events, PluginEvents):
        ctx.events.close()
