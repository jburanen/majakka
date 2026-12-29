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


def _host(request: Request, host_id: str, plugin: str) -> Host:
    """``plugin``: whose page it was opened from, if any. Only those that use the host may."""
    rt = _rt(request)
    host = rt.inventory.get(host_id)
    if host is None:
        raise HTTPException(404, "host not found")
    if plugin and plugin not in rt.host_use.plugins_for(host):
        raise HTTPException(404, "the plugin is not set to use this host")
    return host


def _problem(rt: Runtime, host: Host) -> str:
    """Why it cannot be rebooted now, or ""."""
    if not rt.reboots.possible(host):
        return f"Majakka cannot sign in to {host.name} to reboot it."
    return rt.maintenance.reboot_refusal(host)


async def _drawer(request: Request, host: Host, plugin: str, status: int = 200) -> Response:
    rt = _rt(request)
    impact = await rt.impact.of(host)
    return await fragment(
        request,
        "host_reboot.html",
        status,
        host=host,
        plugin=plugin,
        problem=_problem(rt, host),
        impact=impact,
        jobs=await rt.jobs.active_on(host.id),
        is_own=rt.inventory.is_own,
        plugin_names={i: f.manifest.long_name for i, f in rt.plugins.found.items()},
    )


@router.get("/hosts/{host_id}/reboot", response_class=HTMLResponse)
async def reboot_drawer(request: Request, host_id: str, _: Writer, plugin: str = "") -> Response:
    host = _host(request, host_id, plugin)
    if not wanted(request):
        found = _rt(request).plugins.get(plugin) if plugin else None
        has_page = found is not None and found.manifest.sidebar
        return over(f"/plugins/{plugin}" if has_page else "/hosts", request)
    return await _drawer(request, host, plugin)


@router.post("/hosts/{host_id}/reboot")
async def reboot(request: Request, host_id: str, who: Writer, plugin: str = "") -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    host = _host(request, host_id, plugin)
    if _problem(rt, host):  # such as a window that closed while the drawer was open
        return await _drawer(request, host, plugin, 400)
    params = {"plugin": plugin} if plugin else {}
    await rt.jobs.submit(JobKind.HOST_REBOOT, [host.id], params, who.username)
    flash(request, f"Started a job to reboot {host.name}. See Jobs for its result.", "success")
    return await go(request, "/hosts")
