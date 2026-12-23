"""Icons of users' own: pasting or uploading an SVG, and serving it. See core/my_icons.py."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile  # what request.form() gives, not FastAPI's

from majakka.core.auth.models import Principal, Role
from majakka.core.links import MY_ICONS, link_icon
from majakka.core.my_icons import MAX_SIZE
from majakka.core.runtime import Runtime
from majakka.web.security import require_page, verify_csrf

router = APIRouter(include_in_schema=False)
# Read-only users can add one too, for the links on their own dashboard. Icons are only added,
# never changed, so that changes nothing that others see.
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
# Shown in <img> and CSS masks, where an SVG runs nothing. Opened on its own, it runs nothing
# either, nor loads anything.
SVG_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=31536000, immutable",  # the address has its version
}


@router.post(MY_ICONS)
async def add_icon(request: Request, principal: Reader) -> JSONResponse:
    """``svg``: the text of a pasted SVG, or ``file``: an uploaded one. ``name``: what to
    call it, if not the name of the file. Answers the tag to enter, and how to draw it."""
    await verify_csrf(request)
    rt: Runtime = request.app.state.runtime
    form = await request.form(max_part_size=MAX_SIZE * 4)
    upload, svg = form.get("file"), form.get("svg")
    name = str(form.get("name") or "")
    if isinstance(upload, UploadFile):
        data = await upload.read(MAX_SIZE * 4 + 1)
        try:
            svg = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(400, "That file is not an SVG.") from exc
        name = name or upload.filename or ""
    if not isinstance(svg, str):
        raise HTTPException(400, "Paste or upload an SVG.")
    try:
        tag = await rt.my_icons.add(svg, name or _title(svg), principal.username)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    icon = link_icon(tag)
    assert icon is not None
    return JSONResponse({"tag": tag, "url": icon.url, "mono": icon.mono})


@router.get(MY_ICONS + "/{name}.svg")
async def icon(request: Request, name: str, principal: Reader) -> Response:
    rt: Runtime = request.app.state.runtime
    found = rt.my_icons.get(name)
    if found is None:
        raise HTTPException(404, "There is no such icon.")
    return Response(found.svg, media_type="image/svg+xml", headers=SVG_HEADERS)


def _title(svg: str) -> str:
    """The text of its <title>, to name a pasted icon by."""
    start = svg.find("<title")
    if start < 0:
        return ""
    start = svg.find(">", start) + 1
    end = svg.find("</title>", start)
    return svg[start:end] if 0 < start < end else ""
