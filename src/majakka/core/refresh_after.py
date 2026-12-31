"""Reads hosts again after a job changed them, so that all plugins know how they are now.

The job engine says what each job changed, see Changes in jobs.py. Every plugin that uses one of
those hosts then reads it, as in the regular refresh, see plugin_refresh.py. A host that the job
restarted is read once it is back, and so are the hosts that ran on it. As with schedules, what
Majakka still waited for when it stops is skipped: the regular refresh reads those hosts.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

from majakka.core.access import AccessMonitor
from majakka.core.inventory import InventoryService
from majakka.core.jobs import Changes
from majakka.core.logbook import set_actor
from majakka.core.plugin_refresh import PluginRefresh
from majakka.log import get_logger

log = get_logger(__name__)

ACTOR = "system"
# Seconds.
FIRST = 75  # before the first look: hosts restart a minute after they are asked to
EVERY = 15  # between looks
SETTLE = 30  # after it is back, for its services. Windows may also restart once more
LIMIT = 7200  # large updates of Windows can take long
BLIND = 300  # for hosts whose uptime Majakka cannot read
SAME_START = timedelta(seconds=20)  # two readings of the uptime differ by less


class RefreshAfter:
    def __init__(
        self, refresh: PluginRefresh, access: AccessMonitor, inventory: InventoryService
    ) -> None:
        self._refresh = refresh
        self._access = access
        self._inventory = inventory
        self._tasks: set[asyncio.Task[None]] = set()
        self._waits: dict[str, asyncio.Task[None]] = {}  # by host id: until it is back
        self._stopped = False

    def changed(self, title: str, changes: Changes) -> None:
        """A job with this title has ended."""
        if not self._stopped:
            # In the context of the job: a workflow is not started by what its own run caused.
            self._start(self._after(f"After: {title}", changes))

    def waiting(self) -> list[str]:
        """The ids of the hosts that are not back yet."""
        return sorted(self._waits)

    def _start(self, run: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(run)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _after(self, trigger: str, changes: Changes) -> None:
        set_actor(ACTOR)  # no user asked for this
        for host_id, asked in changes.restarted.items():
            if old := self._waits.get(host_id):  # it restarts again: that is the one to wait for
                old.cancel()
            self._waits[host_id] = self._start(self._when_back(host_id, asked, trigger))
        # The others now. One that restarts is read when it is back.
        ids = [i for i in sorted(changes.hosts) if i not in self._waits]
        try:
            hosts = self._inventory.select(ids=ids) if ids else []
            await self._refresh.after_change(hosts, changes.plugins, trigger)
        except Exception as exc:  # noqa: BLE001 - the regular refresh reads them
            log.error("refresh_after.failed", error=repr(exc))

    # ------------------------------------------------------------------ restarts
    async def _when_back(self, host_id: str, asked: datetime, trigger: str) -> None:
        try:
            back = await self._is_back(host_id, asked)
            host = self._inventory.get(host_id)
            if host and back:
                await self._refresh.after_change([host], (), trigger)
            elif host:
                log.warning("refresh_after.not_back", host=host_id)
        except Exception as exc:  # noqa: BLE001 - the regular refresh reads it
            log.error("refresh_after.failed", host=host_id, error=repr(exc))
        finally:
            if self._waits.get(host_id) is asyncio.current_task():
                del self._waits[host_id]

    async def _is_back(self, host_id: str, asked: datetime) -> bool:
        """Waits until the host has started after ``asked``. That it answers says nothing: it
        does until it goes down. False if it does not answer in the end."""
        host = self._inventory.get(host_id)
        if host is None:
            return False
        if not self._access.can_test(host) or self._access.uptime(host) is None:
            await asyncio.sleep(BLIND)
            return True
        until = time.monotonic() + LIMIT
        await asyncio.sleep(FIRST)
        while time.monotonic() < until:
            since = await self._started_at(host_id)
            if since and since > asked:
                await asyncio.sleep(SETTLE)
                again = await self._started_at(host_id)
                if again and abs(again - since) < SAME_START:
                    return True
            await asyncio.sleep(EVERY)
        # Such as one where someone cancelled the restart.
        return await self._started_at(host_id) is not None

    async def _started_at(self, host_id: str) -> datetime | None:
        """When the host started, as it says now. None if it does not answer."""
        now = datetime.now(UTC)
        host = self._inventory.get(host_id)
        if host is None:
            return None
        await self._access.read_facts(host)
        uptime = self._access.uptime(host)
        return uptime.since if uptime and uptime.checked_at >= now else None

    async def stop(self) -> None:
        self._stopped = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
