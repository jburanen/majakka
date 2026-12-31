"""Create a service account for Majakka on a host, with an administrator's login.

The administrator's credentials are used for this one connection. They are never
stored, logged or put on a command line. Majakka generates the new account's
password (and SSH key), signs in with them to check that they work, and only then
saves them, encrypted, as the host's own.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import shlex
import string
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

import asyncssh
from pydantic import BaseModel, ConfigDict, Field

from majakka.core.access import AccessMonitor
from majakka.core.bootstrap_scripts import (
    LINUX_SCRIPT,
    WINDOWS_CHECK,
    WINDOWS_DOMAIN_SCRIPT,
    WINDOWS_SCRIPT,
)
from majakka.core.domain_accounts import DomainAccounts
from majakka.core.host_keys import HostKeyError, HostKeyService, KeySource
from majakka.core.inventory import REFERENCE, HostError, InventoryService
from majakka.core.logbook import ActivityLog
from majakka.core.models import Host
from majakka.core.os_types import check_private_key
from majakka.core.transport import Login, LoginRefusedError, Transport, TransportFactory
from majakka.core.transport.ssh import SSHTransport
from majakka.core.transport.winrm import WinRMConnectError, WinRMProblem, WinRMTransport
from majakka.log import get_logger

log = get_logger(__name__)

Connect = Callable[[Login], Awaitable[Transport]]
Created = tuple[dict[str, Any], Login]  # what to save on the host, and its login
DEFAULT_ACCOUNT = "majakka"
MAX_NAME = {"linux": 32, "windows": 20}  # by OSTypeSpec.service_account
TIMEOUT = 55  # seconds; reverse proxies often give up after 60
PASSWORD_LENGTH = 32
_NAME_RE = re.compile(r"[a-z_][a-z0-9_-]*")
_SYMBOLS = "-_.+"
_DOMAIN_NAME_RE = re.compile(r'[^\s\\/@"]+\\[^\\/@"\[\]:;|=,+*?<>]+|[^\s\\/@"]+@[^\s\\/@"]+')


class BootstrapError(HostError):
    """The account was not set up. The message is for the user."""

    winrm: WinRMProblem | None = None  # why there is no connection to WinRM at all


class BootstrapRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Windows: "domain" gives an account that is in the domain already access to this host.
    kind: Literal["local", "domain"] = "local"
    account: str = DEFAULT_ACCOUNT  # the name of a new one
    domain_username: str = Field(default="", max_length=256)  # DOMAIN\\user or user@domain
    domain_password: str = Field(default="", repr=False, max_length=1000)
    # In place of those two: the id of a host that has the account, see domain_accounts().
    same_as: str = Field(default="", max_length=128)
    administrator: bool = False  # sudo, or the local Administrators group
    # Linux: install sudo if administrator access needs it and it is missing. Only with apt.
    install_sudo: bool = False
    # The account may exist already: give it a new password (and key).
    take_over: bool = False
    # Used once, never stored. A domain account that has its rights already needs none.
    admin_username: str = Field(default="", max_length=128)
    admin_password: str = Field(default="", repr=False, max_length=1000)  # also for sudo
    admin_ssh_key: str = Field(default="", repr=False, max_length=64_000)  # Linux


@dataclass(frozen=True, slots=True)
class OfferedAccount:
    """One that Majakka uses on a host already."""

    host_id: str  # of one of the hosts that have it
    username: str
    domain: str  # the DNS name of the domain of those hosts
    hosts: int
    matches: bool  # by its address, the new host is in that domain


def generate_password() -> str:
    """Every class of character, as Windows' password rules ask for."""
    classes = (string.ascii_lowercase, string.ascii_uppercase, string.digits, _SYMBOLS)
    chars = [secrets.choice(c) for c in classes]
    chars += [secrets.choice("".join(classes)) for _ in range(PASSWORD_LENGTH - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


class BootstrapService:
    def __init__(
        self,
        inventory: InventoryService,
        transports: TransportFactory,
        host_keys: HostKeyService,
        activity: ActivityLog,
        access: AccessMonitor,
        domains: DomainAccounts,
    ) -> None:
        self._domains = domains
        self._inventory = inventory
        self._transports = transports
        self._host_keys = host_keys
        self._activity = activity
        self._access = access
        self._busy: set[str] = set()
        # With a host that has just got its account.
        self.on_created: Callable[[Host], Awaitable[None]] = _nothing

    def kind(self, host: Host) -> str | None:
        """How to create an account on it: "linux", "windows", or None if that is not possible."""
        spec = self._inventory.os_types.get(host.os_type)
        return spec.service_account if spec else None

    def supports(self, host: Host) -> bool:
        return self.kind(host) is not None and self._inventory.is_own(host.id)

    def domain_accounts(self, host: Host) -> list[OfferedAccount]:
        """The domain accounts of other hosts, that this one could use too. If the address says
        that it is in another domain, those are left out."""
        if self.kind(host) != "windows":
            return []
        address = host.connection.address.lower().rstrip(".")
        named = "." in address and not re.fullmatch(r"[\d.]+", address)
        accounts = []
        for a in self._domains.all():
            hosts = [h for h in a.hosts if h.id != host.id]
            matches = address.endswith(f".{a.domain}")
            if hosts and (matches or not named):
                # The first one works, if any does: the password of the others could be outdated.
                accounts.append(OfferedAccount(hosts[0].id, a.name, a.domain, len(hosts), matches))
        return sorted(accounts, key=lambda a: (not a.matches, -a.hosts, a.username.lower()))

    async def needs_host_key(self, host: Host) -> bool:
        """The administrator's password only goes to a machine that is known."""
        if host.connection.transport != "ssh":
            return False
        return (await self._host_keys.known(host))[1] is KeySource.NONE

    async def run(self, host_id: str, request: BootstrapRequest) -> Host:
        host = self._inventory.get(host_id)
        if host is None or not self.supports(host):
            raise BootstrapError("Majakka cannot create a service account on this host.")
        self._check(host, request)
        if await self.needs_host_key(host):
            raise BootstrapError("Accept its SSH host key first.")
        if host_id in self._busy:
            raise BootstrapError("An account is being created on this host right now.")
        self._busy.add(host_id)
        detail: dict[str, Any] = {
            "account": request.account,
            "administrator": request.administrator,
        }
        if request.kind == "domain":
            source = self._inventory.get(request.same_as) if request.same_as else None
            username = source.settings["username"] if source else request.domain_username.strip()
            detail |= {"account": username, "domain_account": True}
        try:
            saved = await self._run(host, request)
        except BootstrapError as exc:
            detail["reason"] = str(exc)[:300]
            await self._activity.record("host.create_account", host, success=False, detail=detail)
            raise
        finally:
            self._busy.discard(host_id)
        # _verify() has just used it.
        sudo = request.administrator
        self._access.verified(saved, sudo=sudo)
        await self._activity.record("host.create_account", host, detail=detail)
        await self.on_created(saved)
        return saved

    def _check(self, host: Host, r: BootstrapRequest) -> None:
        if r.kind == "domain":
            self._check_domain(host, r)
            return
        linux = self.kind(host) == "linux"
        longest = MAX_NAME[self.kind(host) or ""]
        errors = []
        if not _NAME_RE.fullmatch(r.account) or len(r.account) > longest:
            errors.append(
                f"Account name: use up to {longest} lowercase letters, digits, - and _, "
                "starting with a letter."
            )
        admin = r.admin_username.strip()
        if not admin or not admin.isprintable() or admin.startswith("-"):
            errors.append("Administrator's username: enter a value.")
        elif re.split(r"[\\@]", admin)[-1 if "\\" in admin else 0].lower() == r.account:
            errors.append("The service account must be another account than the administrator's.")
        if any(c in r.admin_password for c in "\r\n\0"):
            errors.append("Administrator's password: it cannot have line breaks.")
        if linux and r.admin_ssh_key.strip():
            try:
                check_private_key(r.admin_ssh_key)
            except ValueError as exc:
                errors.append(f"Administrator's SSH key: {exc}.")
        elif not r.admin_password:
            errors.append("Administrator's password: enter a value.")
        if errors:
            raise BootstrapError(*errors)

    def _check_domain(self, host: Host, r: BootstrapRequest) -> None:
        if self.kind(host) != "windows":
            raise BootstrapError("Domain accounts are for Windows hosts.")
        errors = []
        username = r.domain_username.strip()
        if r.same_as:
            if r.same_as not in {a.host_id for a in self.domain_accounts(host)}:
                errors.append("Domain account: choose one from the list, or enter another one.")
        else:
            if not _DOMAIN_NAME_RE.fullmatch(username) or not username.isprintable():
                errors.append("Domain account name: enter it as DOMAIN\\user or user@domain.")
            if not r.domain_password or any(c in r.domain_password for c in "\r\n\0"):
                errors.append("Password of the domain account: enter it, without line breaks.")
        admin = r.admin_username.strip()
        if bool(admin) != bool(r.admin_password):
            errors.append(
                "Temporary administrator: enter the username and password, or leave both empty."
            )
        elif not admin.isprintable() or admin.startswith("-"):
            errors.append("Administrator's username: enter another value.")
        if errors:
            raise BootstrapError(*errors)

    async def _use_domain_account(
        self, connect: Connect, host: Host, r: BootstrapRequest, begun: Callable[[], None]
    ) -> dict[str, Any]:
        """Give the account access and check it. Returns the settings to save. It becomes an
        administrator only after it has signed in: a name can also be that of a group."""
        username, password, domain = r.domain_username.strip(), r.domain_password, ""
        saved = password
        if r.same_as:
            other = self._domains.login_of(r.same_as)
            if other is None:
                raise BootstrapError("That domain account is not in use any more.")
            username, domain = other.username, other.domain
            password, saved = other.password, other.setting
        if not r.admin_username.strip():
            await _verify(connect, Login(username, password=password), r)
            return {**host.settings, "username": username, "password": saved}

        async with await connect(_admin_login(r)) as admin:
            assert isinstance(admin, WinRMTransport)
            begun()

            async def step(name: str) -> tuple[bool, str]:
                values = {"Step": name, "Account": username, "Domain": domain}
                done = await admin.run_script(WINDOWS_DOMAIN_SCRIPT, values)
                match = re.search(r"^majakka-done:(yes|no):(.+)$", done.stdout, re.MULTILINE)
                if match is None:
                    reason = _reason(done.stdout + "\n" + done.stderr, "the script failed")
                    raise BootstrapError(f"The account did not get access: {reason}")
                return match[1] == "yes", match[2].strip()

            added, name = await step("remote")
            login = Login(name, password=password)  # as Windows writes it: DOMAIN\\user
            try:
                await _verify(connect, login, r.model_copy(update={"administrator": False}))
            except Exception as exc:
                note = ""
                if added:
                    try:
                        await step("undo")
                    except Exception:  # noqa: BLE001 - the first problem matters more
                        note = f" {name} is still in the group Remote Management Users there."
                if isinstance(exc, LoginRefusedError):
                    raise BootstrapError(
                        f"The machine refused the login of {name}. Check its password, and that "
                        f"the account is not locked or disabled.{note}"
                    ) from exc
                raise
            if r.administrator:
                await step("administrator")
                await _verify(connect, login, r)
        return {**host.settings, "username": name, "password": saved}

    async def _run(self, host: Host, r: BootstrapRequest) -> Host:
        # Check the host key even if that is off for the host.
        strict = host.connection.model_copy(update={"verify_host_key": True})
        host = host.model_copy(update={"connection": strict})
        create = _linux if self.kind(host) == "linux" else _windows
        started = False

        def begun() -> None:
            nonlocal started
            started = True

        async def connect(login: Login) -> Transport:
            return await self._transports.open_as(host, login)

        try:
            async with asyncio.timeout(TIMEOUT):
                if r.kind == "domain":
                    settings = await self._use_domain_account(connect, host, r, begun)
                else:
                    admin = await connect(_admin_login(r))
                    begun()
                    async with admin:
                        settings, login = await create(admin, host, r)
                    await _verify(connect, login, r)
        except HostError as exc:
            raise exc if isinstance(exc, BootstrapError) else BootstrapError(str(exc)) from exc
        except LoginRefusedError as exc:
            raise BootstrapError(
                _unusable(r, "the machine refused its login")
                if started
                else "The machine refused the administrator's login."
                if r.admin_username.strip()
                else "The machine refused the login of the domain account. Check its password. If "
                "it has no rights on this machine yet, enter a temporary administrator too."
            ) from exc
        except HostKeyError as exc:
            raise BootstrapError(str(exc)) from exc
        except TimeoutError as exc:
            raise BootstrapError(
                f"The machine took too long. {_maybe(r)}"
                if started
                else "The machine did not answer in time."
            ) from exc
        except WinRMConnectError as exc:
            log.warning("bootstrap.failed", host=host.id, error=f"winrm {exc.problem}")
            error = BootstrapError(f"{exc} {_maybe(r)}" if started else str(exc))
            error.winrm = exc.problem
            raise error from exc
        except (OSError, asyncssh.Error) as exc:
            log.warning("bootstrap.failed", host=host.id, error=type(exc).__name__)
            reason = f"The connection failed: {str(exc)[:300]}."
            raise BootstrapError(f"{reason} {_maybe(r)}" if started else reason) from exc
        except Exception as exc:
            # Not the text: a library could put a value in it.
            log.error("bootstrap.failed", host=host.id, error=type(exc).__name__)
            raise BootstrapError(
                f"Something went wrong ({type(exc).__name__}). {_maybe(r) if started else ''}"
            ) from exc
        try:
            # A Docker secret only if the host that has the account already uses it, not one that
            # someone typed as a password.
            password = str(settings.get("password", "")) if r.same_as else ""
            known = [password.removeprefix(REFERENCE)] if password.startswith(REFERENCE) else []
            return await self._inventory.set_account(
                host.id, host.connection.address, settings, references=known
            )
        except HostError as exc:
            raise BootstrapError(_unusable(r, str(exc).rstrip("."))) from exc


async def _nothing(_: Host) -> None: ...


def _admin_login(r: BootstrapRequest) -> Login:
    return Login(
        username=r.admin_username.strip(),
        password=r.admin_password or None,
        ssh_key=r.admin_ssh_key.strip() or None,
        sudo_password=r.admin_password or None,
    )


def _maybe(r: BootstrapRequest) -> str:
    if r.kind == "domain":
        return (
            "The domain account may have access to the machine now, but Majakka has not saved "
            "its login. You can try again."
        )
    return (
        f"The account {r.account} may exist now, but Majakka has not saved its login. "
        "To try again, allow taking over an existing account."
    )


def _unusable(r: BootstrapRequest, reason: str) -> str:
    if r.kind == "domain":
        more = "" if r.admin_username.strip() else " A temporary administrator can give it access."
        return f"The domain account can sign in, but {reason}. Majakka has not saved it.{more}"
    return (
        f"The account {r.account} was set up, but {reason}, so Majakka has not saved it. "
        "Solve this and try again with taking over an existing account allowed."
    )


def _reason(text: str, fallback: str) -> str:
    """Our own message if the script stopped by itself, or the end of the errors."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    own = [line.removeprefix("majakka: ") for line in lines if line.startswith("majakka: ")]
    return (own[-1] if own else " ".join(lines)[-300:]) or fallback


# ------------------------------------------------------------------ Linux
async def _linux(admin: Transport, host: Host, r: BootstrapRequest) -> Created:
    assert isinstance(admin, SSHTransport)
    password = generate_password()
    key = asyncssh.generate_private_key("ssh-ed25519", comment="majakka-service-account")
    private = key.export_private_key("openssh").decode()
    public = key.export_public_key("openssh").decode().strip()
    values = {
        "name": r.account,
        "admin": "1" if r.administrator else "",
        "install_sudo": "1" if r.install_sudo else "",
        "take_over": "1" if r.take_over else "",
        "public_key": public,
    }
    script = "".join(f"{k}={shlex.quote(v)}\n" for k, v in values.items()) + LINUX_SCRIPT
    # The password goes over stdin: other users can see command lines.
    done = await admin.run_as_root(script, stdin=f"majakka-password:{password}\n")
    if not done.ok or "majakka-done" not in done.stdout:
        raise BootstrapError(
            f"The account was not set up: {_reason(done.stderr, 'the script failed')}"
        )
    settings = {
        **host.settings,
        "username": r.account,
        "auth": "key",
        "ssh_key": private,
        "account_password": password,
    }
    return settings, Login(r.account, ssh_key=private, sudo_password=password)


# ------------------------------------------------------------------ Windows
async def _windows(admin: Transport, host: Host, r: BootstrapRequest) -> Created:
    assert isinstance(admin, WinRMTransport)
    password = generate_password()
    done = await admin.run_script(
        WINDOWS_SCRIPT,
        {"Name": r.account, "Administrator": r.administrator, "TakeOver": r.take_over},
        {"Password": password},
    )
    match = re.search(r"^majakka-done:(\S+)$", done.stdout, re.MULTILINE)
    if match is None:
        reason = _reason(done.stdout + "\n" + done.stderr, "the script failed")
        raise BootstrapError(f"The account was not set up: {reason}")
    username = f"{match[1]}\\{r.account}"  # a local account, also if the machine is in a domain
    settings = {**host.settings, "username": username, "password": password}
    return settings, Login(username, password=password)


# ------------------------------------------------------------------ check
async def _verify(connect: Any, login: Login, r: BootstrapRequest) -> None:
    """Sign in with the new account, as plugins will."""
    async with await connect(login) as t:
        if isinstance(t, WinRMTransport):
            found = await t.run(WINDOWS_CHECK)
            is_admin = found.stdout.strip() == "True"
        else:
            found = await t.run("true")
            is_admin = False
            if found.ok and r.administrator:
                root = await t.run("id -u", sudo=True)
                is_admin = root.ok and root.stdout.strip() == "0"
        if not found.ok:
            raise BootstrapError(_unusable(r, "it cannot run commands"))
        if r.administrator and not is_admin:
            raise BootstrapError(_unusable(r, "it does not get administrator access"))
