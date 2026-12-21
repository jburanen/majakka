from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from majakka.core.transport.https import HttpsApi

if TYPE_CHECKING:
    from majakka.core.host_keys import HostKeyService
    from majakka.core.models import Host
    from majakka.core.secrets import SecretStore


SUPPORTED = frozenset({"ssh", "winrm"})  # what TransportFactory can open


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
    """The host does not accept the username, password or key."""


class Transport(ABC):
    """A connection to a single host."""

    @abstractmethod
    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        """Run a command on the host."""

    @abstractmethod
    async def close(self) -> None: ...

    async def __aenter__(self) -> Transport:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


class TransportFactory:
    """Creates transports for hosts based on ``host.connection.transport``."""

    def __init__(self, secrets: SecretStore, host_keys: HostKeyService | None = None) -> None:
        self._secrets = secrets
        self._host_keys = host_keys
        # Called before signing in as the host's own account, see core/access.py.
        self.observe: Callable[[Host], Callable[[Exception | None], None]] = lambda _: (
            lambda _: None
        )

    async def open(self, host: Host) -> Transport:
        report = self.observe(host)
        try:
            transport = await self.open_as(host, self._login(host))
        except Exception as exc:
            report(exc)
            raise
        report(None)
        return transport

    def _login(self, host: Host) -> Login:
        c = host.connection
        if c.credential_ref is None:
            if host.settings:  # defined in Majakka, not by an inventory plugin
                raise LoginRefusedError(f"{host.name} has no credentials yet.")
            return Login(c.username)
        # options.auth: "key" (the default for SSH) or "password" says what the secret is.
        secret = self._secrets.get(c.credential_ref).reveal()
        if c.transport != "ssh" or c.options.get("auth", "key") == "password":
            return Login(c.username, password=secret, sudo_password=secret)
        ref = host.secret_refs.get("account_password")
        sudo = self._secrets.get(ref).reveal() if ref else None
        return Login(c.username, ssh_key=secret, sudo_password=sudo)

    def open_api(
        self,
        host: Host,
        *,
        port: int = 443,
        headers: Mapping[str, str] | None = None,
        certificate: str | None = None,
    ) -> HttpsApi:
        """The HTTPS API of a host. Without ``certificate`` (PEM), the host needs one that the
        system trusts. With it, only that one is accepted, whatever name it has."""
        return HttpsApi(host.connection.address, port, headers, certificate)

    async def open_as(self, host: Host, login: Login) -> Transport:
        """Connect with another login than the host's own."""
        kind = host.connection.transport
        if kind == "ssh":
            from majakka.core.transport.ssh import SSHTransport

            return await SSHTransport.connect(host, login, self._host_keys)
        if kind == "winrm":
            from majakka.core.transport.winrm import WinRMTransport

            return await WinRMTransport.connect(host, login)
        raise ValueError(f"unsupported transport {kind!r} for host {host.id}")
