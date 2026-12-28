"""SSH transport built on asyncssh.

Host keys are verified against the keys trusted in Majakka or the known_hosts
file (see :mod:`majakka.core.host_keys`), unless that is off for the host.
sudo gets the account's password over stdin if Majakka has it.
"""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, Any

import asyncssh

from majakka.core.host_keys import (
    HostKeyChangedError,
    HostKeyError,
    KeySource,
    display,
    endpoint,
)
from majakka.core.transport.base import CommandResult, LoginRefusedError, Transport

if TYPE_CHECKING:
    from majakka.core.host_keys import HostKeyService
    from majakka.core.models import Host
    from majakka.core.transport.base import Login

CHECK_IT = "Check it on its SSH host key page."
STDIN_MARK = "@@majakka-stdin"


def _text(output: object) -> str:
    return output.decode("utf-8", "replace") if isinstance(output, bytes) else str(output or "")


class SSHTransport(Transport):
    def __init__(
        self, conn: asyncssh.SSHClientConnection, sudo_password: str | None = None
    ) -> None:
        self._conn = conn
        self._sudo_password = sudo_password

    @classmethod
    async def connect(
        cls, host: Host, login: Login, host_keys: HostKeyService | None
    ) -> SSHTransport:
        c = host.connection
        if host_keys is None:
            # Fail closed: only the host's own setting turns verification off.
            raise RuntimeError("ssh host keys are not configured")
        kwargs: dict[str, Any] = {
            "host": c.address,
            "port": c.port or 22,
            "username": login.username,
            "known_hosts": await host_keys.known_hosts_for(host),
            "connect_timeout": c.options.get("connect_timeout", 15),
        }
        if login.ssh_key or login.password:
            # Only what was asked for, not keys that Majakka's own user may have.
            kwargs |= {"client_keys": None, "agent_path": None}
            if login.ssh_key:
                kwargs["client_keys"] = [asyncssh.import_private_key(login.ssh_key + "\n")]
            else:
                kwargs["password"] = login.password
        try:
            conn = await asyncssh.connect(**kwargs)
        except asyncssh.PermissionDenied as exc:
            raise LoginRefusedError(f"{c.address} refused the login of {login.username}.") from exc
        except (asyncssh.HostKeyNotVerifiable, asyncssh.KeyExchangeFailed) as exc:
            # KeyExchangeFailed: among others, the server has no key of a trusted type.
            if not c.verify_host_key:
                raise
            where = display(*endpoint(host))
            if (await host_keys.known(host))[1] is KeySource.NONE:
                problem = f"No host key is trusted for {where}."
                raise HostKeyError(f"{problem} {CHECK_IT}") from exc
            if isinstance(exc, asyncssh.HostKeyNotVerifiable):
                problem = f"The host key of {where} is not the trusted one. It may have changed."
            else:
                problem = f"{where} did not offer the trusted host key ({exc})."
            raise HostKeyChangedError(f"{problem} {CHECK_IT}") from exc
        return cls(conn, login.sudo_password)

    async def run(
        self,
        command: str,
        *,
        timeout: float = 300,
        sudo: bool = False,
        stdin: bytes | None = None,
    ) -> CommandResult:
        if stdin is not None:
            if not sudo:
                return await self._run(command, stdin, timeout)
            # The line with the password is still there if sudo did not ask for it. The command
            # must not get it: skip everything up to the mark.
            script = f'while IFS= read -r x && [ "$x" != {STDIN_MARK} ]; do :; done; {command}'
            return await self._sudo(script, f"{STDIN_MARK}\n".encode() + stdin, timeout)
        if not sudo:
            return await self._run(command, None, timeout)
        # The password for sudo is on stdin. The command must not get to read it.
        return await self._sudo(f"exec </dev/null; {command}", "", timeout)

    async def run_as_root(
        self, script: str, *, stdin: str = "", timeout: float = 300
    ) -> CommandResult:
        """Run a script as root, with sudo unless the user is root. ``stdin`` may
        follow a line with the password for sudo, if sudo did not ask for it."""
        me = await self._run("id -u", None, timeout)
        if me.stdout.strip() == "0":
            return await self._run(f"sh -c {shlex.quote(script)}", stdin, timeout)
        return await self._sudo(script, stdin, timeout)

    async def _sudo(self, script: str, stdin: str | bytes, timeout: float) -> CommandResult:
        quoted = shlex.quote(script)
        if self._sudo_password is None:
            return await self._run(f"sudo -n sh -c {quoted}", stdin, timeout)
        # -k: ask even if it was entered a moment ago, so the line is always read.
        command = f"sudo -k -S -p '' sh -c {quoted}"
        given = stdin if isinstance(stdin, bytes) else stdin.encode()
        return await self._run(command, f"{self._sudo_password}\n".encode() + given, timeout)

    async def _run(self, command: str, stdin: str | bytes | None, timeout: float) -> CommandResult:
        if isinstance(stdin, bytes):
            raw = await self._conn.run(
                command, input=stdin, encoding=None, check=False, timeout=timeout
            )
            return CommandResult(
                exit_status=raw.exit_status if raw.exit_status is not None else -1,
                stdout=_text(raw.stdout),
                stderr=_text(raw.stderr),
            )
        result = await self._conn.run(command, input=stdin, check=False, timeout=timeout)
        return CommandResult(
            exit_status=result.exit_status if result.exit_status is not None else -1,
            stdout=str(result.stdout or ""),
            stderr=str(result.stderr or ""),
        )

    async def close(self) -> None:
        self._conn.close()
        await self._conn.wait_closed()
