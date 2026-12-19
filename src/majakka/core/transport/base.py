from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from majakka.core.host_keys import HostKeyService
    from majakka.core.models import Target
    from majakka.core.secrets import SecretStore


@dataclass(slots=True)
class CommandResult:
    exit_status: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_status == 0


@dataclass(frozen=True, slots=True)
class Login:
    """Who to sign in as, with the real secrets. Never store or log one."""

    username: str | None
    password: str | None = field(default=None, repr=False)
    ssh_key: str | None = field(default=None, repr=False)
    sudo_password: str | None = field(default=None, repr=False)  # for when sudo asks


class LoginRefusedError(ConnectionError):
    """The target does not accept the username, password or key."""


class Transport(ABC):
    """A connection to a single target."""

    @abstractmethod
    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        """Run a command on the target."""

    @abstractmethod
    async def close(self) -> None: ...

    async def __aenter__(self) -> Transport:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


class TransportFactory:
    """Creates transports for targets based on ``target.connection.transport``."""

    def __init__(self, secrets: SecretStore, host_keys: HostKeyService | None = None) -> None:
        self._secrets = secrets
        self._host_keys = host_keys

    async def open(self, target: Target) -> Transport:
        return await self.open_as(target, self._login(target))

    def _login(self, target: Target) -> Login:
        c = target.connection
        if c.credential_ref is None:
            if target.settings:  # defined in Majakka, not by an inventory plugin
                raise LoginRefusedError(f"{target.name} has no credentials yet.")
            return Login(c.username)
        # options.auth: "key" (the default for SSH) or "password" says what the secret is.
        secret = self._secrets.get(c.credential_ref).reveal()
        if c.transport != "ssh" or c.options.get("auth", "key") == "password":
            return Login(c.username, password=secret, sudo_password=secret)
        ref = target.secret_refs.get("account_password")
        sudo = self._secrets.get(ref).reveal() if ref else None
        return Login(c.username, ssh_key=secret, sudo_password=sudo)

    async def open_as(self, target: Target, login: Login) -> Transport:
        """Connect with another login than the target's own."""
        kind = target.connection.transport
        if kind == "ssh":
            from majakka.core.transport.ssh import SSHTransport

            return await SSHTransport.connect(target, login, self._host_keys)
        if kind == "winrm":
            from majakka.core.transport.winrm import WinRMTransport

            return await WinRMTransport.connect(target, login)
        raise ValueError(f"unsupported transport {kind!r} for target {target.id}")
