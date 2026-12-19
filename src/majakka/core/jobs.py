"""Job engine: runs operations (check, patch, health) against sets of targets
with bounded concurrency, records results, and emits events.

Initial implementation runs jobs in-process with asyncio. The interface is
kept narrow so a separate worker container / queue can replace it later.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from majakka.core.audit import AuditLog
from majakka.core.db import Database, JobRecord
from majakka.core.events import EventBus
from majakka.core.inventory import InventoryService
from majakka.core.models import Event, PatchOptions, Target
from majakka.core.plugins.capabilities import Capability, PatchProvider
from majakka.core.plugins.manager import PluginManager
from majakka.core.target_use import TargetUse
from majakka.log import get_logger

log = get_logger(__name__)

NO_PROVIDER = (
    "No patch plugin is set to use this target and supports it. Choose one under Used by on the "
    "target, or give the target one of the plugin's tags."
)


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


class JobKind(StrEnum):
    PATCH_CHECK = "patch.check"
    PATCH_APPLY = "patch.apply"


class JobEngine:
    def __init__(
        self,
        db: Database,
        events: EventBus,
        inventory: InventoryService,
        plugins: PluginManager,
        target_use: TargetUse,
        audit: AuditLog,
        max_concurrency: int = 5,
    ) -> None:
        self._db = db
        self._events = events
        self._inventory = inventory
        self._plugins = plugins
        self._target_use = target_use
        self._audit = audit
        self._sem = asyncio.Semaphore(max_concurrency)
        self._tasks: set[asyncio.Task[None]] = set()

    async def submit(
        self, kind: JobKind, target_ids: list[str], params: dict[str, Any], actor: str
    ) -> str:
        job_id = str(uuid.uuid4())
        async with self._db.session() as s:
            s.add(
                JobRecord(
                    id=job_id,
                    kind=kind,
                    status=JobStatus.QUEUED,
                    requested_by=actor,
                    params={"targets": target_ids, **params},
                )
            )
            await s.commit()
        await self._audit.record(
            "job.submitted", kind, actor=actor, job=job_id, targets=target_ids, **params
        )
        # The task inherits the audit context: its entries name the same user.
        task = asyncio.create_task(self._run(job_id, kind, target_ids, params))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job_id

    async def _provider_for(self, target: Target) -> PatchProvider | None:
        chosen = self._target_use.plugins_for(target)
        for p in self._plugins.with_capability(Capability.PATCH_PROVIDER):
            chosen_here = p.manifest.id in chosen
            assert isinstance(p, PatchProvider)
            if chosen_here and await p.supports(target):
                return p
        return None

    async def _one(self, kind: JobKind, target: Target, params: dict[str, Any]) -> dict[str, Any]:
        async with self._sem:
            provider = await self._provider_for(target)
            if provider is None:
                return {"ok": False, "error": NO_PROVIDER}
            try:
                if kind is JobKind.PATCH_CHECK:
                    updates = await provider.check(target)
                    return {"ok": True, "pending": [u.model_dump() for u in updates]}
                result = await provider.apply(target, PatchOptions(**params))
                return {"ok": result.success, "result": result.model_dump()}
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": repr(exc)}

    async def _run(
        self, job_id: str, kind: JobKind, target_ids: list[str], params: dict[str, Any]
    ) -> None:
        await self._update(job_id, status=JobStatus.RUNNING, started_at=datetime.now(UTC))
        targets = self._inventory.select(ids=target_ids)
        outcomes = await asyncio.gather(*(self._one(kind, t, params) for t in targets))
        results = {t.id: o for t, o in zip(targets, outcomes, strict=True)}
        missing = set(target_ids) - set(results)
        for m in missing:
            results[m] = {"ok": False, "error": "target not in inventory"}
        oks = [r["ok"] for r in results.values()]
        status = (
            JobStatus.SUCCEEDED
            if all(oks)
            else JobStatus.FAILED
            if not any(oks)
            else JobStatus.PARTIAL
        )
        await self._update(job_id, status=status, results=results, finished_at=datetime.now(UTC))
        await self._audit.record(
            "job.finished", kind, success=status is JobStatus.SUCCEEDED, job=job_id, status=status
        )
        await self._events.publish(
            Event(type=f"job.{status}", source="core", data={"job_id": job_id, "kind": kind})
        )
        log.info("job.finished", job=job_id, kind=kind, status=status)

    async def _update(self, job_id: str, **fields: Any) -> None:
        async with self._db.session() as s:
            rec = await s.get(JobRecord, job_id)
            if rec is None:
                return
            for k, v in fields.items():
                setattr(rec, k, v)
            await s.commit()
