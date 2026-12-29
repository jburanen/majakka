"""Numbers that plugins add to what is known about a host, the same for every OS.

Core adds up what the plugins that use a host report, and gives the sums to everyone as
``host.facts["data"]``: plugins for other systems report the same numbers, so they can be put
together. There are only a few, chosen in advance, so that each means the same everywhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Protocol

from majakka.core.models import Host


class DataPoint(StrEnum):
    UPDATES = "updates"
    SECURITY_CRITICAL = "security.critical"
    SECURITY_HIGH = "security.high"
    SECURITY_MEDIUM = "security.medium"
    SECURITY_LOW = "security.low"
    SECURITY_UNKNOWN = "security.unknown"
    BACKUPS = "backups"  # since plugin API 8.7
    REBOOT = "reboot"  # since plugin API 9.4


# What each one counts, for users and for plugins that report it.
DATA_POINTS: dict[DataPoint, str] = {
    DataPoint.UPDATES: "Updates that can be installed",
    DataPoint.SECURITY_CRITICAL: "Security updates that resolve a CVE with a CVSS score from 9",
    DataPoint.SECURITY_HIGH: "Security updates whose worst CVE has a CVSS score from 7 to 8.9",
    DataPoint.SECURITY_MEDIUM: "Security updates whose worst CVE has a CVSS score from 4 to 6.9",
    DataPoint.SECURITY_LOW: "Security updates whose worst CVE has a CVSS score below 4",
    DataPoint.SECURITY_UNKNOWN: "Security updates without a CVSS score: no CVE or score is known",
    DataPoint.BACKUPS: "Backups of the host that run on a schedule: 0 if it has none",
    DataPoint.REBOOT: "Whether the host has to restart to finish an update: 1 if so, or else 0",
}


class Enricher(Protocol):
    async def __call__(self, host: Host, values: Mapping[DataPoint, int]) -> None: ...


async def _no_data(host: Host, values: Mapping[DataPoint, int]) -> None:
    """Used where there is no core, such as in a plugin's own tests."""
