"""The logs.

- **Audit log**: changes to Majakka itself, and sign-ins.
- **Activity log**: what Majakka and its plugins did to hosts.
- **Exception log**: issues on hosts that someone accepted as they are, such as a backup that
  was missed, and those that they no longer accept.

Every entry is named ``<area>.<action>``: short, lower case, and the action is a
verb. Plugin actions use the names from the plugin's manifest, such as ``apt.check``.
Whether it worked is in ``outcome``, not in the name.

Services record their own actions, so a change is logged however it was made
(web page, API, scheduler). The signed-in user and client address come from the
request context, which the web layer sets. Details never hold secret values.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, CursorResult, delete, func, or_, select

from majakka.core.db import ActivityRecord, AuditRecord, Database, ExceptionRecord, LogRecord
from majakka.core.models import Host
from majakka.log import get_logger

log = get_logger(__name__)

DEFAULT_RETENTION_DAYS = 90
EXCEPTION_RETENTION_DAYS = 365  # longer: they explain why something is not reported
MAX_RETENTION_DAYS = 3650
PURGE_INTERVAL = 6 * 3600

# What each entry means. A new core action needs a line here.
AUDIT_ACTIONS = {
    "auth.login": "Sign-in",
    "auth.logout": "Sign-out",
    "host.add": "Add a host",
    "host.edit": "Change a host",
    "host.delete": "Delete a host",
    "hostkey.trust": "Accept an SSH host key",
    "hostkey.import": "Import an SSH host key",
    "hostkey.delete": "Delete an SSH host key",
    "workflow.add": "Add a workflow",
    "workflow.edit": "Change a workflow",
    "workflow.delete": "Delete a workflow",
    "dashboard.edit": "Change the panels on their dashboard or a page",
    "sidebar.edit": "Change their sidebar",
    "account.edit": "Change their own profile or picture",
    "account.forget": "Delete what Majakka keeps about them",
    "user.add": "Add a local account",
    "user.edit": "Change a local account",
    "user.delete": "Delete a local account",
    "provider.add": "Add a login method",
    "provider.edit": "Change a login method",
    "provider.delete": "Delete a login method",
    "settings.edit": "Change a setting",
    "plugin.import": "Import a plugin, or another version of one",
    "plugin.remove": "Remove an imported plugin",
    "icon.add": "Add an SVG icon of their own",
    "icon.remove": "Delete an SVG icon, wherever it is used",
    "setup.finish": "Finish first-run setup",
    "notify.add": "Add a notification rule",
    "notify.edit": "Change a notification rule",
    "notify.delete": "Delete a notification rule",
    "notify.subscribe": "Add or change a notification rule of their own",
    "notify.unsubscribe": "Delete a notification rule of their own",
    "notify.test": "Send a test notification",
}
ACTIVITY_ACTIONS = {
    "job.start": "Start a job",
    "job.finish": "Finish a job",  # only in entries from before 0.1.11
    "workflow.run": "Start a workflow",
    "patch.check": "Check for updates",  # only if no plugin could: else <plugin>.check
    "patch.apply": "Apply updates",
    "host.create_account": "Create a service account",
    "host.reboot": "Reboot a host",
    "host.test_access": "Refresh a host: access, uptime and OS version",
    "hostkey.scan": "Fetch the SSH host key",
    "inventory.refresh": "Refresh the inventory",
}
# After the short name of the plugin whose issue it is, as in "restic.accept".
EXCEPTION_ACTIONS = {
    "accept": "Accept an issue as it is",
    "withdraw": "Stop accepting an issue",
}
# The part before the dot. Plugins cannot use these as their short name.
CORE_AREAS = frozenset(a.split(".")[0] for a in (*AUDIT_ACTIONS, *ACTIVITY_ACTIONS))

SYSTEM = "system"  # the actor of what no user asked for
_actor: ContextVar[str] = ContextVar("log_actor", default=SYSTEM)
_client: ContextVar[str | None] = ContextVar("log_client", default=None)


def begin_request(client: str | None) -> None:
    _actor.set("anonymous")
    _client.set(client)


def set_actor(username: str) -> None:
    _actor.set(username)


@contextlib.contextmanager
def acting_as(username: str) -> Iterator[None]:
    """Background tasks that are started in it keep the name."""
    token = _actor.set(username)
    try:
        yield
    finally:
        _actor.reset(token)


def current_actor() -> str:
    """The user of the request this runs in or was started by, or "system"."""
    return _actor.get()


def current_client() -> str | None:
    """The network address of the request this runs in, if any."""
    return _client.get()


@dataclass(frozen=True)
class LogStats:
    entries: int
    oldest: datetime | None
    size: int  # bytes on disk: the table and its indexes
    size_exact: bool  # False: this SQLite build cannot measure, so it is estimated
    database_size: int


async def table_size(db: Database, model: Any) -> tuple[int, bool]:
    """Bytes on disk of the table of ``model`` and its indexes, and whether that is exact."""
    table = model.__tablename__  # of a model of Majakka, never user input
    if db.engine.dialect.name == "postgresql":
        return await db.scalar_int(f"SELECT pg_total_relation_size('{table}')"), True
    try:
        return (
            await db.scalar_int(
                "SELECT sum(pgsize) FROM dbstat WHERE aggregate = TRUE AND name IN "  # noqa: S608
                f"(SELECT name FROM sqlite_master WHERE tbl_name = '{table}')"
            ),
            True,
        )
    except Exception:  # noqa: BLE001 - SQLite built without dbstat (Windows)
        columns = " + ".join(f"coalesce(length({c.name}), 0)" for c in model.__table__.columns)
        # 50: roughly what SQLite adds per row for headers and the index.
        return await db.scalar_int(f"SELECT sum({columns} + 50) FROM {table}"), False  # noqa: S608


class Logbook[R: LogRecord]:
    """What the logs have in common: reading, retention and size."""

    default_days = DEFAULT_RETENTION_DAYS

    def __init__(self, db: Database, model: type[R], title: str) -> None:
        self._db = db
        self._model = model
        self._table = model.__tablename__
        self._title = title
        self._task: asyncio.Task[None] | None = None
        # Told of each entry, also if it could not be saved. See syslog.py.
        self.on_entry: Callable[[LogRecord], None] = lambda entry: None

    async def _add(self, entry: R) -> None:
        """Call it after the change is committed. A failure here is logged, not
        raised: the change has already happened."""
        entry.at = datetime.now(UTC)
        try:
            async with self._db.session() as s:
                s.add(entry)
                await s.commit()
        except Exception as exc:  # noqa: BLE001
            log.error(f"{self._table}.write_failed", action=entry.action, error=repr(exc))
        self.on_entry(entry)

    def _searched(self) -> list[Any]:
        return [self._model.actor, self._model.action, self._model.subject, self._model.client]

    async def entries(
        self,
        *,
        limit: int = 100,
        before: int | None = None,
        area: str = "",
        search: str = "",
        where: ColumnElement[bool] | None = None,
    ) -> list[R]:
        """Newest first. ``before`` pages by entry id; ``area`` is the part of the
        action before the dot."""
        m = self._model
        query = select(m).order_by(m.id.desc()).limit(limit)
        if before is not None:
            query = query.where(m.id < before)
        if area:
            query = query.where(m.action.startswith(f"{area}.", autoescape=True))
        if search:
            query = query.where(
                or_(*(c.icontains(search, autoescape=True) for c in self._searched()))
            )
        if where is not None:
            query = query.where(where)
        async with self._db.session() as s:
            return list((await s.execute(query)).scalars())

    async def areas(self) -> list[str]:
        """The areas that have entries now."""
        async with self._db.session() as s:
            found = (await s.execute(select(self._model.action).distinct())).scalars()
            return sorted({a.split(".")[0] for a in found}, key=str.lower)

    # ------------------------------------------------------------------ size
    async def stats(self) -> LogStats:
        async with self._db.session() as s:
            query = select(func.count(self._model.id), func.min(self._model.at))
            count, oldest = (await s.execute(query)).one()
        size, exact = await self._size()
        return LogStats(count, oldest, size, exact, await self._db.size())

    async def _size(self) -> tuple[int, bool]:
        return await table_size(self._db, self._model)

    # ------------------------------------------------------------------ retention
    @property
    def _retention_key(self) -> str:
        return f"{self._table}_retention_days"

    async def retention_days(self) -> int:
        """0 = keep forever."""
        return int(await self._db.get_setting(self._retention_key, self.default_days))

    async def _record_setting(self, subject: str, **detail: Any) -> None:
        raise NotImplementedError

    def check_days(self, days: int) -> None:
        """Raises ValueError with a message for the user."""
        if not 0 <= days <= MAX_RETENTION_DAYS:
            raise ValueError(
                f"{self._title}: enter a number of days from 0 to {MAX_RETENTION_DAYS}."
            )

    async def set_retention_days(self, days: int) -> int:
        """Save the limit and apply it at once. Returns how many entries it deleted."""
        self.check_days(days)
        old = await self.retention_days()
        await self._db.set_setting(self._retention_key, days)
        deleted = await self.purge()
        if days != old:
            await self._record_setting(
                f"{self._title} retention (days)", old=old, new=days, entries_deleted=deleted
            )
        return deleted

    async def purge(self) -> int:
        """Delete entries past the retention limit."""
        days = await self.retention_days()
        if not days:
            return 0
        cutoff = datetime.now(UTC) - timedelta(days=days)
        async with self._db.session() as s:
            result = await s.execute(delete(self._model).where(self._model.at < cutoff))
            await s.commit()
        deleted = result.rowcount if isinstance(result, CursorResult) else 0
        if deleted:
            log.info(f"{self._table}.purged", entries=deleted, older_than_days=days)
        return deleted

    async def _purge_regularly(self) -> None:
        while True:
            try:
                await self.purge()
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.error(f"{self._table}.purge_failed", error=repr(exc))
            await asyncio.sleep(PURGE_INTERVAL)

    def start(self) -> None:
        self._task = asyncio.create_task(self._purge_regularly())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


def _common(action: str, subject: str | None, actor: str | None, success: bool) -> dict[str, Any]:
    return {
        "actor": (actor or _actor.get())[:128],
        "action": action,
        "subject": subject[:128] if subject else None,
        "client": (_client.get() or "")[:64] or None,
        "outcome": "success" if success else "failure",
    }


class AuditLog(Logbook[AuditRecord]):
    """Changes to Majakka's configuration, and sign-ins."""

    def __init__(self, db: Database) -> None:
        super().__init__(db, AuditRecord, "Audit log")
        # Told of each entry, after it is kept: (action, subject, success). See notifications.py.
        self.observers: list[Callable[[str, str | None, bool], Awaitable[None]]] = []

    async def record(
        self,
        action: str,
        subject: str | None = None,
        *,
        actor: str | None = None,
        success: bool = True,
        **detail: Any,
    ) -> None:
        await self._add(AuditRecord(**_common(action, subject, actor, success), detail=detail))
        for observer in self.observers:
            try:
                await observer(action, subject, success)
            except Exception as exc:  # noqa: BLE001 - the entry is kept: that is what counts
                log.error("audit.observer_failed", action=action, error=repr(exc))

    async def _record_setting(self, subject: str, **detail: Any) -> None:
        await self.record("settings.edit", subject, **detail)


class ActivityLog(Logbook[ActivityRecord]):
    """Actions on hosts, and the jobs and workflows they belong to."""

    def __init__(self, db: Database, audit: AuditLog) -> None:
        super().__init__(db, ActivityRecord, "Activity log")
        self._audit = audit

    async def record(
        self,
        action: str,
        host: Host | None = None,
        *,
        subject: str | None = None,
        job: str | None = None,
        actor: str | None = None,
        success: bool = True,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """``subject`` is for what is not a host: it has the host's name otherwise."""
        common = _common(action, host.name if host else subject, actor, success)
        await self._add(
            ActivityRecord(
                **common, host_id=host.id if host else None, job_id=job, detail=detail or {}
            )
        )

    def _searched(self) -> list[Any]:
        return [*super()._searched(), ActivityRecord.host_id]

    async def _record_setting(self, subject: str, **detail: Any) -> None:
        # A setting of Majakka, so it belongs in the other log.
        await self._audit.record("settings.edit", subject, **detail)


class ExceptionLog(Logbook[ExceptionRecord]):
    """Issues on hosts that someone accepted. The plugin that found them keeps which ones."""

    default_days = EXCEPTION_RETENTION_DAYS

    def __init__(self, db: Database, audit: AuditLog) -> None:
        super().__init__(db, ExceptionRecord, "Exception log")
        self._audit = audit

    async def record(
        self, area: str, host: Host, issue: str, *, accepted: bool = True, reason: str = ""
    ) -> None:
        """``area``: the short name of the plugin."""
        action = f"{area}.{'accept' if accepted else 'withdraw'}"
        detail = {"issue": issue[:1000]} | ({"reason": reason[:1000]} if reason else {})
        common = _common(action, host.name, None, True)
        await self._add(ExceptionRecord(**common, host_id=host.id, detail=detail))

    def _searched(self) -> list[Any]:
        return [*super()._searched(), ExceptionRecord.host_id]

    async def _record_setting(self, subject: str, **detail: Any) -> None:
        await self._audit.record("settings.edit", subject, **detail)
