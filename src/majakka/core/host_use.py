"""Which plugins use which hosts.

A plugin declares ``uses_hosts`` in its manifest. It then gets the hosts on which
it is ticked, and those it claims: the ones with its tag, and those with an OS type that
the plugin adds. The tag is a setting of the plugin; until it is changed, the plugin's
``default_tag`` applies.
"""

from __future__ import annotations

from typing import Any

from pydantic import TypeAdapter, ValidationError

from majakka.core.db import Database
from majakka.core.inventory import InventoryService, Label
from majakka.core.logbook import AuditLog
from majakka.core.models import Host
from majakka.core.plugins.manager import PluginManager

SETTING = "plugin_tag"  # plugin id -> tag, or "" for none
_TAG = TypeAdapter(Label)


class HostUse:
    def __init__(
        self, db: Database, audit: AuditLog, plugins: PluginManager, inventory: InventoryService
    ) -> None:
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._inventory = inventory
        self._saved: dict[str, str] = {}

    async def load(self) -> None:
        saved: Any = await self._db.get_setting(SETTING, {})
        self._saved = dict(saved)

    def tag(self, plugin_id: str) -> str:
        """The tag that claims hosts for the plugin, or "" if it has none."""
        manifest = self._plugins.host_users().get(plugin_id)
        if manifest is None:
            return ""
        return self._saved.get(plugin_id, manifest.default_tag or "")

    def own_types(self, plugin_id: str) -> list[str]:
        """The OS types that the plugin adds. It uses all hosts with one of these."""
        manifest = self._plugins.host_users().get(plugin_id)
        return [k.id for k in manifest.os_types] if manifest else []

    @staticmethod
    def check_tag(tag: str) -> str:
        """Raises ValueError with a message for the user."""
        tag = tag.strip()
        try:
            return _TAG.validate_python(tag) if tag else ""
        except ValidationError as exc:
            raise ValueError("Enter one tag of up to 64 characters, without commas.") from exc

    async def save_tag(self, plugin_id: str, tag: str) -> None:
        manifest = self._plugins.host_users()[plugin_id]
        new = self.check_tag(tag)
        old = self.tag(plugin_id)
        self._saved = {**self._saved, plugin_id: new}
        await self._db.set_setting(SETTING, self._saved)
        if new != old:
            await self._audit.record(
                "settings.edit",
                f"Tag of plugin {manifest.short_name}",
                old=old or "none",
                new=new or "none",
            )

    def plugins_for(self, host: Host) -> list[str]:
        """Ids of the loaded plugins that use the host."""
        has = {t.casefold() for t in host.tags}
        return [
            plugin_id
            for plugin_id in self._plugins.host_users()
            if plugin_id in host.plugins
            or self.tag(plugin_id).casefold() in has
            or host.os_type in self.own_types(plugin_id)
        ]

    def hosts_for(self, plugin_id: str) -> list[Host]:
        return [h for h in self._inventory.all() if plugin_id in self.plugins_for(h)]
