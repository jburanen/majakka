"""Icons that users chose for plugins, in place of the plugin's own. They are the same for all
users, and have the names that links on the dashboard use: see ``links.py``."""

from __future__ import annotations

from majakka.core.db import Database
from majakka.core.links import LinkIcon, icon_tag, link_icon
from majakka.core.logbook import AuditLog
from majakka.core.plugins.manager import PluginManager

SETTING = "plugin_icons"  # plugin id -> the name of an icon


class PluginIcons:
    def __init__(self, db: Database, audit: AuditLog, plugins: PluginManager) -> None:
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._saved: dict[str, str] = {}

    async def load(self) -> None:
        self._saved = dict(await self._db.get_setting(SETTING, {}))

    def name(self, plugin_id: str) -> str:
        """Empty: the plugin has its own icon."""
        return self._saved.get(plugin_id, "")

    def all(self) -> dict[str, LinkIcon]:
        """What to draw, by plugin id."""
        return {i: found for i, name in self._saved.items() if (found := link_icon(name))}

    def check(self, name: str) -> str:
        """The name as it is kept. Raises ValueError with a message for the user."""
        if len(name) > 100:
            raise ValueError("The name of an icon has up to 100 characters.")
        try:
            return icon_tag(name)
        except ValueError as exc:
            raise ValueError(f"Icon: {exc}.") from exc

    async def forget(self, tag: str) -> int:
        """Plugins that had an icon that is deleted get their own back. How many had it."""
        kept = {i: n for i, n in self._saved.items() if n != tag}
        gone = len(self._saved) - len(kept)
        if gone:
            self._saved = kept
            await self._db.set_setting(SETTING, kept)
        return gone

    async def save(self, plugin_id: str, name: str) -> None:
        """An empty name brings back the icon of the plugin. Raises ValueError."""
        found = self._plugins.found.get(plugin_id)
        if found is None:
            raise ValueError("There is no such plugin.")
        new, old = self.check(name), self.name(plugin_id)
        if new == old:
            return
        kept = {i: n for i, n in self._saved.items() if i != plugin_id}
        self._saved = {**kept, plugin_id: new} if new else kept
        await self._db.set_setting(SETTING, self._saved)
        subject = f"Icon of plugin {found.manifest.short_name}"
        await self._audit.record("settings.edit", subject, old=old, new=new)
