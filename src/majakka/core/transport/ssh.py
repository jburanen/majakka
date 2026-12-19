"""SSH transport built on asyncssh.

Host keys are verified against the keys trusted in Majakka or the known_hosts
file (see :mod:`majakka.core.host_keys`), unless that is off for the target.
Credentials come from SecretStore by reference: either a private-key file secret
or a password secret.
"""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, Any

import asyncssh

from majakka.core.host_keys import HostKeyError, KeySource, display, endpoint
from majakka.core.transport.base import CommandResult, Transport

if TYPE_CHECKING:
    from majakka.core.host_keys import HostKeyService
    from majakka.core.models import Target
    from majakka.core.secrets import SecretStore


class SSHTransport(Transport):
    def __init__(self, conn: asyncssh.SSHClientConnection) -> None:
        self._conn = conn

    @classmethod
    async def connect(
        cls, target: Target, secrets: SecretStore, host_keys: HostKeyService | None
    ) -> SSHTransport:
        c = target.connection
        if host_keys is None:
            # Fail closed: only the target's own setting turns verification off.
            raise RuntimeError("ssh host keys are not configured")
        kwargs: dict[str, Any] = {
            "host": c.address,
            "port": c.port or 22,
            "username": c.username,
            "known_hosts": await host_keys.known_hosts_for(target),
            "connect_timeout": c.options.get("connect_timeout", 15),
        }
        if c.credential_ref:
            # options.auth: "key" (default) -> secret is a private-key file;
            #               "password"      -> secret is a password string.
            if c.options.get("auth", "key") == "password":
                kwargs["password"] = secrets.get(c.credential_ref).reveal()
            else:
                kwargs["client_keys"] = [str(secrets.path(c.credential_ref))]
        try:
            conn = await asyncssh.connect(**kwargs)
        except (asyncssh.HostKeyNotVerifiable, asyncssh.KeyExchangeFailed) as exc:
            # KeyExchangeFailed: among others, the server has no key of a trusted type.
            if not c.verify_host_key:
                raise
            where = display(*endpoint(target))
            if (await host_keys.known(target))[1] is KeySource.NONE:
                problem = f"No host key is trusted for {where}."
            elif isinstance(exc, asyncssh.HostKeyNotVerifiable):
                problem = f"The host key of {where} is not the trusted one. It may have changed."
            else:
                problem = f"{where} did not offer the trusted host key ({exc})."
            raise HostKeyError(f"{problem} Check it on the target's host key page.") from exc
        return cls(conn)

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        if sudo:
            command = f"sudo -n sh -c {shlex.quote(command)}"
        result = await self._conn.run(command, check=False, timeout=timeout)
        return CommandResult(
            exit_status=result.exit_status if result.exit_status is not None else -1,
            stdout=str(result.stdout or ""),
            stderr=str(result.stderr or ""),
        )

    async def close(self) -> None:
        self._conn.close()
        await self._conn.wait_closed()
