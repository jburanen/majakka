"""What Majakka last found out about a host, for ``Host.facts``. Plugins get it with the host.

Only what is known is in there. Nothing here is secret. The keys are part of the plugin API,
see "What is known about a host" in docs/plugins.md.
"""

from __future__ import annotations

from typing import Any

from majakka.core.access import AccessMonitor, AccessState
from majakka.core.host_data import HostData
from majakka.core.models import Host
from majakka.core.ping import PingMonitor, PingState


def known_facts(
    host: Host, access: AccessMonitor, pings: PingMonitor, data: HostData | None = None
) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    if data and (values := data.values(host)):
        facts["data"] = values
    if os := access.os(host):
        facts["os"] = os
    if uptime := access.uptime(host):
        facts["up_since"] = uptime.since
    for name, status in (("login", access.status(host)), ("sudo", access.sudo_status(host))):
        if status.state in (AccessState.WORKING, AccessState.REFUSED):
            facts[name] = status.state.value
    ping = pings.status(host)
    if ping and ping.state in (PingState.UP, PingState.DOWN):
        facts["ping"] = ping.state.value
    return facts
