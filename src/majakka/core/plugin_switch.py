"""Enabling and disabling plugins, and whether they are in the sidebar, in the web UI or API.
Takes effect at once."""

from __future__ import annotations

import asyncio

from majakka.config import PluginSettings
from majakka.core.db import Database
from majakka.core.inventory import InventoryService
from majakka.core.jobs import JobEngine
from majakka.core.logbook import AuditLog
from majakka.core.plugins.base import PluginManifest
from majakka.core.plugins.manager import PluginManager
from majakka.log import get_logger

log = get_logger(__name__)

SETTING = "plugins_disabled"  # a list of plugin ids
HIDDEN_SETTING = "plugins_hidden"  # the same, for those that are not in the sidebar


class PluginSwitch:
    def __init__(
        self,
        db: Database,
        audit: AuditLog,
        plugins: PluginManager,
        inventory: InventoryService,
        jobs: JobEngine,
        configured: PluginSettings,
    ) -> None:
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._inventory = inventory
        self._jobs = jobs
        self._configured = configured
        self.changing = asyncio.Lock()  # held while plugins come, go or change
        self._hidden: set[str] = set()

    async def load(self, *, save: bool = True) -> None:
        """Before the plugins load. Takes over the configuration file once."""
        self._hidden = set(await self._db.get_setting(HIDDEN_SETTING, []))
        disabled = await self._db.get_setting(SETTING)
        if disabled is None:
            if not (self._configured.enabled or self._configured.disabled):
                return
            self._plugins.discover()
            disabled = sorted(self._plugins.unwanted() | set(self._configured.disabled))
            if save:
                await self._db.set_setting(SETTING, disabled)
                log.info("settings.imported", setting=SETTING, value=disabled)
        self._plugins.disable_only(disabled)

    def in_sidebar(self, plugin_id: str) -> bool:
        """Whether users want it there. It also needs a page, see PluginManifest.sidebar."""
        return plugin_id not in self._hidden

    @property
    def hidden(self) -> frozenset[str]:
        """The ids of the plugins that users do not want in the sidebar."""
        return frozenset(self._hidden)

    def loaded(self) -> list[PluginManifest]:
        return [p.instance.manifest for p in self._plugins.plugins.values()]

    async def show(self, plugin_id: str, shown: bool) -> None:
        """In the sidebar of every user, or not. Its page stays available."""
        manifest = self._plugins.found[plugin_id].manifest
        if not manifest.sidebar:
            raise ValueError(f"{manifest.long_name} has no page for the sidebar.")
        async with self.changing:
            if self.in_sidebar(plugin_id) == shown:
                return
            hidden = self._hidden - {plugin_id} if shown else self._hidden | {plugin_id}
            await self._db.set_setting(HIDDEN_SETTING, sorted(hidden))
            self._hidden = hidden
        state = {True: "shown", False: "hidden"}
        await self._audit.record(
            "settings.edit",
            f"Plugin {manifest.short_name} in the sidebar",
            old=state[not shown],
            new=state[shown],
        )

    async def keep(self, plugin_id: str, enabled: bool) -> None:
        """For after a restart."""
        saved = set(await self._db.get_setting(SETTING, []))
        new = saved - {plugin_id} if enabled else saved | {plugin_id}
        await self._db.set_setting(SETTING, sorted(new))

    async def forget(self, plugin_id: str) -> None:
        """It was removed: if it comes back, it is as any new one."""
        await self.keep(plugin_id, enabled=True)
        if plugin_id in self._hidden:
            self._hidden = self._hidden - {plugin_id}
            await self._db.set_setting(HIDDEN_SETTING, sorted(self._hidden))

    async def set(self, plugin_id: str, enabled: bool) -> None:
        """Raises ValueError, with a message for the user, if it cannot be disabled, or
        if it does not load. In that last case it stays enabled."""
        async with self.changing:
            found = self._plugins.found[plugin_id]
            was = plugin_id not in self._plugins.unwanted()
            if enabled:
                await self._plugins.enable(plugin_id)
            else:
                if self._jobs.is_working(plugin_id):
                    raise ValueError(
                        f"{found.manifest.long_name} is working on a job. Try again later."
                    )
                await self._plugins.disable(plugin_id)
            await self.keep(plugin_id, enabled)
            # Its hosts and OS types come or go with it.
            await self._inventory.refresh()
        if was != enabled:
            state = {True: "enabled", False: "disabled"}
            await self._audit.record(
                "settings.edit",
                f"Plugin {found.manifest.short_name}",
                old=state[was],
                new=state[enabled],
            )
        if enabled and plugin_id not in self._plugins.plugins:
            reasons = [e.error for e in self._plugins.errors if e.name == plugin_id]
            raise ValueError(
                f"{found.manifest.long_name} is enabled, but did not load: {' '.join(reasons)}"
            )
