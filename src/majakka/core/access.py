"""Access: whether Majakka's own login and sudo work on each host.

This is the last known state. It is stored, so a restart does not lose it, and an attempt
that could not tell (the host is out of reach, its host key is not trusted) does not replace
an earlier result: it is only added to it. A changed login starts over.

Every sign-in with a host's own login counts as a test. sudo is only tested on request, and
when Majakka creates an administrator account: a failed command says little about sudo.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

import asyncssh
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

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


class Known(BaseModel):
    """What is stored for a host."""

    connection: Connection  # what the results are about
    login: AccessStatus | None = None
    sudo: AccessStatus | None = None
    # The host presented another key than the trusted one, and none was accepted since.
    key_problem: AccessStatus | None = None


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
        if host.connection.transport == "winrm":
            return AccessStatus(
                state=AccessState.NOT_APPLICABLE, message="Windows does not use sudo."
            )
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
            self._put(host, before, "sudo", _sudo_works())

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
        """Sign in to every host that has a login, and try sudo. Returns what this test
        found by host id, which is not always the last known state."""
        hosts = [h for h in self._inventory.all() if self.can_test(h)]
        results = await asyncio.gather(*(self.test(h) for h in hosts))
        return {h.id: r for h, r in zip(hosts, results, strict=True)}

    def can_test(self, host: Host) -> bool:
        """Whether Majakka has a login for it."""
        known = host.connection.transport in SUPPORTED
        return known and not self._inventory.needs_credentials(host)

    async def test(self, host: Host) -> HostAccess:
        """Sign in to one host, and try sudo."""
        uses_sudo = host.connection.transport == "ssh"
        sudo = _untested("Majakka could not sign in.") if uses_sudo else self.sudo_status(host)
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
                if uses_sudo:
                    sudo = await _try_sudo(transport)
                    self._put(host, before, "sudo", sudo)
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(TIMEOUT):
                        await transport.close()
        ok = login.state is AccessState.WORKING
        detail = {"sudo": sudo.state.value} if ok else {"reason": login.message}
        await self._activity.record("host.test_access", host, success=ok, detail=detail)
        return HostAccess(login=login, sudo=sudo)


async def _try_sudo(transport: Transport) -> AccessStatus:
    """Become root the way plugins do."""
    try:
        async with asyncio.timeout(TIMEOUT):
            done = await transport.run("id -u", sudo=True, timeout=TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - says nothing about sudo
        return _result(exc)
    if done.ok and done.stdout.strip() == "0":
        return _sudo_works()
    if done.exit_status < 0:
        return _untested("The test was interrupted.", datetime.now(UTC))
    lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
    reason = lines[-1][:300] if lines else "it did not give root access"
    return AccessStatus(
        state=AccessState.REFUSED,
        message=f"sudo does not work: {reason}",
        checked_at=datetime.now(UTC),
    )


def _sudo_works() -> AccessStatus:
    return AccessStatus(
        state=AccessState.WORKING, message="sudo works.", checked_at=datetime.now(UTC)
    )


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
