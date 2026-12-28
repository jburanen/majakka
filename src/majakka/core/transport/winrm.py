"""Windows transport: PowerShell over WinRM.

The connection is always encrypted: by TLS, or over plain HTTP by NTLM/Kerberos
message encryption, which is the Windows default. pypsrp is synchronous, so its
calls run in threads.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
from collections.abc import Iterator
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import requests
from pypsrp.complex_objects import ObjectMeta
from pypsrp.exceptions import AuthenticationError, WinRMError
from pypsrp.powershell import PowerShell, RunspacePool
from pypsrp.wsman import WSMan

from majakka.core.transport.base import CommandResult, LoginRefusedError, Transport

if TYPE_CHECKING:
    from majakka.core.models import Host
    from majakka.core.transport.base import Login

CONNECT_TIMEOUT = 15
HTTP_PORT, HTTPS_PORT = 5985, 5986


class WinRMProblem(StrEnum):
    REFUSED = "refused"  # nothing listens on the port
    TIMEOUT = "timeout"
    NAME = "name"  # not in DNS
    CERTIFICATE = "certificate"
    OTHER = "other"


class WinRMConnectError(ConnectionError):
    """No connection to WinRM, for another reason than the login."""

    def __init__(self, message: str, problem: WinRMProblem) -> None:
        super().__init__(message)
        self.problem = problem


def uses_https(host: Host) -> bool:
    return bool(host.settings.get("protocol", "http") != "http")


def port_of(host: Host) -> int:
    return host.connection.port or (HTTPS_PORT if uses_https(host) else HTTP_PORT)


def _causes(exc: BaseException) -> Iterator[BaseException]:
    """The error and those behind it. requests and urllib3 keep them in several places."""
    todo, seen = [exc], set()
    while todo:
        e = todo.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        yield e
        more = (e.__cause__, e.__context__, getattr(e, "reason", None), *e.args)
        todo += [m for m in more if isinstance(m, BaseException)]


def _connect_error(host: Host, exc: Exception) -> WinRMConnectError:
    causes = list(_causes(exc))

    def due_to(*kinds: type[BaseException]) -> bool:
        return any(isinstance(c, kinds) for c in causes)

    address, port = host.connection.address, port_of(host)
    kind = "HTTPS" if uses_https(host) else "HTTP"
    if due_to(ssl.SSLCertVerificationError):
        return WinRMConnectError(
            f"Majakka does not trust the certificate of WinRM on {address}.",
            WinRMProblem.CERTIFICATE,
        )
    if due_to(socket.gaierror):
        return WinRMConnectError(
            f"Majakka cannot find the address {address}. Check the name, and the DNS server that "
            "Majakka uses.",
            WinRMProblem.NAME,
        )
    if due_to(ConnectionRefusedError):
        return WinRMConnectError(
            f"{address} refused the connection on port {port}. WinRM is probably not set up there "
            f"for {kind}.",
            WinRMProblem.REFUSED,
        )
    if due_to(TimeoutError, requests.Timeout):
        return WinRMConnectError(
            f"{address} did not answer on port {port}. It may be off, or a firewall blocks WinRM.",
            WinRMProblem.TIMEOUT,
        )
    return WinRMConnectError(f"Cannot connect to WinRM: {str(exc)[:300]}", WinRMProblem.OTHER)


class WinRMTransport(Transport):
    """``run()`` takes PowerShell. ``sudo`` has no effect: an administrator's
    remote session already has all its rights."""

    def __init__(self, wsman: WSMan, pool: RunspacePool) -> None:
        self._wsman = wsman
        self._pool = pool

    @classmethod
    async def connect(cls, host: Host, login: Login) -> WinRMTransport:
        https = uses_https(host)
        wsman = WSMan(
            host.connection.address,
            port=port_of(host),
            username=login.username,
            password=login.password,
            ssl=https,
            cert_validation=host.settings.get("protocol") != "https_unverified",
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
            raise _connect_error(host, exc) from exc
        return cls(wsman, pool)

    async def run(
        self,
        command: str,
        *,
        timeout: float = 300,
        sudo: bool = False,
        stdin: bytes | None = None,
    ) -> CommandResult:
        if stdin is not None:
            raise ValueError("Windows hosts take no stdin.")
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
