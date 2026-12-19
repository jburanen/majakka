"""Operations pages: targets, jobs and plugins."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import ACTIVE
from majakka.core.db import JobRecord
from majakka.core.jobs import JobKind
from majakka.core.runtime import Runtime
from majakka.web import render
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]

JOB_LIST_LIMIT = 100


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def _recent_jobs(rt: Runtime, limit: int) -> list[JobRecord]:
    async with rt.db.session() as s:
        query = select(JobRecord).order_by(JobRecord.created_at.desc()).limit(limit)
        return list((await s.execute(query)).scalars())


# ------------------------------------------------------------------ targets
@router.get("/targets", response_class=HTMLResponse)
async def targets(request: Request, _: Reader) -> Response:
    rt = _rt(request)
    inventory = rt.inventory
    plugins = rt.plugins.target_users()
    found = sorted(inventory.all(), key=lambda t: t.name.lower())
    return await render(
        request,
        "targets.html",
        targets=found,
        is_own=inventory.is_own,
        kind_label=inventory.kinds.label,
        needs_credentials=inventory.needs_credentials,
        ping_status=rt.pings.status,
        used_by=lambda t: [plugins[i].name for i in rt.target_use.plugins_for(t)],
        host_keys=await rt.host_keys.known_for(found),
    )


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
    rt = _rt(request)
    manager = rt.plugins
    return await render(
        request,
        "plugins.html",
        plugins=manager.plugins,
        plugin_errors=manager.errors,
        target_tags=rt.target_use.tags,
    )


async def _plugin_page(
    request: Request, plugin_id: str, tags: str | None = None, error: str = ""
) -> Response:
    rt = _rt(request)
    manifest = rt.plugins.target_users().get(plugin_id)
    if manifest is None:
        raise HTTPException(404, "plugin not found, or it has no settings")
    return await render(
        request,
        "plugin.html",
        status_code=400 if error else 200,
        m=manifest,
        tags=", ".join(rt.target_use.tags(plugin_id)) if tags is None else tags,
        targets=sorted(rt.target_use.targets_for(plugin_id), key=lambda t: t.name.lower()),
        errors=[error] if error else [],
    )


@router.get("/plugins/{plugin_id}/settings", response_class=HTMLResponse)
async def plugin_settings(request: Request, plugin_id: str, _: Writer) -> Response:
    return await _plugin_page(request, plugin_id)


@router.post("/plugins/{plugin_id}/settings")
async def save_plugin_settings(request: Request, plugin_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    manifest = rt.plugins.target_users().get(plugin_id)
    if manifest is None:
        raise HTTPException(404, "plugin not found, or it has no settings")
    text = str((await request.form()).get("tags", ""))
    try:
        await rt.target_use.save_tags(plugin_id, [t for t in text.split(",") if t.strip()])
    except ValueError as exc:
        return await _plugin_page(request, plugin_id, text, str(exc))
    flash(request, f"Saved {manifest.name}.", "success")
    return RedirectResponse("/plugins", 303)
