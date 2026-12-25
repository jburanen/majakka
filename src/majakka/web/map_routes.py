"""The Map page, the places of the hosts for its panel (also on the dashboard), and what a
location typed in the host form is, for its hint and small map."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.geodata import locate
from majakka.core.host_map import host_map
from majakka.core.location import MAX_LOCATION, read_location
from majakka.core.runtime import Runtime
from majakka.web import render
from majakka.web.security import require_page

router = APIRouter(include_in_schema=False)
# Always in the corner of a map, as the sources ask: it cannot be changed.
ATTRIBUTION = {
    "tiles": '© <a href="https://www.openstreetmap.org/copyright" target="_blank" '
    'rel="noopener noreferrer">OpenStreetMap</a> contributors',
    "outlines": 'Made with <a href="https://www.naturalearthdata.com/" target="_blank" '
    'rel="noopener noreferrer">Natural Earth</a>',
}
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _tiles(rt: Runtime) -> dict[str, str]:
    """What maps show below the hosts, see SystemSettings.map_style."""
    system = rt.system
    style = system.map_style
    return {"style": style, "tiles": system.map_tiles, "attribution": ATTRIBUTION[style]}


@router.get("/map", response_class=HTMLResponse)
async def map_page(request: Request, _: Reader) -> Response:
    """Only the map, as large as the window."""
    return await render(request, "map.html")


@router.get("/map/places")
async def map_places(request: Request, principal: Reader) -> Response:
    """The places of the hosts, for map.js. A host links to its page for those who can edit."""
    rt = _rt(request)
    found = host_map(rt.inventory.all())
    writer = principal.can_write()

    def host(h: Any) -> dict[str, Any]:
        own = writer and rt.inventory.is_own(h.id)
        return {
            "name": h.name,
            "href": f"/hosts/{h.id}/edit" if own else "",
            "ping": h.facts.get("ping") or "",
        }

    places = [
        {
            "lat": p.latitude,
            "lon": p.longitude,
            "label": p.label,
            "status": p.status,
            "hosts": [host(h) for h in p.hosts],
        }
        for p in found.places
    ]
    return JSONResponse(_tiles(rt) | {"places": places, "unplaced": len(found.unplaced)})


@router.get("/map/locate")
async def map_locate(request: Request, _: Reader, text: str = "") -> Response:
    """What a location is, and where, as the host form shows it while it is typed."""
    place = read_location(text[:MAX_LOCATION])
    point = locate(place)
    answer: dict[str, Any] = {"kind": place.kind.value if place else "", "label": ""}
    if place:
        answer["label"] = place.label
    if point:
        answer |= {"lat": point.latitude, "lon": point.longitude, "name": point.name}
        answer |= _tiles(_rt(request))
    return JSONResponse(answer)
