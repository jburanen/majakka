"""Restarting a host when a user asks for it. The drawer for that is in web/reboot_routes.py, and
the job engine does it: it asks the maintenance window, and keeps what else that stopped."""

from __future__ import annotations

from majakka.core.access import AccessMonitor
from majakka.core.bootstrap import BootstrapService
from majakka.core.models import Host
from majakka.core.transport import TransportFactory

TIMEOUT = 60  # seconds
# Both wait a minute, so that the answer still arrives, and someone on the host can stop it.
COMMANDS = {
    "linux": "shutdown -r +1 'majakka: reboot'",
    "windows": "shutdown.exe /r /t 60 /c 'majakka: reboot' /d p:0:0",
}


class RebootError(Exception):
    """The host was not restarted. The message is for the user."""


class Reboots:
    def __init__(
        self, transports: TransportFactory, access: AccessMonitor, bootstrap: BootstrapService
    ) -> None:
        self._transports = transports
        self._access = access
        self._bootstrap = bootstrap

    def possible(self, host: Host) -> bool:
        """Majakka has a login for it, and knows the command."""
        return self._bootstrap.kind(host) in COMMANDS and self._access.can_test(host)

    async def reboot(self, host: Host) -> None:
        """Returns once the host has accepted it."""
        kind = self._bootstrap.kind(host)
        if kind is None or not self.possible(host):
            raise RebootError(f"Majakka cannot sign in to {host.name} to reboot it.")
        async with await self._transports.open(host) as t:
            result = await t.run(COMMANDS[kind], sudo=True, timeout=TIMEOUT)
        if not result.ok:
            reason = (result.stderr.strip() or result.stdout.strip())[:300]
            raise RebootError(f"{host.name} refused to reboot{f': {reason}' if reason else '.'}")
