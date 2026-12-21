"""Operations pages: the list of hosts, jobs and plugins."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select

from majakka.core.access import AccessState
from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import ACTIVE, HOSTS
from majakka.core.db import JobRecord
from majakka.core.host_keys import KeySource
from majakka.core.models import Host
from majakka.core.plugins import FieldType, PluginManifest, PluginTier
from majakka.core.runtime import Runtime
from majakka.core.schedule import MIN_MINUTES
from majakka.web import render
from majakka.web.dashboard_routes import layout_context
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]

JOB_LIST_LIMIT = 100
MAX_ABOUT = 253  # characters in the title of a page, from its address
NOT_APPLICABLE = AccessState.NOT_APPLICABLE


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def _recent_jobs(rt: Runtime, limit: int) -> list[JobRecord]:
    async with rt.db.session() as s:
        query = select(JobRecord).order_by(JobRecord.created_at.desc()).limit(limit)
        return list((await s.execute(query)).scalars())


# ------------------------------------------------------------------ hosts
@router.get("/hosts", response_class=HTMLResponse)
async def hosts(request: Request, principal: Reader) -> Response:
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
        has_sources=inventory.has_sources(),
        os_label=inventory.os_types.label,
        os_logo=inventory.os_logo,
        needs_credentials=inventory.needs_credentials,
        ping_status=rt.pings.status,
        access_status=rt.access.status,
        sudo_status=rt.access.sudo_status,
        uptime=rt.access.uptime,
        os_name=rt.access.os,
        can_test=rt.access.can_test,
        used_by=lambda t: [plugins[i] for i in rt.host_use.plugins_for(t)],
        host_key_status=lambda t: rt.access.host_key_status(
            t, trusted=keys[t.id][1] is not KeySource.NONE
        ),
        **await layout_context(request, principal, HOSTS, "/hosts"),
    )


@router.post("/hosts/refresh")
async def refresh_hosts(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    inventory = _rt(request).inventory
    await inventory.refresh()
    await _rt(request).activity.record("inventory.refresh", detail={"hosts": len(inventory.all())})
    flash(request, f"Inventory refreshed: {len(inventory.all())} host(s).", "success")
    return RedirectResponse("/hosts", 303)


@router.post("/hosts/{host_id}/test-access")
async def test_access(request: Request, host_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    host = rt.inventory.get(host_id)
    if host is None:
        raise HTTPException(404, "host not found")
    if not rt.access.can_test(host):
        flash(request, f"{host.name} has no service account to test.", "info")
        return RedirectResponse("/hosts", 303)
    found = await rt.access.test(host)
    parts = [found.login]
    if found.login.state is AccessState.WORKING and found.sudo.state is not NOT_APPLICABLE:
        parts.append(found.sudo)  # without a login, sudo was not tried
    states = {p.state for p in parts}
    bad = AccessState.REFUSED in states
    level = "error" if bad else "success" if states == {AccessState.WORKING} else "info"
    flash(request, f"{host.name}: {' '.join(p.message for p in parts)}", level)
    return RedirectResponse("/hosts", 303)


# ------------------------------------------------------------------ jobs
@router.get("/jobs", response_class=HTMLResponse)
async def jobs(request: Request, _: Reader) -> Response:
    rt = _rt(request)
    return await render(
        request,
        "jobs.html",
        jobs=await _recent_jobs(rt, JOB_LIST_LIMIT),
        names={h.id: h.name for h in rt.inventory.all()},
        limit=JOB_LIST_LIMIT,
    )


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
        # Those that are off or failed to load are last.
        rows=sorted(
            ((i, f, manager.plugins.get(i)) for i, f in manager.found.items()),
            key=lambda row: (row[2] is None, row[1].manifest.long_name.lower()),
        ),
        plugin_errors=manager.errors,
        disabled=manager.unwanted(),
        plugin_tag=rt.host_use.tag,
        in_sidebar=rt.plugin_switch.in_sidebar,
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


@router.post("/plugins/{plugin_id}/sidebar")
async def set_in_sidebar(request: Request, plugin_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    found = rt.plugins.found.get(plugin_id)
    if found is None:
        raise HTTPException(404, "plugin not found")
    shown = (await request.form()).get("shown") == "yes"
    try:
        await rt.plugin_switch.show(plugin_id, shown)
        state = "now in the sidebar" if shown else "no longer in the sidebar"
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
    return await _panels_page(request, principal, plugin.manifest)


async def _panels_page(
    request: Request, principal: Principal, m: PluginManifest, host: Host | None = None
) -> Response:
    """The panels of a plugin: those about a host, or else all others."""
    page, url = m.id, f"/plugins/{m.id}"
    if host:
        page, url = f"{page}/hosts", f"{url}/hosts/{quote(host.id, safe='')}"
    context = await layout_context(request, principal, page, url, host.id if host else "")
    if not context["available"]:
        raise HTTPException(404, "this plugin has no page for hosts")
    return await render(request, "plugin_page.html", m=m, host=host, **context)


@router.get("/plugins/{plugin_id}/hosts/{host_id}", response_class=HTMLResponse)
async def plugin_host_page(
    request: Request, plugin_id: str, host_id: str, principal: Reader
) -> Response:
    """What the plugin shows about one of its hosts: its panels with ``per_host``."""
    rt = _rt(request)
    plugin = rt.plugins.get(plugin_id)
    if plugin is None or not principal.can_read(plugin_id):
        raise HTTPException(404, "plugin not found")
    host = next((h for h in rt.host_use.hosts_for(plugin_id) if h.id == host_id), None)
    if host is None:
        raise HTTPException(404, "this plugin has no such host")
    return await _panels_page(request, principal, plugin.manifest, host)


@router.get("/plugins/{plugin_id}/pages/{page_id}", response_class=HTMLResponse)
async def plugin_extra_page(
    request: Request, plugin_id: str, page_id: str, principal: Reader
) -> Response:
    """One of ``PluginManifest.pages``. Its panels get what follows "?" in the address."""
    plugin = _rt(request).plugins.get(plugin_id)
    if plugin is None or not principal.can_read(plugin_id):
        raise HTTPException(404, "plugin not found")
    m = plugin.manifest
    page = next((p for p in m.pages if p.id == page_id), None)
    if page is None:
        raise HTTPException(404, "this plugin has no such page")
    key, query = f"{m.id}/pages/{page.id}", dict(request.query_params)
    context = await layout_context(request, principal, key, f"/plugins/{key}", query=query)
    about = query.get(page.about, "")[:MAX_ABOUT] if page.about else ""
    title = f"{page.title} {about}".strip()
    return await render(
        request, "plugin_page.html", m=m, host=None, page=page, page_title=title, **context
    )


async def _settings_page(
    request: Request,
    plugin_id: str,
    given: dict[str, str] | None = None,
    error: str = "",
    options: dict[str, str | bool] | None = None,
) -> Response:
    rt, given = _rt(request), given or {}
    found = rt.plugins.found.get(plugin_id)
    if found is None:
        raise HTTPException(404, "plugin not found")
    loaded = rt.plugins.plugins.get(plugin_id)
    return await render(
        request,
        "plugin.html",
        status_code=400 if error else 200,
        m=found.manifest,
        core=found.tier is PluginTier.CORE,
        loaded=loaded is not None,
        # What was entered, to correct it, or else what is saved.
        tag=given.get("tag", rt.host_use.tag(plugin_id)),
        refresh=given.get("refresh", rt.plugin_refresh.schedule(plugin_id)),
        options=rt.plugin_options.values(plugin_id) if options is None else options,
        next_refresh=rt.plugin_refresh.next_run(plugin_id),
        host_refresh=rt.system.host_refresh,
        time_zone=rt.system.time_zone,
        min_minutes=MIN_MINUTES,
        hosts=sorted(rt.host_use.hosts_for(plugin_id), key=lambda t: t.name.lower()),
        errors=[error] if error else [],
    )


@router.get("/plugins/{plugin_id}/settings", response_class=HTMLResponse)
async def plugin_settings(request: Request, plugin_id: str, principal: Reader) -> Response:
    """What the plugin is and does, and its settings. Every plugin has this page."""
    if not principal.can_read(plugin_id):
        raise HTTPException(404, "plugin not found")
    return await _settings_page(request, plugin_id)


@router.post("/plugins/{plugin_id}/settings")
async def save_plugin_settings(request: Request, plugin_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    loaded = rt.plugins.plugins.get(plugin_id)
    manifest = loaded.instance.manifest if loaded else None
    if manifest is None or not (manifest.uses_hosts or manifest.settings):
        raise HTTPException(404, "plugin not found, or it has no settings")
    form = await request.form()
    names = ("tag", "refresh") if manifest.uses_hosts else ()
    given = {k: str(form[k]) for k in names if k in form}
    options: dict[str, str | bool] | None = None
    if "options" in form:  # an unchecked box is not in the form, so this says that they are there
        options = {
            f.name: name in form if f.type is FieldType.BOOL else str(form.get(name, ""))
            for f in manifest.settings
            if (name := f"option-{f.name}")
        }
    try:
        if options is not None:
            rt.plugin_options.check(plugin_id, options)
        rt.plugin_refresh.check(given.get("refresh", ""))  # before anything is saved
        if "tag" in given:
            await rt.host_use.save_tag(plugin_id, given["tag"])
        if "refresh" in given and manifest.refresh:
            await rt.plugin_refresh.save(plugin_id, given["refresh"])
        if options is not None:
            await rt.plugin_options.save(plugin_id, options)
    except ValueError as exc:
        return await _settings_page(request, plugin_id, given, str(exc), options)
    flash(request, f"Saved {manifest.long_name}.", "success")
    return RedirectResponse("/plugins", 303)
