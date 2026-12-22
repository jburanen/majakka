"""How long finished jobs are kept, as the audit and activity logs have their own limits.

Jobs are operational state: their outcome and output. Those that are queued or running are
never deleted, however old they are.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

from sqlalchemy import CursorResult, delete, func, select

from majakka.core.db import Database, JobRecord
from majakka.core.jobs import JobStatus
from majakka.core.logbook import MAX_RETENTION_DAYS, PURGE_INTERVAL, AuditLog, LogStats, table_size
from majakka.log import get_logger

log = get_logger(__name__)

RETENTION_KEY = "jobs_retention_days"
DEFAULT_JOB_DAYS = 0  # forever: nothing was ever deleted before this setting
ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)


class JobRetention:
    title = "Jobs"

    def __init__(self, db: Database, audit: AuditLog) -> None:
        self._db = db
        self._audit = audit
        self._task: asyncio.Task[None] | None = None

    async def retention_days(self) -> int:
        """0 = keep forever."""
        return int(await self._db.get_setting(RETENTION_KEY, DEFAULT_JOB_DAYS))

    def check_days(self, days: int) -> None:
        """Raises ValueError with a message for the user."""
        if not 0 <= days <= MAX_RETENTION_DAYS:
            raise ValueError(f"Jobs: enter a number of days from 0 to {MAX_RETENTION_DAYS}.")

    async def set_retention_days(self, days: int) -> int:
        """Save the limit and apply it at once. Returns how many jobs it deleted."""
        self.check_days(days)
        old = await self.retention_days()
        await self._db.set_setting(RETENTION_KEY, days)
        deleted = await self.purge()
        if days != old:
            await self._audit.record(
                "settings.edit", "Jobs retention (days)", old=old, new=days, jobs_deleted=deleted
            )
        return deleted

    async def purge(self) -> int:
        """Delete the finished jobs that were created before the limit."""
        days = await self.retention_days()
        if not days:
            return 0
        cutoff = datetime.now(UTC) - timedelta(days=days)
        async with self._db.session() as s:
            result = await s.execute(
                delete(JobRecord).where(
                    JobRecord.created_at < cutoff, JobRecord.status.not_in(ACTIVE)
                )
            )
            await s.commit()
        deleted = result.rowcount if isinstance(result, CursorResult) else 0
        if deleted:
            log.info("jobs.purged", jobs=deleted, older_than_days=days)
        return deleted

    async def stats(self) -> LogStats:
        async with self._db.session() as s:
            query = select(func.count(JobRecord.id), func.min(JobRecord.created_at))
            count, oldest = (await s.execute(query)).one()
        size, exact = await table_size(self._db, JobRecord)
        return LogStats(count, oldest, size, exact, await self._db.size())

    async def _purge_regularly(self) -> None:
        while True:
            try:
                await self.purge()
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.error("jobs.purge_failed", error=repr(exc))
            await asyncio.sleep(PURGE_INTERVAL)

    def start(self) -> None:
        self._task = asyncio.create_task(self._purge_regularly())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
