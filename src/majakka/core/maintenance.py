"""The maintenance window of a host: when its plugins may restart it, or change it at all.

A host without one has no limits. The window is on some days of the week, in Majakka's time
zone; one that ends before it starts goes on into the next day.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from majakka.core.events import EventBus
from majakka.core.models import DAYS, Event, Host, MaintenanceScope, MaintenanceWindow
from majakka.log import get_logger

log = get_logger(__name__)

BEGINS = "host.maintenance"  # the event
MINUTE = timedelta(minutes=1)


def opened_on(window: MaintenanceWindow, zone: str, at: datetime) -> date | None:
    """The day on which the window that is open then began. None: it is not open."""
    local = at.astimezone(ZoneInfo(zone))
    today, now = local.date(), f"{local:%H:%M}"
    if window.start < window.end:
        return (
            today if today.weekday() in window.days and window.start <= now < window.end else None
        )
    # Past midnight, it belongs to the day it started on. The same time twice is a whole day.
    if today.weekday() in window.days and now >= window.start:
        return today
    yesterday = today - timedelta(days=1)
    return yesterday if yesterday.weekday() in window.days and now < window.end else None


def is_open(window: MaintenanceWindow, zone: str, at: datetime) -> bool:
    return opened_on(window, zone, at) is not None


def describe(window: MaintenanceWindow, zone: str) -> str:
    """Such as "Sat, Sun 02:00 to 04:00 (UTC)"."""
    days = "every day" if len(window.days) == 7 else ", ".join(DAYS[d] for d in window.days)
    return f"{days} {window.start} to {window.end} ({zone})"


class Maintenance:
    def __init__(self, find: Callable[[str], Host | None], zone: Callable[[], str]) -> None:
        self._find = find
        self._zone = zone

    def _closed(self, host: Host) -> MaintenanceWindow | None:
        """The window, if the host has one and it is not open now."""
        # As it is set now: a job can hold a host for hours.
        window = (self._find(host.id) or host).maintenance
        if window is None or is_open(window, self._zone(), datetime.now(UTC)):
            return None
        return window

    def may_reboot(self, host: Host) -> bool:
        return self._closed(host) is None

    def reboot_refusal(self, host: Host) -> str:
        """Why the host may not be restarted now, for the user. "" if it may."""
        window = self._closed(host)
        if window is None:
            return ""
        return f"Outside the maintenance window of {host.name}: {describe(window, self._zone())}."

    def refusal(self, host: Host) -> str:
        """Why no job may change the host now, for the user. "" if one may. Jobs that only read
        always may."""
        window = self._closed(host)
        if window is None or window.applies_to is not MaintenanceScope.ALL:
            return ""
        return (
            f"Outside the maintenance window of {host.name}, which applies to all jobs that "
            "change it: "
            f"{describe(window, self._zone())}."
        )


class MaintenanceWatch:
    """Publishes an event for each host whose window begins. Users can be notified of it, and it can
    start workflows. As with schedules, windows that began while Majakka was not running are
    skipped. So is one that a user makes while it would be open already: it did not begin."""

    def __init__(
        self, hosts: Callable[[], Iterable[Host]], zone: Callable[[], str], bus: EventBus
    ) -> None:
        self._hosts = hosts
        self._zone = zone
        self._bus = bus
        self._last: dict[str, date] = {}  # host id -> the day of the last one
        self._task: asyncio.Task[None] | None = None

    async def look(self, since: datetime, until: datetime) -> None:
        """Those that began after ``since``, up to ``until``."""
        zone = self._zone()
        began: list[tuple[Host, MaintenanceWindow]] = []
        for host in self._hosts():
            if (window := host.maintenance) is None:
                continue
            day = opened_on(window, zone, until)
            if day is None or day == opened_on(window, zone, since):
                continue
            if self._last.get(host.id) == day:  # the clock was set back: it opens twice
                continue
            self._last[host.id] = day
            began.append((host, window))
        for host, window in began:
            await self._bus.publish(
                Event(
                    type=BEGINS,
                    source="core",
                    host_id=host.id,
                    data={
                        "title": f"The maintenance window of {host.name} begins",
                        "body": f"{describe(window, zone)}.",
                        "link": f"/hosts/{host.id}",
                        "key": host.id,
                    },
                )
            )

    async def _run(self) -> None:
        last = datetime.now(UTC)
        while True:
            minute = datetime.now(UTC).replace(second=0, microsecond=0) + MINUTE
            await asyncio.sleep(max(0.05, (minute - datetime.now(UTC)).total_seconds()))
            now = datetime.now(UTC)
            try:
                await self.look(last, now)
            except Exception as exc:  # noqa: BLE001 - try again in a minute
                log.error("maintenance.watch_failed", error=repr(exc))
            last = now

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
