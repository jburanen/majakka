"""Access: whether Majakka's own login and sudo work on each host, its uptime and OS.

This is the last known state. It is stored, so a restart does not lose it, and an attempt
that could not tell (the host is out of reach, its host key is not trusted) does not replace
an earlier result: it is only added to it. A changed login starts over.

Every sign-in with a host's own login counts as a test. sudo is only tested on request, by
the regular refresh (see schedule.py), and when Majakka creates an administrator account: a
failed command says little about sudo. On Windows, "sudo" is whether the account is an
administrator. A test also reads the uptime, and the name and version of the OS.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shlex
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Literal

import asyncssh
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from majakka.core.bootstrap_scripts import WINDOWS_CHECK
from majakka.core.db import Database, HostAccessRecord
from majakka.core.host_keys import Endpoint, HostKeyChangedError, HostKeyError
from majakka.core.inventory import InventoryService
from majakka.core.logbook import ActivityLog
from majakka.core.models import Connection, Host
from majakka.core.transport import SUPPORTED, LoginRefusedError, Transport, TransportFactory
from majakka.log import get_logger

log = get_logger(__name__)

TIMEOUT = 20  # seconds per host, for signing in and for sudo
CONCURRENCY = 50
# Transport -> the command that prints the seconds since the host started, and then lines as
# in os-release. A line that is missing is not known.
READ_FACTS = {
    "ssh": "cat /proc/uptime /etc/os-release 2>/dev/null",
    "winrm": """\
$os = Get-CimInstance Win32_OperatingSystem
[int64]((Get-Date) - $os.LastBootUpTime).TotalSeconds
"CAPTION='$($os.Caption)'"
$v = Get-ItemProperty 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion'
"RELEASE='$(if ($v.DisplayVersion) { $v.DisplayVersion } else { $v.ReleaseId })'"
$t = Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\Tcpip\\Parameters'
"DOMAIN='$($t.Domain)'"
$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
"ACCOUNT='$(if ($me.Split('\\')[0] -ne $env:COMPUTERNAME) { $me })'"
""",
}
MAX_OS = 60  # characters


class AccessState(StrEnum):
    WORKING = "working"
    REFUSED = "refused"
    UNKNOWN = "unknown"  # not tested, or no test could tell
    NOT_APPLICABLE = "not_applicable"  # this type of host has no such thing


class AccessStatus(BaseModel):
    state: AccessState
    message: str
    checked_at: datetime | None = None
    # A later attempt that could not tell, so that the state above still stands.
    attempt: str = ""
    attempted_at: datetime | None = None


class HostAccess(BaseModel):
    login: AccessStatus
    sudo: AccessStatus


class Uptime(BaseModel):
    """How long a host had been running when it was last read."""

    seconds: int
    checked_at: datetime

    @property
    def since(self) -> datetime:
        return self.checked_at - timedelta(seconds=self.seconds)


class Known(BaseModel):
    """What is stored for a host."""

    connection: Connection  # what the results are about
    login: AccessStatus | None = None
    sudo: AccessStatus | None = None
    # The host presented another key than the trusted one, and none was accepted since.
    key_problem: AccessStatus | None = None
    uptime: Uptime | None = None
    os: str = ""  # such as "Ubuntu 24.04"
    os_edition: str = ""  # of Windows, such as "Pro": some have longer support
    os_type: str = ""  # that of the host when ``os`` was read, which decides how
    # Windows, if Majakka's account there is a domain account: its name as DOMAIN\\user, and the
    # DNS name of the machine's domain.
    domain_account: str = ""
    domain: str = ""


Check = Literal["login", "sudo"]


class AccessMonitor:
    def __init__(
        self,
        db: Database,
        inventory: InventoryService,
        transports: TransportFactory,
        activity: ActivityLog,
    ) -> None:
        self._db = db
        self._inventory = inventory
        self._transports = transports
        self._activity = activity
        self._known: dict[str, Known] = {}
        self._changes: dict[str, int] = {}  # host id -> how often its login changed
        self._limit = asyncio.Semaphore(CONCURRENCY)
        self._saving = asyncio.Lock()
        self._saves: set[asyncio.Task[None]] = set()

    async def load(self) -> None:
        async with self._db.session() as s:
            for rec in (await s.execute(select(HostAccessRecord))).scalars():
                try:
                    self._known[rec.host_id] = Known.model_validate(rec.known)
                except ValidationError:
                    log.warning("access.unreadable", host=rec.host_id)  # test it again

    async def stop(self) -> None:
        """Finish saving."""
        await asyncio.gather(*self._saves)

    # ------------------------------------------------------------------ queries
    def status(self, host: Host) -> AccessStatus:
        """Whether Majakka can sign in."""
        return self._status(host, "login")

    def sudo_status(self, host: Host) -> AccessStatus:
        """Whether the account can use sudo, or on Windows, is an administrator."""
        return self._status(host, "sudo")

    def host_key_status(self, host: Host, trusted: bool) -> AccessStatus:
        """``trusted``: there is a trusted key for the host's address."""
        transport = host.connection.transport
        if transport == "unknown":
            return _untested("The plugin for this OS type is not loaded.")
        if transport != "ssh":
            return AccessStatus(
                state=AccessState.NOT_APPLICABLE, message="Only SSH uses host keys."
            )
        if not trusted:
            return _untested("No host key is trusted yet.")
        known = self._known.get(host.id)
        if known and known.key_problem and known.connection == host.connection:
            return known.key_problem
        return AccessStatus(state=AccessState.WORKING, message="The host key is trusted.")

    def uptime(self, host: Host) -> Uptime | None:
        """As last read. None if that has not worked yet."""
        known = self._current(host)
        return known.uptime if known else None

    def os(self, host: Host) -> str:
        """The name and version as last read. Empty if that has not worked yet."""
        known = self._current(host)
        if known is None:
            return ""
        # Read as another type of host. From before that was kept, it was read the usual way.
        same = known.os_type == host.os_type or (not known.os_type and not self._read_os(host))
        return known.os if same else ""

    def os_edition(self, host: Host) -> str:
        known = self._current(host)
        return known.os_edition if known else ""

    def domain_account(self, host: Host) -> tuple[str, str]:
        """Its name and the domain of the host, if Majakka signs in with a domain account."""
        known = self._current(host)
        return (known.domain_account, known.domain) if known else ("", "")

    def _read_os(self, host: Host) -> str:
        """The command of the OS type for this, if it has one."""
        spec = self._inventory.os_types.get(host.os_type)
        return spec.read_os if spec else ""

    def _current(self, host: Host) -> Known | None:
        known = self._known.get(host.id)
        return known if known and known.connection == host.connection else None

    def _status(self, host: Host, check: Check) -> AccessStatus:
        transport = host.connection.transport
        if transport == "unknown":
            return _untested("The plugin for this OS type is not loaded.")
        if transport not in SUPPORTED:
            return AccessStatus(
                state=AccessState.NOT_APPLICABLE,
                message="This type of host does not use a service account.",
            )
        if self._inventory.needs_credentials(host):
            return _untested("There is no service account yet.")
        known = self._known.get(host.id)
        if known is None or known.connection != host.connection:
            return _untested("Not tested yet.")
        return (known.login if check == "login" else known.sudo) or _untested("Not tested yet.")

    # ------------------------------------------------------------------ results
    def observe(self, host: Host) -> Callable[[Exception | None], None]:
        """Call before signing in. Report the error to the result, or None if it worked."""
        before = self._changes.get(host.id, 0)

        def report(error: Exception | None) -> None:
            self._put(host, before, "login", _result(error))
            if error is None:
                self._set_key_problem(host, before, None)
            elif isinstance(error, HostKeyChangedError):
                problem = AccessStatus(
                    state=AccessState.REFUSED, message=str(error), checked_at=datetime.now(UTC)
                )
                self._set_key_problem(host, before, problem)

        return report

    def verified(self, host: Host, *, sudo: bool) -> None:
        """Majakka has just used the account of this host, and it worked."""
        before = self._changes.get(host.id, 0)
        self._put(host, before, "login", _result(None))
        if sudo:
            self._put(host, before, "sudo", _sudo_works(host))

    def _put(self, host: Host, before: int, check: Check, new: AccessStatus) -> None:
        if self._changes.get(host.id, 0) != before:
            return  # the login was changed meanwhile: this was about the old one
        known = self._known.get(host.id)
        if known is None or known.connection != host.connection:
            known = Known(connection=host.connection)
        old = known.login if check == "login" else known.sudo
        if new.state is AccessState.UNKNOWN and old and old.state is not AccessState.UNKNOWN:
            new = old.model_copy(update={"attempt": new.message, "attempted_at": new.checked_at})
        self._known[host.id] = known.model_copy(update={check: new})
        self._save(host.id)

    def _set_key_problem(self, host: Host, before: int, problem: AccessStatus | None) -> None:
        known = self._known.get(host.id)  # _put() has just made it
        if known and self._changes.get(host.id, 0) == before and known.key_problem != problem:
            self._known[host.id] = known.model_copy(update={"key_problem": problem})
            self._save(host.id)

    def _set_facts(self, host: Host, before: int, facts: dict[str, Uptime | str]) -> None:
        known = self._known.get(host.id)  # the sign-in has just made it
        if facts and known and self._changes.get(host.id, 0) == before:
            self._known[host.id] = known.model_copy(update=facts)
            self._save(host.id)

    def keys_changed(self, at: Endpoint) -> None:
        """Other keys are trusted for an address now, so an earlier problem is outdated."""
        for host_id, known in list(self._known.items()):
            c = known.connection
            if known.key_problem and (c.address.lower(), c.port or 22) == at:
                self._known[host_id] = known.model_copy(update={"key_problem": None})
                self._save(host_id)

    def forget(self, host_id: str) -> None:
        """The login changed, or the host is gone."""
        self._changes[host_id] = self._changes.get(host_id, 0) + 1
        self._known.pop(host_id, None)
        self._save(host_id)

    def password_changed(self, host_id: str) -> None:
        """The same account has another password. What else is known about the host stays."""
        self._changes[host_id] = self._changes.get(host_id, 0) + 1
        if known := self._known.get(host_id):
            self._known[host_id] = known.model_copy(update={"login": None, "sudo": None})
            self._save(host_id)

    def _save(self, host_id: str) -> None:
        # In the background: a sign-in must not wait for this, or fail because of it.
        task = asyncio.create_task(self._write(host_id))
        self._saves.add(task)
        task.add_done_callback(self._saves.discard)

    async def _write(self, host_id: str) -> None:
        try:
            async with self._saving, self._db.session() as s:
                known = self._known.get(host_id)  # as it is now: saves may be late
                if known is not None:
                    value = known.model_dump(mode="json")
                    await s.merge(HostAccessRecord(host_id=host_id, known=value))
                elif (rec := await s.get(HostAccessRecord, host_id)) is not None:
                    await s.delete(rec)
                await s.commit()
        except Exception as exc:  # noqa: BLE001 - it is still known until a restart
            log.error("access.not_saved", host=host_id, error=repr(exc))

    # ------------------------------------------------------------------ tests
    async def test_all(self) -> dict[str, HostAccess]:
        """Test every host that has a login, see test(). Returns what this test
        found by host id, which is not always the last known state."""
        hosts = [h for h in self._inventory.all() if self.can_test(h)]
        results = await asyncio.gather(*(self.test(h) for h in hosts))
        return {h.id: r for h, r in zip(hosts, results, strict=True)}

    def can_test(self, host: Host) -> bool:
        """Whether Majakka has a login for it."""
        known = host.connection.transport in SUPPORTED
        return known and not self._inventory.needs_credentials(host)

    async def read_facts(self, host: Host) -> None:
        """Read the uptime and OS now. Never raises: it is tried again with the next test."""
        async with self._limit:
            before = self._changes.get(host.id, 0)
            with contextlib.suppress(Exception):
                async with asyncio.timeout(TIMEOUT):
                    transport = await self._transports.open(host)
                try:
                    facts = await _read_facts(transport, host, self._read_os(host))
                    self._set_facts(host, before, facts)
                finally:
                    async with asyncio.timeout(TIMEOUT):
                        await transport.close()

    async def test(self, host: Host) -> HostAccess:
        """Sign in to one host, read its uptime and OS, and try sudo."""
        sudo = _untested("Majakka could not sign in.")
        async with self._limit:
            before = self._changes.get(host.id, 0)
            try:
                async with asyncio.timeout(TIMEOUT):
                    transport = await self._transports.open(host)
            except TimeoutError as exc:
                login = _result(exc)
                self._put(host, before, "login", login)
            except Exception as exc:  # noqa: BLE001 - open() has reported it
                login = _result(exc)
            else:
                login = _result(None)
                facts = await _read_facts(transport, host, self._read_os(host))
                self._set_facts(host, before, facts)
                sudo = await _try_sudo(transport, host)
                self._put(host, before, "sudo", sudo)
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(TIMEOUT):
                        await transport.close()
        ok = login.state is AccessState.WORKING
        detail = {"sudo": sudo.state.value} if ok else {"reason": login.message}
        await self._activity.record("host.test_access", host, success=ok, detail=detail)
        return HostAccess(login=login, sudo=sudo)


async def _read_facts(transport: Transport, host: Host, read_os: str) -> dict[str, Uptime | str]:
    """Fields of Known: those that could be read. ``read_os``: see OSTypeSpec."""
    try:
        async with asyncio.timeout(TIMEOUT):
            done = await transport.run(READ_FACTS[host.connection.transport], timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - says nothing about the access
        log.info("facts.not_read", host=host.id, error=type(exc).__name__)
        return {}
    facts: dict[str, Uptime | str] = {}
    if up := re.match(r"\s*(\d{1,10})(?:\.\d+)?\b", done.stdout):
        facts["uptime"] = Uptime(seconds=int(up[1]), checked_at=datetime.now(UTC))
    os = os_name(done.stdout)
    if host.connection.transport == "winrm" and up:
        found = _pairs(done.stdout)
        account = found.get("ACCOUNT", "")
        facts |= {"domain_account": account, "domain": found.get("DOMAIN", "") if account else ""}
    if read_os:
        try:
            async with asyncio.timeout(TIMEOUT):
                own = await transport.run(read_os, timeout=TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - what was read before stays
            log.info("os.not_read", host=host.id, error=type(exc).__name__)
            return facts
        os = os_name(own.stdout) or os
    if os:
        facts |= {"os": os, "os_type": host.os_type, "os_edition": os_edition(done.stdout)}
    return facts


def _pairs(text: str) -> dict[str, str]:
    """The lines as in os-release: NAME="value"."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        key, is_pair, value = line.strip().partition("=")
        if is_pair:
            try:
                found[key] = " ".join(shlex.split(value))
            except ValueError:  # quotes that do not match
                continue
    return found


def os_name(text: str) -> str:
    """A short name with the version, such as "Ubuntu 24.04", "Windows 11 26H2" or
    "Server 2025 24H2"."""
    found = _pairs(text)
    if caption := found.get("CAPTION"):
        # Without the edition.
        windows = re.search(r"Windows (Server )?\d[\d.]*( R2)?", caption)
        name = windows[0] if windows else caption
        name = name.replace("Windows Server", "Server")
        release = found.get("RELEASE", "")
    else:
        name = found.get("NAME", "").replace(" GNU/Linux", "")
        release = found.get("VERSION_ID", "")
    return f"{name} {release}".strip()[:MAX_OS] if name else ""


def os_edition(text: str) -> str:
    """Of Windows, such as "Pro" or "Enterprise LTSC". Empty for others."""
    found = re.search(r"Windows (?:Server )?\d[\d.]*(?: R2)?(.*)", _pairs(text).get("CAPTION", ""))
    return found[1].strip()[:MAX_OS] if found else ""


async def _try_sudo(transport: Transport, host: Host) -> AccessStatus:
    """Become root the way plugins do. On Windows, see if the account is an administrator."""
    windows = host.connection.transport == "winrm"
    command, expected = (WINDOWS_CHECK, "True") if windows else ("id -u", "0")
    try:
        async with asyncio.timeout(TIMEOUT):
            done = await transport.run(command, sudo=not windows, timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - says nothing about sudo
        return _result(exc)
    if done.ok and done.stdout.strip() == expected:
        return _sudo_works(host)
    if done.exit_status < 0:
        return _untested("The test was interrupted.", datetime.now(UTC))
    if windows:
        if not done.ok:
            return _untested("The test for administrator rights failed.", datetime.now(UTC))
        return AccessStatus(
            state=AccessState.REFUSED,
            message="The account is not an administrator.",
            checked_at=datetime.now(UTC),
        )
    lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
    reason = lines[-1][:300] if lines else "it did not give root access"
    return AccessStatus(
        state=AccessState.REFUSED,
        message=f"sudo does not work: {reason.rstrip('.')}.",
        checked_at=datetime.now(UTC),
    )


def _sudo_works(host: Host) -> AccessStatus:
    windows = host.connection.transport == "winrm"
    message = "The account is an administrator." if windows else "sudo works."
    return AccessStatus(state=AccessState.WORKING, message=message, checked_at=datetime.now(UTC))


def _untested(message: str, at: datetime | None = None) -> AccessStatus:
    return AccessStatus(state=AccessState.UNKNOWN, message=message, checked_at=at)


def _result(error: Exception | None) -> AccessStatus:
    state = AccessState.UNKNOWN
    if error is None:
        state, message = AccessState.WORKING, "Majakka can sign in."
    elif isinstance(error, LoginRefusedError):
        state, message = AccessState.REFUSED, str(error)
    elif isinstance(error, HostKeyError):
        message = str(error)
    elif isinstance(error, TimeoutError | asyncssh.TimeoutError):
        message = "The host did not answer in time."
    elif isinstance(error, OSError | asyncssh.Error):
        message = f"Could not connect: {str(error)[:300]}"
    else:
        # Not the text: a library could put a secret in it.
        message = f"Could not test: {type(error).__name__}"
    return AccessStatus(state=state, message=message, checked_at=datetime.now(UTC))
