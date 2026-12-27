"""Sending the audit, activity and exception logs to a syslog server, as each entry is made.

Entries wait in memory while the server cannot be reached, and are sent in order once it can. If
too many wait, the oldest are dropped; they are still in Majakka's own logs. Nothing here ever
delays or fails what was logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import socket
from collections import deque
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any

from majakka.core.db import ActivityRecord, AuditRecord, Database, ExceptionRecord, LogRecord
from majakka.core.logbook import ActivityLog, AuditLog, ExceptionLog
from majakka.core.plugins.certificates import pem
from majakka.core.transport.https import tls_context
from majakka.core.transport.syslog import SyslogConnection, SyslogProtocol, format_message
from majakka.log import get_logger

log = get_logger(__name__)

SETTING = "syslog"
PROTOCOLS = {
    SyslogProtocol.UDP: "UDP",
    SyslogProtocol.TCP: "TCP",
    SyslogProtocol.TLS: "TLS (encrypted)",
}
DEFAULT_PORTS = {SyslogProtocol.UDP: 514, SyslogProtocol.TCP: 514, SyslogProtocol.TLS: 6514}
FACILITIES = {13: "log audit (13)", **{16 + n: f"local{n} ({16 + n})" for n in range(8)}}
DEFAULT_FACILITY = 16
MAX_CERTIFICATE = 20_000  # characters
MAX_WAITING = 10_000  # entries
RETRY_SECONDS = (1, 5, 15, 60)  # after each failure in a row; then the last one
CLOSE_SECONDS = 5  # to send what still waits when Majakka stops
# Bytes of JSON for the details of an entry. Datagrams over 2 KB may not arrive.
MAX_DETAIL = {SyslogProtocol.UDP: 700, SyslogProtocol.TCP: 6000, SyslogProtocol.TLS: 6000}
NOTICE, WARNING, INFO = 5, 4, 6
_HOST = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9._-]*[A-Za-z0-9_])?|[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*")


@dataclass(frozen=True)
class SyslogSettings:
    enabled: bool = False
    host: str = ""
    port: int = DEFAULT_PORTS[SyslogProtocol.TLS]
    protocol: SyslogProtocol = SyslogProtocol.TLS
    certificate: str = ""  # PEM: the server's own, or its authority's. Empty: the system's
    facility: int = DEFAULT_FACILITY
    audit: bool = True
    activity: bool = True
    exceptions: bool = True


def check(given: SyslogSettings) -> SyslogSettings:
    """As it is saved. Raises ValueError with a message for the user."""
    host = given.host.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if (host or given.enabled) and (len(host) > 253 or not _HOST.fullmatch(host)):
        raise ValueError("Enter the name or address of the syslog server, without a port.")
    if not 1 <= given.port <= 65535:
        raise ValueError("Enter a port from 1 to 65535.")
    if given.facility not in FACILITIES:
        raise ValueError("Choose a facility from the list.")
    if given.enabled and not (given.audit or given.activity or given.exceptions):
        raise ValueError("Choose at least one log to send.")
    if len(given.certificate) > MAX_CERTIFICATE:
        raise ValueError("The trusted certificate is too long.")
    try:
        certificate = pem(given.certificate) or ""
        if certificate:
            tls_context(certificate)
    except (OSError, ValueError) as exc:  # ssl.SSLError is an OSError
        raise ValueError(_BAD_CERTIFICATE) from exc
    return replace(given, host=host, certificate=certificate)


_BAD_CERTIFICATE = (
    "The trusted certificate is not a certificate in PEM: it starts with "
    "-----BEGIN CERTIFICATE-----."
)


@dataclass(frozen=True)
class SyslogStatus:
    waiting: int
    dropped: int  # since Majakka started
    sent_at: datetime | None  # the last one
    error: str  # why the last attempt failed, "" if it worked


class SyslogExport:
    def __init__(
        self, db: Database, audit: AuditLog, activity: ActivityLog, exceptions: ExceptionLog
    ) -> None:
        self._db = db
        self._audit = audit
        self.settings = SyslogSettings()
        self._waiting: deque[LogRecord] = deque()
        self._some = asyncio.Event()
        self._idle = asyncio.Event()  # nothing waits, or it cannot be sent now
        self._task: asyncio.Task[None] | None = None
        self._dropped = 0
        self._sent_at: datetime | None = None
        self._error = ""
        self._hostname = socket.gethostname()
        audit.on_entry = self.add
        activity.on_entry = self.add
        exceptions.on_entry = self.add

    async def load(self) -> None:
        saved = await self._db.get_setting(SETTING)
        if saved is None:
            return
        try:
            self.settings = check(
                SyslogSettings(**{**saved, "protocol": SyslogProtocol(saved["protocol"])})
            )
        except (KeyError, TypeError, ValueError):
            log.warning("settings.not_valid", setting=SETTING, using="off")

    @property
    def status(self) -> SyslogStatus:
        return SyslogStatus(len(self._waiting), self._dropped, self._sent_at, self._error)

    async def save(self, given: SyslogSettings) -> None:
        """Takes effect at once: what waits goes to the new server. Raises ValueError."""
        new, old = check(given), self.settings
        if new == old:
            return
        await self._db.set_setting(SETTING, asdict(new))
        if old.enabled and not new.enabled:
            # Before it is off, so that the server gets to know of it.
            await self._audit.record("settings.edit", "Syslog export", old=_said(old), new="off")
            await self.stop()
            self.settings = new
            return
        await self._halt()
        self.settings = new
        self._error = ""
        self.start()
        await self._audit.record("settings.edit", "Syslog export", old=_said(old), new=_said(new))

    async def test(self) -> None:
        """Send a message now, over a connection of its own. Raises ConnectionError, or
        ValueError, with a message for the user."""
        s = self.settings
        if not s.host:
            raise ValueError("Enter a syslog server and save first.")
        connection = self._connection()
        text = "Test message from the settings of Majakka"
        try:
            await connection.send(
                format_message(
                    facility=s.facility,
                    severity=NOTICE,
                    at=datetime.now(UTC),
                    hostname=self._hostname,
                    message_id="syslog.test",
                    data={"log": "test"},
                    text=text,
                )
            )
        finally:
            connection.close()

    # ------------------------------------------------------------------ sending
    def add(self, entry: LogRecord) -> None:
        """Called by the logs for each new entry."""
        s = self.settings
        if not s.enabled or not getattr(s, _log_of(entry)):
            return
        if len(self._waiting) >= MAX_WAITING:
            self._waiting.popleft()
            self._dropped += 1
        self._waiting.append(entry)
        self._some.set()
        self._idle.clear()

    def start(self) -> None:
        if self.settings.enabled and self._task is None:
            self._task = asyncio.create_task(self._send_all())

    async def stop(self) -> None:
        """Sends what waits first, if that is quick."""
        if self._task is not None and self._waiting and not self._error:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(CLOSE_SECONDS):
                    await self._idle.wait()
        await self._halt()
        self._waiting.clear()

    async def _halt(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def _connection(self) -> SyslogConnection:
        s = self.settings
        return SyslogConnection(s.host, s.port, s.protocol, s.certificate or None)

    async def _send_all(self) -> None:
        connection = self._connection()
        failures = 0
        try:
            while True:
                if not self._waiting:
                    self._some.clear()
                    self._idle.set()
                    await self._some.wait()
                entry = self._waiting[0]
                try:
                    await connection.send(self._format(entry))
                except Exception as exc:  # noqa: BLE001 - whatever it is, the next ones still go
                    if not self._error:  # once, not for each attempt
                        log.warning("syslog.not_sent", error=str(exc))
                    self._error = str(exc) or repr(exc)
                    self._idle.set()
                    await asyncio.sleep(RETRY_SECONDS[min(failures, len(RETRY_SECONDS) - 1)])
                    failures += 1
                    continue
                if self._error:
                    log.info("syslog.sending_again", waiting=len(self._waiting))
                self._error, failures = "", 0
                self._sent_at = datetime.now(UTC)
                # It may have been dropped in the meantime, if too many wait.
                if self._waiting and self._waiting[0] is entry:
                    self._waiting.popleft()
        finally:
            connection.close()

    def _format(self, entry: LogRecord) -> bytes:
        log_name = _log_of(entry)
        failed = entry.outcome != "success"
        data = {
            "log": log_name,
            "action": entry.action,
            "actor": entry.actor,
            "outcome": entry.outcome,
        }
        if entry.subject:
            data["subject"] = entry.subject
        if entry.client:
            data["client"] = entry.client
        if isinstance(entry, ActivityRecord | ExceptionRecord) and entry.host_id:
            data["host"] = entry.host_id
        if isinstance(entry, ActivityRecord) and entry.job_id:
            data["job"] = entry.job_id
        if entry.detail:
            data["detail"] = _detail(entry.detail, MAX_DETAIL[self.settings.protocol])
        about = f" {entry.subject}" if entry.subject else ""
        come_from = f" from {entry.client}" if entry.client else ""
        return format_message(
            facility=self.settings.facility,
            severity=WARNING if failed else INFO if log_name == "activity" else NOTICE,
            at=entry.at or datetime.now(UTC),
            hostname=self._hostname,
            message_id=entry.action,
            data=data,
            text=f"{entry.action}{about} by {entry.actor}{come_from}: {entry.outcome}",
        )


def _log_of(entry: LogRecord) -> str:
    """The name of its log, as in SyslogSettings."""
    if isinstance(entry, AuditRecord):
        return "audit"
    return "exceptions" if isinstance(entry, ExceptionRecord) else "activity"


def _detail(detail: dict[str, Any], longest: int) -> str:
    """As JSON. The longest values are left out until it fits, so that it stays JSON."""
    left = dict(detail)
    while len((text := json.dumps(left, ensure_ascii=False, default=str)).encode()) > longest:
        whole = {k: v for k, v in left.items() if v != "(too long)"}
        if not whole:
            return '{"truncated": true}'
        left[max(whole, key=lambda k: len(json.dumps(whole[k], default=str)))] = "(too long)"
    return text


def _said(s: SyslogSettings) -> str:
    """For the audit log."""
    if not s.enabled:
        return "off"
    logs = " and ".join(n for n in ("audit", "activity", "exceptions") if getattr(s, n))
    where = f"[{s.host}]" if ":" in s.host else s.host
    trusts = ", own certificate" if s.protocol is SyslogProtocol.TLS and s.certificate else ""
    facility = FACILITIES[s.facility]
    return f"{logs} log to {where}:{s.port} over {s.protocol.value}, {facility}{trusts}"
