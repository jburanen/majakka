"""Operations pages: the list of hosts, jobs and plugins."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import FormData

from majakka.core.access import AccessState
from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import ACTIVE, HOSTS, JOB_RANGE, JOB_RANGES, JOBS
from majakka.core.db import JobRecord, TableColumnsRecord
from majakka.core.host_keys import KeySource
from majakka.core.links import icon_sources
from majakka.core.models import Host
from majakka.core.plugin_size import plugin_sizes
from majakka.core.plugins import (
    CAPABILITIES,
    DATA_POINTS,
    DataPoint,
    FieldType,
    InputField,
    PluginManifest,
    PluginTier,
    host_href,
)
from majakka.core.runtime import Runtime
from majakka.core.schedule import MIN_MINUTES
from majakka.core.transport.certificate import fetch_certificate
from majakka.web import render
from majakka.web.dashboard_routes import job_range_of, layout_context
from majakka.web.drawers import PARAM
from majakka.web.nav import Crumb
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Operator = Annotated[Principal, Depends(require_page(Role.OPERATOR))]
Admin = Annotated[Principal, Depends(require_page(Role.ADMINISTRATOR))]

MAX_ABOUT = 253  # characters in the title of a page, from its address
NOT_APPLICABLE = AccessState.NOT_APPLICABLE


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


# ------------------------------------------------------------------ hosts
@router.get("/hosts", response_class=HTMLResponse)
async def hosts(request: Request, principal: Reader) -> Response:
    rt = _rt(request)
    inventory = rt.inventory
    plugins = rt.plugins.host_users()
    async with rt.db.session() as s:
        saved = await s.get(TableColumnsRecord, (principal.key, "hosts"))
    favorites = frozenset(saved.favorites if saved else [])
    # The user's favorites first, by name too. majakka.js keeps them first in any sort.
    found = sorted(inventory.all(), key=lambda t: (t.id not in favorites, t.name.lower()))
    keys = await rt.host_keys.known_for(found)
    data_points = rt.host_data.in_use(plugins)
    if not any(DataPoint.BACKUPS in rt.host_data.values(h) for h in found):
        data_points.discard(DataPoint.BACKUPS)  # no column while no host uses such a plugin
    return await render(
        request,
        "hosts.html",
        hosts=found,
        favorites=favorites,
        is_own=inventory.is_own,
        own_tags=sorted(
            {g for h in found if inventory.is_own(h.id) for g in h.tags}, key=str.lower
        ),
        any_own=any(inventory.is_own(h.id) for h in found),
        has_sources=inventory.has_sources(),
        os_label=inventory.os_types.label,
        os_logo=inventory.os_logo,
        needs_credentials=inventory.needs_credentials,
        ping_status=rt.pings.status,
        access_status=rt.access.status,
        sudo_status=rt.access.sudo_status,
        uptime=rt.access.uptime,
        os_name=rt.access.os,
        os_upgrade=lambda host: rt.os_releases.upgrade(rt.access.os(host)),
        os_ends_soon=lambda host: rt.os_releases.ends_soon(
            rt.access.os(host), rt.access.os_edition(host)
        ),
        overall=lambda host: rt.overall_status(host, keys[host.id][1] is not KeySource.NONE),
        can_test=rt.access.can_test,
        can_reboot=rt.reboots.possible,
        used_by=lambda t: [plugins[i] for i in rt.host_use.plugins_for(t)],
        data_points=data_points,
        data=rt.host_data.reports,
        manifests=plugins,
        host_key_status=lambda t: rt.access.host_key_status(
            t, trusted=keys[t.id][1] is not KeySource.NONE
        ),
        **await layout_context(request, principal, HOSTS, "/hosts"),
    )


@router.post("/hosts/refresh")
async def refresh_hosts(request: Request, _: Operator) -> Response:
    await verify_csrf(request)
    inventory = _rt(request).inventory
    await inventory.refresh()
    await _rt(request).activity.record("inventory.refresh", detail={"hosts": len(inventory.all())})
    flash(request, f"Inventory refreshed: {len(inventory.all())} host(s).", "success")
    return RedirectResponse("/hosts", 303)


@router.post("/hosts/{host_id}/test-access")
async def test_access(request: Request, host_id: str, _: Operator) -> Response:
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
async def jobs(request: Request, principal: Reader) -> Response:
    """The time of the jobs that the table, the rings and the job widgets count is each user's
    own, and stays: see save_job_range(). One in the address is chosen, and kept, too."""
    chosen = request.query_params.get("range", "")
    if chosen in JOB_RANGES:
        await _rt(request).system.save_preference(principal.key, JOB_RANGE, chosen)
    else:
        chosen = await job_range_of(request, principal)
    context = await layout_context(request, principal, JOBS, "/jobs", query={"range": chosen})
    return await render(request, "jobs.html", **context)


@router.post("/jobs/range")
async def save_job_range(request: Request, principal: Reader) -> Response:
    """Keep the time a user chose on the Jobs page: dashboard.js sends it. For them only, so
    read-only users can too."""
    await verify_csrf(request)
    chosen = str((await request.form()).get("range", ""))
    if chosen not in JOB_RANGES:
        raise HTTPException(400, "no such time")
    await _rt(request).system.save_preference(principal.key, JOB_RANGE, chosen)
    return Response(status_code=204)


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
        sizes=await plugin_sizes(rt.db, manager),
        disabled=manager.unwanted(),
        meanings=CAPABILITIES,
        plugin_tag=rt.host_use.tag,
        in_sidebar=rt.plugin_switch.in_sidebar,
        origin=rt.plugin_import.origin,
        update=rt.plugin_updates.update,
        followed=rt.plugin_updates.followed(),
        is_imported=manager.is_imported,
    )


@router.post("/plugins/{plugin_id}/enabled")
async def set_enabled(request: Request, plugin_id: str, _: Admin) -> Response:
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
async def set_in_sidebar(request: Request, plugin_id: str, _: Admin) -> Response:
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
    if host and not context["available"]:  # all that it has is in the drawer
        return RedirectResponse(host_href(m.id, host.id), 303)
    return await render(request, "plugin_page.html", m=m, host=host, **context)


@router.get("/plugins/{plugin_id}/hosts/{host_id}", response_class=HTMLResponse)
async def plugin_host_page(
    request: Request, plugin_id: str, host_id: str, principal: Reader
) -> Response:
    """What the plugin shows about one of its hosts: its panels with ``per_host``. Its settings
    for the host are in the Host details drawer."""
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
    key = f"{m.id}/pages/{page.id}"
    query = {k: v for k, v in request.query_params.items() if k != PARAM}  # not about the page
    context = await layout_context(request, principal, key, f"/plugins/{key}", query=query)
    about = query.get(page.about, "")[:MAX_ABOUT] if page.about else ""
    return await render(
        request, "plugin_page.html", m=m, host=None, page=page, about=about, **context
    )


def _plugin_page(request: Request, plugin_id: str) -> Crumb | None:
    """The page of the plugin, if the user came to its settings from there. If not, they came from
    the list of plugins."""
    loaded = _rt(request).plugins.plugins.get(plugin_id)
    address = f"/plugins/{plugin_id}"
    if not loaded or request.query_params.get("from") != address:
        return None
    m = loaded.instance.manifest
    return Crumb(m.long_name, address) if m.sidebar else None


async def _settings_page(
    request: Request,
    principal: Principal,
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
    # Category -> group -> its settings. A setting without a group is in one named as its category.
    categories: dict[str, dict[str, list[InputField]]] = {}
    for f in found.manifest.settings if loaded else ():
        category = f.category or "General"
        categories.setdefault(category, {}).setdefault(f.group or category, []).append(f)
    return await render(
        request,
        "plugin.html",
        status_code=400 if error else 200,
        m=found.manifest,
        can_edit=principal.can_administer(plugin_id),
        back=_plugin_page(request, plugin_id),
        categories=list(categories.items()),
        icon_name=given.get("icon", rt.plugin_icons.name(plugin_id)),
        sources=icon_sources(),
        core=found.tier is PluginTier.CORE,
        loaded=loaded is not None,
        # What was entered, to correct it, or else what is saved.
        tag=given.get("tag", rt.host_use.tag(plugin_id)),
        refresh=given.get("refresh", rt.plugin_refresh.schedule(plugin_id)),
        options=rt.plugin_options.values(plugin_id) if options is None else options,
        secrets_set=rt.plugin_options.secrets_set(plugin_id) if loaded else set(),
        next_refresh=rt.plugin_refresh.next_run(plugin_id),
        host_refresh=rt.system.host_refresh,
        time_zone=rt.system.time_zone,
        min_minutes=MIN_MINUTES,
        hosts=sorted(rt.host_use.hosts_for(plugin_id), key=lambda t: t.name.lower()),
        data=rt.host_data.of_plugin(plugin_id, rt.host_use.hosts_for(plugin_id)),
        all_hosts={h.id: h.name for h in sorted(rt.inventory.all(), key=lambda h: h.name.lower())},
        meanings=DATA_POINTS,
        data_used=rt.host_data.used(plugin_id),
        errors=[error] if error else [],
    )


@router.get("/plugins/{plugin_id}/settings", response_class=HTMLResponse)
async def plugin_settings(request: Request, plugin_id: str, principal: Reader) -> Response:
    """What the plugin is and does, and its settings. Every plugin has this page."""
    if not principal.can_read(plugin_id):
        raise HTTPException(404, "plugin not found")
    return await _settings_page(request, principal, plugin_id)


def _options(form: FormData, manifest: PluginManifest) -> dict[str, str | bool]:
    """The settings in the form, without the secrets."""
    return {
        f.name: name in form if f.type is FieldType.BOOL else str(form.get(name, ""))
        for f in manifest.settings
        if (name := f"option-{f.name}") and not f.is_secret
    }


@router.post("/plugins/{plugin_id}/settings/certificate/{field}")
async def fetch_plugin_certificate(
    request: Request, plugin_id: str, field: str, _: Admin
) -> dict[str, Any]:
    """The certificate that the server in the form shows now. It is not saved: the administrator
    compares its fingerprint, and saves the form."""
    await verify_csrf(request)
    rt = _rt(request)
    loaded = rt.plugins.plugins.get(plugin_id)
    settings = loaded.instance.manifest.settings if loaded else []
    if loaded is None or not any(f.name == field and f.fetch_certificate for f in settings):
        raise HTTPException(404, "no such setting")
    given = _options(await request.form(), loaded.instance.manifest)
    try:
        # What is in the field now may be the reason to fetch another one.
        values = rt.plugin_options.check(plugin_id, {**given, field: ""})
        source = await loaded.instance.certificate_source(field, values)
        found = await fetch_certificate(source.host, source.port, starttls=source.starttls)
    except (ValueError, ConnectionError) as exc:
        return {"ok": False, "message": str(exc)}
    same = "".join(str(given[field]).split()) == "".join(found.pem.split())
    return {"ok": True, "same": same, **asdict(found)}


@router.post("/plugins/{plugin_id}/settings")
async def save_plugin_settings(request: Request, plugin_id: str, principal: Admin) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    found = rt.plugins.found.get(plugin_id)
    if found is None:
        raise HTTPException(404, "plugin not found")
    manifest, loaded = found.manifest, plugin_id in rt.plugins.plugins
    form = await request.form()
    names = ["icon"]
    if loaded:
        names += ["tag"] * manifest.uses_hosts + ["refresh"] * (manifest.refresh is not None)
    given = {k: str(form[k]) for k in names if k in form}
    options: dict[str, str | bool] | None = None
    secrets: dict[str, str] = {}
    cleared: list[str] = []
    if (
        loaded and "options" in form
    ):  # an unchecked box is not in the form, so this says that they are there
        options = _options(form, manifest)
        # Never shown again: empty keeps what is saved, and "clear" removes it.
        secrets = {
            f.name: str(form.get(f"option-{f.name}", ""))
            for f in manifest.settings
            if f.is_secret and str(form.get(f"option-{f.name}", "")).strip()
        }
        cleared = [f.name for f in manifest.settings if f.is_secret and f"clear-{f.name}" in form]
    try:
        rt.plugin_icons.check(given.get("icon", ""))
        if options is not None:
            rt.plugin_options.check(plugin_id, options)
            for name, value in secrets.items():
                rt.plugin_options.check_secret(plugin_id, name, value)
        rt.plugin_refresh.check(given.get("refresh", ""))  # before anything is saved
        if "tag" in given:
            await rt.host_use.save_tag(plugin_id, given["tag"])
        if "refresh" in given and manifest.refresh:
            await rt.plugin_refresh.save(plugin_id, given["refresh"])
        if options is not None:
            await rt.plugin_options.save(plugin_id, options)
            for name in cleared:
                if name not in secrets:
                    await rt.plugin_options.clear_secret(plugin_id, name)
            for name, value in secrets.items():
                await rt.plugin_options.save_secret(plugin_id, name, value)
        if "icon" in given:
            await rt.plugin_icons.save(plugin_id, given["icon"])
        if "data" in form and manifest.enriches:  # an unchecked box is not in the form
            chosen = {p for p in manifest.enriches if f"data-{p.value}" in form}
            await rt.host_data.save_used(plugin_id, "data-all" in form, chosen)
    except ValueError as exc:
        return await _settings_page(request, principal, plugin_id, given, str(exc), options)
    flash(request, f"Saved {manifest.long_name}.", "success")
    back = _plugin_page(request, plugin_id)
    return RedirectResponse(back.href if back else "/plugins", 303)
