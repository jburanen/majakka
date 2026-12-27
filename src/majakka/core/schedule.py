"""The regular refresh of the hosts: whether Majakka's login and sudo work, the uptime and
the version of the OS. Plugins can go along with it, see plugin_refresh.py.

When it runs is a crontab expression, read in the time zone from the settings. Runs that
were due while Majakka was not running are skipped, as cron does.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from functools import cache
from itertools import islice, pairwise
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, available_timezones

from cronsim import CronSim, CronSimError

from majakka.log import get_logger

if TYPE_CHECKING:
    from majakka.core.access import AccessMonitor, HostAccess
    from majakka.core.system import SystemSettings

log = get_logger(__name__)

DEFAULT_CRON = "0 1 * * *"
DEFAULT_ZONE = "UTC"
# A run signs in to every host. More often would fill their logs, and could lock accounts.
MIN_MINUTES = 15
CLOCK_CHECK = 60  # seconds: notice soon if the clock of this machine was changed


@cache
def time_zones() -> tuple[str, ...]:
    """The names to choose from, without the many aliases such as "EST5EDT"."""
    places = (z for z in available_timezones() if "/" in z and not z.startswith("Etc/"))
    return (DEFAULT_ZONE, *sorted(places))


def check_zone(value: str) -> str:
    if value not in time_zones():
        raise ValueError("Choose a time zone from the list.")
    return value


def check_cron(value: str) -> str:
    """The expression in its usual form. Raises ValueError with a message for the user."""
    fields = value.split()
    cron = " ".join(fields)
    if len(fields) != 5:
        raise ValueError("Enter a schedule with five fields, such as 0 1 * * *.")
    now = datetime.now(UTC)  # in UTC, so that a change to summer time does not count
    try:
        runs = list(islice(CronSim(cron, now), 1000))
    except CronSimError as exc:
        raise ValueError(f"The schedule {cron} is not valid: {exc}.") from exc
    if not runs:
        raise ValueError(f"The schedule {cron} never runs.")
    if any(b - a < timedelta(minutes=MIN_MINUTES) for a, b in pairwise(runs)):
        raise ValueError(f"Leave at least {MIN_MINUTES} minutes between two runs.")
    return cron


NICKNAMES = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}


def explain_cron(value: str) -> str:
    """A crontab expression in words, such as "At 01:00 every day". Raises ValueError if it is
    none. It may still run too often for Majakka, see check_cron()."""
    cron = " ".join(value.split())
    if cron == "@reboot":
        return "When the host starts"
    cron = NICKNAMES.get(cron, cron)
    if len(cron.split()) != 5:
        raise ValueError("Enter a schedule with five fields, such as 0 1 * * *.")
    try:
        return str(CronSim(cron, datetime.now(UTC)).explain())
    except CronSimError as exc:
        raise ValueError(f"This schedule is not valid: {exc}.") from exc


def next_run(cron: str, zone: str, after: datetime) -> datetime:
    return next(CronSim(cron, after.astimezone(ZoneInfo(zone)))).astimezone(UTC)


class HostRefresh:
    def __init__(self, system: SystemSettings, access: AccessMonitor) -> None:
        self._system = system
        self._access = access
        self.after: Callable[[dict[str, HostAccess]], Awaitable[None]] | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def rescheduled(self) -> None:
        """The setting changed."""
        self._wake.set()

    async def _wait(self, due: datetime) -> bool:
        """False if the schedule changed before it was time."""
        while not self._wake.is_set():
            left = (due - datetime.now(UTC)).total_seconds()
            if left <= 0:
                return True
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(min(left, CLOCK_CHECK)):
                    await self._wake.wait()
        return False

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            if not await self._wait(self._system.next_host_refresh()):
                continue
            try:
                found = await self._access.test_all()
                log.info("hosts.refreshed", hosts=len(found))
                if self.after:
                    await self.after(found)
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.error("hosts.refresh_failed", error=repr(exc))

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
