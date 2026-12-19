"""Operations pages: dashboard, targets, jobs and plugins."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select

from majakka.core.auth.models import Principal, Role
from majakka.core.db import JobRecord
from majakka.core.jobs import JobKind, JobStatus
from majakka.core.runtime import Runtime
from majakka.web import render
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]

ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)
UNSUCCESSFUL = (JobStatus.FAILED, JobStatus.PARTIAL)
JOB_LIST_LIMIT = 100


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def _recent_jobs(rt: Runtime, limit: int) -> list[JobRecord]:
    async with rt.db.session() as s:
        query = select(JobRecord).order_by(JobRecord.created_at.desc()).limit(limit)
        return list((await s.execute(query)).scalars())


async def _count_jobs(rt: Runtime, *where: Any) -> int:
    async with rt.db.session() as s:
        query = select(func.count()).select_from(JobRecord).where(*where)
        return int((await s.execute(query)).scalar_one())


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, _: Reader) -> Response:
    rt = _rt(request)
    day_ago = datetime.now(UTC) - timedelta(hours=24)
    return await render(
        request,
        "index.html",
        targets=rt.inventory.all(),
        plugins=rt.plugins.plugins,
        plugin_errors=rt.plugins.errors,
        jobs=await _recent_jobs(rt, 8),
        active_jobs=await _count_jobs(rt, JobRecord.status.in_(ACTIVE)),
        failed_jobs=await _count_jobs(
            rt, JobRecord.status.in_(UNSUCCESSFUL), JobRecord.created_at >= day_ago
        ),
    )


# ------------------------------------------------------------------ targets
@router.get("/targets", response_class=HTMLResponse)
async def targets(request: Request, _: Reader) -> Response:
    found = sorted(_rt(request).inventory.all(), key=lambda t: t.name.lower())
    return await render(request, "targets.html", targets=found)


@router.post("/targets/refresh")
async def refresh_targets(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    inventory = _rt(request).inventory
    await inventory.refresh()
    await _rt(request).audit.record("inventory.refreshed", targets=len(inventory.all()))
    flash(request, f"Inventory refreshed: {len(inventory.all())} target(s).", "success")
    return RedirectResponse("/targets", 303)


@router.post("/targets/check")
async def check_targets(request: Request, principal: Writer) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    form = await request.form()
    ids = [str(i) for i in form.getlist("target") if rt.inventory.get(str(i))]
    # Never submit an empty list: the job engine reads "no ids" as "every target".
    if not ids:
        flash(request, "Select at least one target to check.", "error")
        return RedirectResponse("/targets", 303)
    job_id = await rt.jobs.submit(JobKind.PATCH_CHECK, ids, {}, principal.username)
    return RedirectResponse(f"/jobs/{job_id}", 303)


# ------------------------------------------------------------------ jobs
@router.get("/jobs", response_class=HTMLResponse)
async def jobs(request: Request, _: Reader) -> Response:
    recent = await _recent_jobs(_rt(request), JOB_LIST_LIMIT)
    return await render(request, "jobs.html", jobs=recent, limit=JOB_LIST_LIMIT)


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
async def job_detail(request: Request, job_id: str, _: Reader) -> Response:
    rt = _rt(request)
    async with rt.db.session() as s:
        job = await s.get(JobRecord, job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    return await render(
        request,
        "job.html",
        job=job,
        active=job.status in ACTIVE,
        names={t.id: t.name for t in rt.inventory.all()},
    )


# ------------------------------------------------------------------ plugins
@router.get("/plugins", response_class=HTMLResponse)
async def plugins(request: Request, _: Reader) -> Response:
    manager = _rt(request).plugins
    return await render(
        request, "plugins.html", plugins=manager.plugins, plugin_errors=manager.errors
    )
