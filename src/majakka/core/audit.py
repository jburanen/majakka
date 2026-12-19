"""Audit log: who changed what, when and from where.

Services record their own actions, so a change is logged however it was made
(web page, API, scheduler). The signed-in user and client address come from the
request context, which the web layer sets. Details never hold secret values.
"""

from __future__ import annotations

import asyncio
import contextlib
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import CursorResult, delete, func, or_, select

from majakka.core.db import AuditRecord, Database
from majakka.log import get_logger

log = get_logger(__name__)

RETENTION_KEY = "audit_retention_days"
DEFAULT_RETENTION_DAYS = 90
MAX_RETENTION_DAYS = 3650
PURGE_INTERVAL = 6 * 3600

_actor: ContextVar[str] = ContextVar("audit_actor", default="system")
_client: ContextVar[str | None] = ContextVar("audit_client", default=None)


def begin_request(client: str | None) -> None:
    _actor.set("anonymous")
    _client.set(client)


def set_actor(username: str) -> None:
    _actor.set(username)


@dataclass(frozen=True)
class AuditStats:
    entries: int
    oldest: datetime | None
    size: int  # bytes on disk: the table and its indexes
    size_exact: bool  # False: this SQLite build cannot measure, so it is estimated
    database_size: int


class AuditLog:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._task: asyncio.Task[None] | None = None

    async def record(
        self,
        action: str,
        subject: str | None = None,
        *,
        actor: str | None = None,
        success: bool = True,
        **detail: Any,
    ) -> None:
        """Add an entry. Call it after the change is committed. A failure here is
        logged, not raised: the change has already happened."""
        entry = AuditRecord(
            actor=(actor or _actor.get())[:128],
            action=action,
            subject=subject[:128] if subject else None,
            client=(_client.get() or "")[:64] or None,
            outcome="success" if success else "failure",
            detail=detail,
        )
        try:
            async with self._db.session() as s:
                s.add(entry)
                await s.commit()
        except Exception as exc:  # noqa: BLE001
            log.error("audit.write_failed", action=action, error=repr(exc))

    async def entries(
        self,
        *,
        limit: int = 100,
        before: int | None = None,
        category: str = "",
        search: str = "",
    ) -> list[AuditRecord]:
        """Newest first. ``before`` pages by entry id; ``category`` is the part
        of the action before the dot."""
        query = select(AuditRecord).order_by(AuditRecord.id.desc()).limit(limit)
        if before is not None:
            query = query.where(AuditRecord.id < before)
        if category:
            query = query.where(AuditRecord.action.startswith(f"{category}.", autoescape=True))
        if search:
            columns = (AuditRecord.actor, AuditRecord.subject, AuditRecord.client)
            query = query.where(or_(*(c.icontains(search, autoescape=True) for c in columns)))
        async with self._db.session() as s:
            return list((await s.execute(query)).scalars())

    # ------------------------------------------------------------------ size
    async def stats(self) -> AuditStats:
        async with self._db.session() as s:
            count, oldest = (
                await s.execute(select(func.count(AuditRecord.id), func.min(AuditRecord.at)))
            ).one()
        size, exact = await self._size()
        return AuditStats(count, oldest, size, exact, await self._db.size())

    async def _size(self) -> tuple[int, bool]:
        if self._db.engine.dialect.name == "postgresql":
            return await self._db.scalar_int("SELECT pg_total_relation_size('audit')"), True
        try:
            return await self._db.scalar_int(
                "SELECT sum(pgsize) FROM dbstat WHERE aggregate = TRUE AND name IN "
                "(SELECT name FROM sqlite_master WHERE tbl_name = 'audit')"
            ), True
        except Exception:  # noqa: BLE001 - SQLite built without dbstat (Windows)
            columns = " + ".join(
                f"coalesce(length({c.name}), 0)" for c in AuditRecord.__table__.columns
            )
            # 50: roughly what SQLite adds per row for headers and the index.
            return await self._db.scalar_int(f"SELECT sum({columns} + 50) FROM audit"), False  # noqa: S608

    # ------------------------------------------------------------------ retention
    async def retention_days(self) -> int:
        """0 = keep forever."""
        return int(await self._db.get_setting(RETENTION_KEY, DEFAULT_RETENTION_DAYS))

    async def set_retention_days(self, days: int) -> int:
        """Save the limit and apply it at once. Returns how many entries it deleted."""
        if not 0 <= days <= MAX_RETENTION_DAYS:
            raise ValueError(f"Enter a number of days from 0 to {MAX_RETENTION_DAYS}.")
        old = await self.retention_days()
        await self._db.set_setting(RETENTION_KEY, days)
        deleted = await self.purge()
        if days != old:
            await self.record(
                "settings.changed",
                "Audit log retention (days)",
                old=old,
                new=days,
                entries_deleted=deleted,
            )
        return deleted

    async def purge(self) -> int:
        """Delete entries past the retention limit."""
        days = await self.retention_days()
        if not days:
            return 0
        cutoff = datetime.now(UTC) - timedelta(days=days)
        async with self._db.session() as s:
            result = await s.execute(delete(AuditRecord).where(AuditRecord.at < cutoff))
            await s.commit()
        deleted = result.rowcount if isinstance(result, CursorResult) else 0
        if deleted:
            log.info("audit.purged", entries=deleted, older_than_days=days)
        return deleted

    async def _purge_regularly(self) -> None:
        while True:
            try:
                await self.purge()
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.error("audit.purge_failed", error=repr(exc))
            await asyncio.sleep(PURGE_INTERVAL)

    def start(self) -> None:
        self._task = asyncio.create_task(self._purge_regularly())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
