"""The maintenance window of a host: when its plugins may restart it, or change it at all.

A host without one has no limits. The window is on some days of the week, in Majakka's time
zone; one that ends before it starts goes on into the next day.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from majakka.core.models import DAYS, Host, MaintenanceScope, MaintenanceWindow


def is_open(window: MaintenanceWindow, zone: str, at: datetime) -> bool:
    local = at.astimezone(ZoneInfo(zone))
    today, now = local.weekday(), f"{local:%H:%M}"
    if window.start < window.end:
        return today in window.days and window.start <= now < window.end
    # Past midnight, it belongs to the day it started on. The same time twice is a whole day.
    yesterday = (today - 1) % 7
    return (today in window.days and now >= window.start) or (
        yesterday in window.days and now < window.end
    )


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
