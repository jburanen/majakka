from __future__ import annotations

import ipaddress
import re
import ssl
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import TYPE_CHECKING

from majakka.core.transport.https import HttpsApi
from majakka.core.transport.smtp import send_mail

if TYPE_CHECKING:
    from majakka.core.host_keys import HostKeyService
    from majakka.core.models import Host
    from majakka.core.secrets import SecretStore


SUPPORTED = frozenset({"ssh", "winrm"})  # what TransportFactory can open
_SERVER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}|[0-9A-Fa-f:.]{2,45}")
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
# Names that are only for local networks: hosts are reached with open_api(), not by name.
LOCAL_SUFFIXES = (".local", ".lan", ".internal", ".localhost", ".localdomain", ".home.arpa")


def public_name(name: str) -> str:
    """The DNS name of a public service, in lower case. Raises ValueError for an address, or a
    name that is only for local networks."""
    name = name.strip().lower().removesuffix(".")
    try:
        ipaddress.ip_address(name.strip("[]"))
    except ValueError:
        pass
    else:
        raise ValueError("a public API is reached by its name, not an address")
    labels = name.split(".")
    if len(name) > 253 or len(labels) < 2 or not all(_LABEL.match(x) for x in labels):
        raise ValueError(f"not the DNS name of a public service: {name[:80]!r}")
    if f".{name}".endswith(LOCAL_SUFFIXES) or labels[-1].isdigit():
        raise ValueError(f"not the name of a public service: {name[:80]!r}")
    return name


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
    async def run(
        self,
        command: str,
        *,
        timeout: float = 300,
        sudo: bool = False,
        stdin: bytes | None = None,
    ) -> CommandResult:
        """Run a command on the host. ``stdin`` (since plugin API 8.12) is what it can read there:
        for a password, which others on the host could see in a command, or for a file. Not on
        Windows hosts, where it raises ValueError."""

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

    def open_web_api(
        self, name: str, *, port: int = 443, headers: Mapping[str, str] | None = None
    ) -> HttpsApi:
        """The HTTPS API of a public service, by its DNS name, such as ``api.example.com``, for
        plugins that use no host. Its certificate must be one that the system trusts. Raises
        ValueError for an address, or a name that is only for local networks."""
        if not 1 <= port <= 65535:
            raise ValueError("invalid port")
        return HttpsApi(public_name(name), port, headers)

    def open_server_api(
        self,
        address: str,
        *,
        port: int = 443,
        headers: Mapping[str, str] | None = None,
        certificate: str | None = None,
        tls: bool = True,
    ) -> HttpsApi:
        """The HTTPS API of a server that is not a host of Majakka, by the name or address that
        an administrator entered in the plugin's settings, also on the local network (since
        plugin API 8.1). ``certificate`` is as for open_api(). ``tls=False`` (since 8.11): plain
        HTTP, for one that has nothing else. Send no secrets then: anyone on the way can read
        them. Raises ValueError."""
        address = address.strip()
        if certificate and not tls:
            raise ValueError("Plain HTTP has no certificate.")
        if not _SERVER.fullmatch(address) or not 1 <= port <= 65535:
            raise ValueError("Enter the name or address of the server, and a port up to 65535.")
        try:
            return HttpsApi(address, port, headers, certificate, tls=tls)
        except ssl.SSLError as exc:
            raise ValueError("The trusted certificate is not a certificate in PEM.") from exc

    async def send_mail(
        self,
        message: EmailMessage,
        to: Sequence[str],
        *,
        host: str,
        port: int,
        security: str = "starttls",
        username: str = "",
        password: str = "",
        certificate: str | None = None,
    ) -> None:
        """Send an email through an SMTP server (since plugin API 7.25), for notifiers.
        ``security``: "starttls", "tls" or "none", see SmtpSecurity. Without ``certificate``
        (PEM), the server needs one that the system trusts; with it, only exactly that one is
        accepted. Raises CertificateError, ValueError or ConnectionError, each with a message
        for the user."""
        await send_mail(
            message,
            to,
            host=host,
            port=port,
            security=security,
            username=username,
            password=password,
            certificate=certificate,
        )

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
