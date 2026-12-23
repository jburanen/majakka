"""The regular refresh of what plugins know about their hosts.

A plugin names the action that reads its data again in ``PluginManifest.refresh``. Core runs
it as a job on the plugin's hosts: along with the refresh of the hosts (see schedule.py), or
on a schedule of its own from the plugin's settings page. Like there, runs that were due while
Majakka was not running are skipped.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from majakka.core.access import AccessState, HostAccess
from majakka.core.db import Database
from majakka.core.host_use import HostUse
from majakka.core.inventory import InventoryService
from majakka.core.jobs import JobEngine
from majakka.core.logbook import AuditLog
from majakka.core.models import Host
from majakka.core.plugins.base import PluginManifest
from majakka.core.plugins.manager import PluginManager
from majakka.core.schedule import check_cron, next_run
from majakka.core.system import SystemSettings
from majakka.log import get_logger

log = get_logger(__name__)

SETTING = "plugin_refresh"  # plugin id -> crontab, or "" for along with the hosts
MINUTE = timedelta(minutes=1)  # the smallest step in a crontab
WITH_HOSTS = "with the hosts"  # in the audit log


class PluginRefresh:
    def __init__(
        self,
        db: Database,
        audit: AuditLog,
        plugins: PluginManager,
        host_use: HostUse,
        inventory: InventoryService,
        jobs: JobEngine,
        system: SystemSettings,
    ) -> None:
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._host_use = host_use
        self._inventory = inventory
        self._jobs = jobs
        self._system = system
        self._saved: dict[str, str] = {}
        self._task: asyncio.Task[None] | None = None

    async def load(self) -> None:
        saved: Any = await self._db.get_setting(SETTING, {})
        for plugin_id, cron in dict(saved).items():
            try:
                self._saved[plugin_id] = self.check(cron)
            except ValueError:
                log.warning("plugin.refresh_not_valid", plugin=plugin_id)  # the default is used

    # ------------------------------------------------------------------ schedules
    def users(self) -> dict[str, PluginManifest]:
        """The loaded plugins that have something to refresh."""
        return {i: m for i, m in self._plugins.host_users().items() if m.refresh}

    def schedule(self, plugin_id: str) -> str:
        """Its own crontab expression, or "" to go along with the hosts."""
        manifest = self.users().get(plugin_id)
        if manifest is None or manifest.refresh is None:
            return ""
        return self._saved.get(plugin_id, manifest.refresh.schedule)

    def next_run(self, plugin_id: str) -> datetime:
        if cron := self.schedule(plugin_id):
            return next_run(cron, self._system.time_zone, datetime.now(UTC))
        return self._system.next_host_refresh()

    @staticmethod
    def check(value: str) -> str:
        """Raises ValueError with a message for the user."""
        return check_cron(value) if value.strip() else ""

    async def save(self, plugin_id: str, value: str) -> None:
        manifest = self.users()[plugin_id]
        new, old = self.check(value), self.schedule(plugin_id)
        self._saved = {**self._saved, plugin_id: new}
        await self._db.set_setting(SETTING, self._saved)
        if new != old:
            await self._audit.record(
                "settings.edit",
                f"Refresh of plugin {manifest.short_name}",
                old=old or WITH_HOSTS,
                new=new or WITH_HOSTS,
            )

    # ------------------------------------------------------------------ runs
    async def with_hosts(self, tested: Mapping[str, HostAccess]) -> None:
        """These hosts were just refreshed: so are the plugins without their own schedule."""
        works = {i for i, r in tested.items() if r.login.state is AccessState.WORKING}
        for plugin_id in self.users():
            if not self.schedule(plugin_id):
                hosts = self._host_use.hosts_for(plugin_id)
                await self._start(plugin_id, [h for h in hosts if h.id in works])

    async def read_now(self, host: Host) -> None:
        """Majakka can sign in to the host from now on: don't wait for the next refresh."""
        for plugin_id in self.users():
            if plugin_id in self._host_use.plugins_for(host):
                await self._start(plugin_id, [host])

    async def now(self, plugin_id: str) -> str:
        """A user pressed Refresh on a page of the plugin: read all of its hosts, and return the id
        of the job. Raises ValueError with a message for the user."""
        manifest = self.users()[plugin_id]
        assert manifest.refresh is not None
        hosts = self._host_use.hosts_for(plugin_id)
        ready = [h for h in hosts if not self._inventory.needs_credentials(h)]
        if not ready:
            raise ValueError(f"{manifest.long_name} has no hosts that it can read yet.")
        return await self._jobs.start_action(plugin_id, manifest.refresh.action, ready)

    async def due(self, since: datetime, until: datetime) -> None:
        """Start those whose own schedule has a run after ``since``, up to ``until``."""
        for plugin_id in self.users():
            cron = self.schedule(plugin_id)
            if cron and next_run(cron, self._system.time_zone, since) <= until:
                await self._start(plugin_id, self._host_use.hosts_for(plugin_id))

    async def _start(self, plugin_id: str, hosts: Iterable[Host]) -> None:
        refresh = self.users()[plugin_id].refresh
        assert refresh is not None
        ready = [h for h in hosts if not self._inventory.needs_credentials(h)]
        if not ready:
            return
        try:
            await self._jobs.start_action(plugin_id, refresh.action, ready)
        except Exception as exc:  # noqa: BLE001 - the others go on, and this one next time
            log.error("plugin.refresh_failed", plugin=plugin_id, error=repr(exc))

    async def _run(self) -> None:
        last = datetime.now(UTC)
        while True:
            # Each minute, so that a plugin, schedule or clock that changed is noticed.
            minute = datetime.now(UTC).replace(second=0, microsecond=0) + MINUTE
            await asyncio.sleep(max(0.05, (minute - datetime.now(UTC)).total_seconds()))
            now = datetime.now(UTC)
            try:
                await self.due(last, now)
            except Exception as exc:  # noqa: BLE001 - try again in a minute
                log.error("plugins.refresh_failed", error=repr(exc))
            last = now

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
