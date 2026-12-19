"""Windows transport: PowerShell over WinRM.

The connection is always encrypted: by TLS, or over plain HTTP by NTLM/Kerberos
message encryption, which is the Windows default. pypsrp is synchronous, so its
calls run in threads.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import requests
from pypsrp.complex_objects import ObjectMeta
from pypsrp.exceptions import AuthenticationError, WinRMError
from pypsrp.powershell import PowerShell, RunspacePool
from pypsrp.wsman import WSMan

from majakka.core.transport.base import CommandResult, LoginRefusedError, Transport

if TYPE_CHECKING:
    from majakka.core.models import Target
    from majakka.core.transport.base import Login

CONNECT_TIMEOUT = 15


class WinRMTransport(Transport):
    """``run()`` takes PowerShell. ``sudo`` has no effect: an administrator's
    remote session already has all its rights."""

    def __init__(self, wsman: WSMan, pool: RunspacePool) -> None:
        self._wsman = wsman
        self._pool = pool

    @classmethod
    async def connect(cls, target: Target, login: Login) -> WinRMTransport:
        protocol = target.settings.get("protocol", "http")
        https = protocol != "http"
        wsman = WSMan(
            target.connection.address,
            port=target.connection.port or (5986 if https else 5985),
            username=login.username,
            password=login.password,
            ssl=https,
            cert_validation=protocol != "https_unverified",
            # Never fall back to sending commands in the clear.
            encryption="auto" if https else "always",
            connection_timeout=CONNECT_TIMEOUT,
            no_proxy=True,
        )
        pool = RunspacePool(wsman)
        try:
            await asyncio.to_thread(pool.open)
        except AuthenticationError as exc:
            await asyncio.to_thread(wsman.close)
            raise LoginRefusedError("The machine refused the username or password.") from exc
        except (requests.RequestException, WinRMError) as exc:
            await asyncio.to_thread(wsman.close)
            raise ConnectionError(f"Cannot connect to WinRM: {str(exc)[:300]}") from exc
        return cls(wsman, pool)

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        return await self.run_script(command, timeout=timeout)

    async def run_script(
        self,
        script: str,
        parameters: dict[str, Any] | None = None,
        secrets: dict[str, str] | None = None,
        *,
        timeout: float = 300,
    ) -> CommandResult:
        """Run a script with parameters. ``secrets`` arrive as SecureString, so that
        PowerShell's own logging does not record them."""
        async with asyncio.timeout(timeout):
            return await asyncio.to_thread(self._invoke, script, parameters or {}, secrets or {})

    def _invoke(
        self, script: str, parameters: dict[str, Any], secrets: dict[str, str]
    ) -> CommandResult:
        ps = PowerShell(self._pool)
        ps.add_script(script)
        for name, value in parameters.items():
            ps.add_parameter(name, value)
        if secrets:
            self._pool.exchange_keys()
        for name, value in secrets.items():
            ps.add_parameter(name, self._pool.serialize(value, ObjectMeta("SS")))
        output = ps.invoke()
        # Programs such as msiexec report failure in $LASTEXITCODE only.
        code = PowerShell(self._pool)
        code.add_script("$c = $global:LASTEXITCODE; $global:LASTEXITCODE = 0; [int]$c")
        exit_status = int((code.invoke() or [0])[-1])
        return CommandResult(
            exit_status=exit_status or int(bool(ps.had_errors)),
            stdout="\n".join(str(o) for o in output if o is not None),
            stderr="\n".join(str(e) for e in ps.streams.error),
        )

    async def close(self) -> None:
        def close() -> None:
            try:
                self._pool.close()
            finally:
                self._wsman.close()

        await asyncio.to_thread(close)
