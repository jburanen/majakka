"""The drawer to reboot a host, for Majakka's own pages and those of the plugins that use it."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.jobs import JobKind
from majakka.core.models import Host
from majakka.core.runtime import Runtime
from majakka.web.drawers import fragment, go, over, wanted
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Writer = Annotated[Principal, Depends(require_page(Role.OPERATOR))]


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def _host(request: Request, host_id: str, plugin: str) -> Host:
    """``plugin``: whose page it was opened from, if any. Only those that use the host may,
    or know it as one of their linked items, such as a virtual machine."""
    rt = _rt(request)
    host = rt.inventory.get(host_id)
    if host is None:
        raise HTTPException(404, "host not found")
    if plugin and not await rt.impact.knows(plugin, host):
        raise HTTPException(404, "the plugin is not set to use this host")
    return host


def _problem(rt: Runtime, host: Host, via: str = "") -> str:
    """Why it cannot be rebooted now, or "". ``via``: by this plugin, which needs no login."""
    if not via and not rt.reboots.possible(host):
        return f"Majakka cannot sign in to {host.name} to reboot it."
    return rt.maintenance.reboot_refusal(host)


async def _ways(rt: Runtime, host: Host, who: Principal) -> dict[str, str]:
    """The plugins that can reboot it from outside and that the user may use: their names, by id."""
    found = await rt.jobs.reboots_via(host)
    return {i: rt.plugins.found[i].manifest.long_name for i in found if who.can_write(i)}


async def _drawer(
    request: Request, host: Host, plugin: str, who: Principal, status: int = 200, problem: str = ""
) -> Response:
    rt = _rt(request)
    impact = await rt.impact.of(host)
    return await fragment(
        request,
        "host_reboot.html",
        status,
        host=host,
        plugin=plugin,
        problem=problem or _problem(rt, host),
        possible=not _problem(rt, host),
        ways=await _ways(rt, host, who),
        ways_open=not rt.maintenance.reboot_refusal(host),
        impact=impact,
        jobs=await rt.jobs.active_on(host.id),
        plugin_names={i: f.manifest.long_name for i, f in rt.plugins.found.items()},
    )


@router.get("/hosts/{host_id}/reboot", response_class=HTMLResponse)
async def reboot_drawer(request: Request, host_id: str, who: Writer, plugin: str = "") -> Response:
    host = await _host(request, host_id, plugin)
    if not wanted(request):
        found = _rt(request).plugins.get(plugin) if plugin else None
        has_page = found is not None and found.manifest.sidebar
        return over(f"/plugins/{plugin}" if has_page else "/hosts", request)
    return await _drawer(request, host, plugin, who)


@router.post("/hosts/{host_id}/reboot")
async def reboot(request: Request, host_id: str, who: Writer, plugin: str = "") -> Response:
    await verify_csrf(request)
    via = str((await request.form()).get("via", ""))
    rt = _rt(request)
    host = await _host(request, host_id, plugin)
    ways = await _ways(rt, host, who) if via else {}
    problem = _problem(rt, host, via)  # such as a window that closed while the drawer was open
    if via and via not in ways:
        problem = "The plugin cannot reboot this host now."
    if problem:
        return await _drawer(request, host, plugin, who, 400, problem)
    params = {k: v for k, v in (("plugin", plugin), ("via", via)) if v}
    await rt.jobs.submit(JobKind.HOST_REBOOT, [host.id], params, who.username)
    by = f" via {ways[via]}" if via else ""
    flash(request, f"Started a job to reboot {host.name}{by}. See Jobs for its result.", "success")
    return await go(request, "/hosts")
