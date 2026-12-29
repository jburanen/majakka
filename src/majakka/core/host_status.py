"""One status for a host, from all that Majakka knows about it: for the circle at the start of its
row on the Hosts page. The worst part decides, and what is not known never makes it worse."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from majakka.core.access import AccessState, AccessStatus
from majakka.core.models import HealthStatus, Host
from majakka.core.ping import PingState, PingStatus
from majakka.core.plugins.data import DataPoint

OK, WARNING, CRITICAL, UNKNOWN = (
    HealthStatus.OK,
    HealthStatus.WARNING,
    HealthStatus.CRITICAL,
    HealthStatus.UNKNOWN,
)
# How the column sorts: the worst is the highest.
RANK = {OK: 0, UNKNOWN: 1, WARNING: 2, CRITICAL: 3}


@dataclass(frozen=True)
class HostStatus:
    level: HealthStatus
    reasons: tuple[str, ...]  # what is wrong, the worst first, each a sentence

    @property
    def rank(self) -> int:
        return RANK[self.level]

    @property
    def text(self) -> str:
        if self.reasons:
            return " ".join(self.reasons)
        return "Nothing needs attention." if self.level is OK else "Nothing is known yet."


def overall(
    host: Host,
    ping: PingStatus | None,
    login: AccessStatus,
    sudo: AccessStatus,
    host_key: AccessStatus,
    data: Mapping[str, int],
) -> HostStatus:
    """``ping``: None if the host is not pinged. ``data``: the sums of the data points that the
    plugins of the host report. What does not apply to the host does not count."""
    found: list[tuple[HealthStatus, str]] = []
    good = bool(data)

    if ping and ping.state is PingState.DOWN:
        found.append((CRITICAL, f"Ping: {_sentence(ping.message or 'No reply')}"))
    good = good or bool(ping and ping.state is PingState.UP)

    if host.connection.transport == "ssh" and host.connection.verify_host_key:
        if host_key.state is AccessState.REFUSED:
            found.append((CRITICAL, f"Host key: {_sentence(host_key.message)}"))
        elif host_key.state is AccessState.UNKNOWN:  # Majakka does not connect without one
            found.append((WARNING, f"Host key: {_sentence(host_key.message)}"))

    if login.state is AccessState.REFUSED:
        found.append((CRITICAL, f"Login: {_sentence(login.message)}"))
    elif login.state is AccessState.WORKING:
        good = True
        if sudo.state is AccessState.REFUSED:
            found.append((WARNING, f"Login: {_sentence(sudo.message)}"))

    if count := data.get(DataPoint.SECURITY_CRITICAL, 0):
        found.append((CRITICAL, f"{_updates(count)} Critical."))
    if count := data.get(DataPoint.SECURITY_HIGH, 0):
        found.append((WARNING, f"{_updates(count)} High."))
    if data.get(DataPoint.REBOOT, 0):
        found.append((WARNING, "A reboot is pending."))

    found.sort(key=lambda f: -RANK[f[0]])  # stable: in the order above within each level
    level = found[0][0] if found else OK if good else UNKNOWN
    return HostStatus(level, tuple(text for _, text in found))


def _updates(count: int) -> str:
    return f"{count} security update{' is' if count == 1 else 's are'}"


def _sentence(text: str) -> str:
    return f"{text.rstrip('.')}."
