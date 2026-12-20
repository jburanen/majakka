"""Operations pages: the list of hosts, jobs and plugins."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from majakka.core.access import AccessState, AccessStatus
from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import ACTIVE, AvailablePanel
from majakka.core.db import JobRecord
from majakka.core.host_keys import KeySource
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


# ------------------------------------------------------------------ hosts
@router.get("/hosts", response_class=HTMLResponse)
async def hosts(request: Request, _: Reader) -> Response:
    rt = _rt(request)
    inventory = rt.inventory
    plugins = rt.plugins.host_users()
    found = sorted(inventory.all(), key=lambda t: t.name.lower())
    keys = await rt.host_keys.known_for(found)
    return await render(
        request,
        "hosts.html",
        hosts=found,
        is_own=inventory.is_own,
        os_label=inventory.os_types.label,
        needs_credentials=inventory.needs_credentials,
        ping_status=rt.pings.status,
        access_status=rt.access.status,
        sudo_status=rt.access.sudo_status,
        used_by=lambda t: [plugins[i] for i in rt.host_use.plugins_for(t)],
        host_key_status=lambda t: rt.access.host_key_status(
            t, trusted=keys[t.id][1] is not KeySource.NONE
        ),
    )


@router.post("/hosts/refresh")
async def refresh_hosts(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    inventory = _rt(request).inventory
    await inventory.refresh()
    await _rt(request).activity.record("inventory.refresh", detail={"hosts": len(inventory.all())})
    flash(request, f"Inventory refreshed: {len(inventory.all())} host(s).", "success")
    return RedirectResponse("/hosts", 303)


@router.post("/hosts/test-access")
async def test_access(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    found = (await _rt(request).access.test_all()).values()
    if found:
        logins, sudos = [r.login for r in found], [r.sudo for r in found]
        bad = any(s.state is AccessState.REFUSED for s in [*logins, *sudos])
        flash(
            request,
            f"Service accounts: {_counts(logins)}. sudo: {_counts(sudos)}.",
            "error" if bad else "info",
        )
    else:
        flash(request, "No host has a service account to test.", "info")
    return RedirectResponse("/hosts", 303)


def _counts(results: list[AccessStatus]) -> str:
    states = [r.state for r in results]
    return (
        f"{states.count(AccessState.WORKING)} working, "
        f"{states.count(AccessState.REFUSED)} refused, "
        f"{states.count(AccessState.UNKNOWN)} undetermined"
    )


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
        # Installed, but off or failed to load.
        not_loaded={i: f for i, f in manager.found.items() if i not in manager.plugins},
        disabled=manager.unwanted(),
        plugin_tag=rt.host_use.tag,
    )


@router.post("/plugins/{plugin_id}/enabled")
async def set_enabled(request: Request, plugin_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    found = rt.plugins.found.get(plugin_id)
    if found is None:
        raise HTTPException(404, "plugin not found")
    enabled = (await request.form()).get("enabled") == "yes"
    try:
        await rt.plugin_switch.set(plugin_id, enabled)
        state = "enabled" if enabled else "disabled"
        flash(request, f"{found.manifest.long_name} is {state}.", "success")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/plugins", 303)


@router.get("/plugins/{plugin_id}", response_class=HTMLResponse)
async def plugin_page(request: Request, plugin_id: str, principal: Reader) -> Response:
    """The plugin's own page, for the sidebar: all of its panels."""
    plugin = _rt(request).plugins.get(plugin_id)
    if plugin is None or not plugin.manifest.sidebar or not principal.can_read(plugin_id):
        raise HTTPException(404, "plugin not found, or it has no page")
    m = plugin.manifest
    return await render(
        request,
        "plugin_page.html",
        m=m,
        panels=[AvailablePanel(plugin_id, m.long_name, p) for p in m.panels],
    )


async def _settings_page(
    request: Request, plugin_id: str, tag: str | None = None, error: str = ""
) -> Response:
    rt = _rt(request)
    manifest = rt.plugins.host_users().get(plugin_id)
    if manifest is None:
        raise HTTPException(404, "plugin not found, or it has no settings")
    return await render(
        request,
        "plugin.html",
        status_code=400 if error else 200,
        m=manifest,
        tag=rt.host_use.tag(plugin_id) if tag is None else tag,
        hosts=sorted(rt.host_use.hosts_for(plugin_id), key=lambda t: t.name.lower()),
        errors=[error] if error else [],
    )


@router.get("/plugins/{plugin_id}/settings", response_class=HTMLResponse)
async def plugin_settings(request: Request, plugin_id: str, _: Writer) -> Response:
    return await _settings_page(request, plugin_id)


@router.post("/plugins/{plugin_id}/settings")
async def save_plugin_settings(request: Request, plugin_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    manifest = rt.plugins.host_users().get(plugin_id)
    if manifest is None:
        raise HTTPException(404, "plugin not found, or it has no settings")
    tag = str((await request.form()).get("tag", ""))
    try:
        await rt.host_use.save_tag(plugin_id, tag)
    except ValueError as exc:
        return await _settings_page(request, plugin_id, tag, str(exc))
    flash(request, f"Saved {manifest.long_name}.", "success")
    return RedirectResponse("/plugins", 303)
