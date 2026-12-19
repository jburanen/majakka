"""Which plugins use which targets.

A plugin declares ``uses_targets`` in its manifest. It then gets the targets on
which it is ticked, and those with one of its tags. The tags are a setting of the
plugin; until they are changed, the tag the plugin suggests applies.
"""

from __future__ import annotations

from typing import Any

from pydantic import TypeAdapter, ValidationError

from majakka.core.audit import AuditLog
from majakka.core.db import Database
from majakka.core.inventory import InventoryService, Label
from majakka.core.models import Target
from majakka.core.plugins.manager import PluginManager

SETTING = "plugin_tags"  # plugin id -> tags
MAX_TAGS = 50
_TAGS = TypeAdapter(list[Label])


class TargetUse:
    def __init__(
        self, db: Database, audit: AuditLog, plugins: PluginManager, inventory: InventoryService
    ) -> None:
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._inventory = inventory
        self._saved: dict[str, list[str]] = {}

    async def load(self) -> None:
        saved: Any = await self._db.get_setting(SETTING, {})
        self._saved = dict(saved)

    def tags(self, plugin_id: str) -> list[str]:
        if plugin_id in self._saved:
            return self._saved[plugin_id]
        manifest = self._plugins.target_users().get(plugin_id)
        return [manifest.suggested_tag] if manifest and manifest.suggested_tag else []

    async def save_tags(self, plugin_id: str, tags: list[str]) -> None:
        manifest = self._plugins.target_users()[plugin_id]
        try:
            new = sorted(set(_TAGS.validate_python(tags)))
        except ValidationError as exc:
            raise ValueError("A tag has 1 to 64 characters, without commas.") from exc
        if len(new) > MAX_TAGS:
            raise ValueError(f"Enter at most {MAX_TAGS} tags.")
        old = self.tags(plugin_id)
        self._saved = {**self._saved, plugin_id: new}
        await self._db.set_setting(SETTING, self._saved)
        if new != old:
            await self._audit.record(
                "settings.changed",
                f"Tags of plugin {manifest.name}",
                old=", ".join(old) or "none",
                new=", ".join(new) or "none",
            )

    def plugins_for(self, target: Target) -> list[str]:
        """Ids of the loaded plugins that use the target."""
        has = {t.casefold() for t in target.tags}
        return [
            plugin_id
            for plugin_id in self._plugins.target_users()
            if plugin_id in target.plugins or has & {t.casefold() for t in self.tags(plugin_id)}
        ]

    def targets_for(self, plugin_id: str) -> list[Target]:
        return [t for t in self._inventory.all() if plugin_id in self.plugins_for(t)]
