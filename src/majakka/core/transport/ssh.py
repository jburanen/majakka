"""SSH transport built on asyncssh.

Host keys are verified against a known_hosts file (mounted from the host,
never committed). Credentials come from SecretStore by reference: either a
private-key file secret or a password secret.
"""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, Any

import asyncssh

from majakka.core.transport.base import CommandResult, Transport

if TYPE_CHECKING:
    from majakka.core.models import Target
    from majakka.core.secrets import SecretStore


class SSHTransport(Transport):
    def __init__(self, conn: asyncssh.SSHClientConnection) -> None:
        self._conn = conn

    @classmethod
    async def connect(
        cls, target: Target, secrets: SecretStore, known_hosts: str | None
    ) -> SSHTransport:
        c = target.connection
        if not known_hosts:
            # Fail closed: never silently disable host-key verification.
            raise RuntimeError("ssh known_hosts file is not configured")
        kwargs: dict[str, Any] = {
            "host": c.address,
            "port": c.port or 22,
            "username": c.username,
            "known_hosts": known_hosts,
            "connect_timeout": c.options.get("connect_timeout", 15),
        }
        if c.credential_ref:
            # options.auth: "key" (default) -> secret is a private-key file;
            #               "password"      -> secret is a password string.
            if c.options.get("auth", "key") == "password":
                kwargs["password"] = secrets.get(c.credential_ref).reveal()
            else:
                kwargs["client_keys"] = [str(secrets.path(c.credential_ref))]
        conn = await asyncssh.connect(**kwargs)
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
