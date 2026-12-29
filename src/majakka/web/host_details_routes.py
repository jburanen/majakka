"""The Host details drawer, for Majakka's own pages and those of the plugins that use the host:
what is known about it, and for each plugin its panels and settings for this one host. What Majakka
itself keeps about a host, such as its address and login, is not changed here but in host_routes."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import HostPart, NotThere, PanelError
from majakka.core.host_keys import KeySource
from majakka.core.impact import WAIT
from majakka.core.links import Link
from majakka.core.models import Host
from majakka.core.plugins import DrawerContent
from majakka.core.runtime import Runtime
from majakka.web.drawers import fragment, over, wanted
from majakka.web.security import require_page

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


@dataclass(frozen=True)
class Shown:
    """The group of one plugin."""

    part: HostPart
    links: list[Link]
    settings: DrawerContent | None
    problem: str  # why there are no settings, if the plugin has some


async def _shown(rt: Runtime, part: HostPart, host: Host) -> Shown:
    links, settings, problem = await rt.dashboard.host_links(part.source, host.id), None, ""
    if part.settings:
        try:
            settings = await rt.dashboard.drawer(part.settings, {"host": host.id})
        except NotThere as exc:
            problem = str(exc)
        except PanelError as exc:
            problem = f"The settings could not be loaded: {exc}"
    return Shown(part, links, settings, problem)


@router.get("/hosts/{host_id}/details", response_class=HTMLResponse)
async def host_details(
    request: Request, host_id: str, principal: Reader, plugin: str = ""
) -> Response:
    """``plugin``: whose page it was opened from, if any. Its group is the first, and open."""
    rt = _rt(request)
    host = rt.inventory.get(host_id)
    if host is None:
        raise HTTPException(404, "host not found")
    if plugin:
        found = rt.plugins.get(plugin)
        if found is None or not principal.can_read(plugin):
            raise HTTPException(404, "plugin not found")
        if plugin not in rt.host_use.plugins_for(host):
            raise HTTPException(404, "the plugin is not set to use this host")
        if not wanted(request):
            return over(f"/plugins/{plugin}" if found.manifest.sidebar else "/hosts", request)
    elif not wanted(request):
        return over("/hosts", request)

    parts = rt.dashboard.host_parts(principal, host)
    parts.sort(key=lambda p: p.source != plugin)  # stable: the others stay sorted by name
    contains, places, shown, keys = await asyncio.gather(
        rt.impact.items(host),
        rt.impact.places_of(host, WAIT),
        asyncio.gather(*(_shown(rt, p, host) for p in parts)),
        rt.host_keys.known(host),
    )
    trusted = keys[1] is not KeySource.NONE
    context: dict[str, Any] = {
        "host": host,
        "asked": plugin,
        "parts_shown": shown,
        "can_save": any(s.settings and s.settings.save for s in shown),
        "contains": [k for k in contains if principal.can_read(k.plugin_id)],
        "places": [(p, k) for p, k in places if principal.can_read(k.plugin_id)],
        "plugin_names": {i: f.manifest.long_name for i, f in rt.plugins.found.items()},
        "os_logo": rt.inventory.os_logo(host.id),
        "status": rt.overall_status(host, trusted),
        "ping": rt.pings.status(host),
        "login": rt.access.status(host),
        "host_key": rt.access.host_key_status(host, trusted),
        "os": rt.access.os(host) or rt.inventory.os_types.label(host.os_type),
        "uptime": rt.access.uptime(host),
    }
    return await fragment(request, "host_details.html", **context)
