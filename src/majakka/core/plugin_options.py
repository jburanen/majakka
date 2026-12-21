"""The settings that plugins declare in ``PluginManifest.settings``, for all users. They are edited
on the settings page of the plugin, and plugins read them with ``ctx.settings()``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from majakka.core.db import Database
from majakka.core.logbook import AuditLog
from majakka.core.os_types import check
from majakka.core.plugins.base import PluginManifest
from majakka.core.plugins.manager import PluginManager

SETTING = "plugin_settings"  # plugin id -> name -> value


class PluginOptions:
    def __init__(self, db: Database, audit: AuditLog, plugins: PluginManager) -> None:
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._saved: dict[str, dict[str, Any]] = {}

    async def load(self) -> None:
        self._saved = dict(await self._db.get_setting(SETTING, {}))

    def _manifest(self, plugin_id: str) -> PluginManifest | None:
        found = self._plugins.found.get(plugin_id)
        return found.manifest if found else None

    def values(self, plugin_id: str) -> dict[str, Any]:
        """What was saved, or else the defaults. One without either is left out."""
        manifest, found = self._manifest(plugin_id), {}
        saved = self._saved.get(plugin_id, {})
        for f in manifest.settings if manifest else []:
            # A new version of the plugin may no longer allow what was saved.
            one = check([f], f.label, {f.name: saved[f.name]} if f.name in saved else {}, [])
            if f.name in one.settings:
                found[f.name] = one.settings[f.name]
            elif f.default is not None:
                found[f.name] = f.default
        return found

    def check(self, plugin_id: str, given: Mapping[str, Any]) -> dict[str, Any]:
        """Raises ValueError with a message for the user."""
        manifest = self._manifest(plugin_id)
        if manifest is None:
            raise ValueError("There is no such plugin.")
        checked = check(manifest.settings, manifest.long_name, given, [])
        if checked.errors:
            raise ValueError(" ".join(checked.errors))
        return checked.settings

    async def save(self, plugin_id: str, given: Mapping[str, Any]) -> None:
        """All of them: those that are left out get their default. Raises ValueError."""
        new, old = self.check(plugin_id, given), self.values(plugin_id)
        self._saved = {**self._saved, plugin_id: new}
        await self._db.set_setting(SETTING, self._saved)
        changed = sorted(k for k in new.keys() | old.keys() if new.get(k) != old.get(k))
        manifest = self._manifest(plugin_id)
        if changed and manifest:
            await self._audit.record(
                "settings.edit",
                f"Settings of plugin {manifest.short_name}",
                old={k: old.get(k) for k in changed},
                new={k: new.get(k) for k in changed},
            )
