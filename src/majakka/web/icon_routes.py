"""Icons of users' own: pasting or uploading an SVG, and serving it. See core/my_icons.py."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile  # what request.form() gives, not FastAPI's

from majakka.core.auth.models import Principal, Role
from majakka.core.links import MY_ICONS, link_icon
from majakka.core.my_icons import MAX_SIZE, is_png, png_svg
from majakka.core.runtime import Runtime
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
# Read-only users can add one too, for the links on their own dashboard. Icons are only added,
# never changed, so that changes nothing that others see.
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Admin = Annotated[Principal, Depends(require_page(Role.ADMINISTRATOR))]
PAGE = "/settings/general"
# Shown in <img> and CSS masks, where an SVG runs nothing. Opened on its own, it runs nothing
# either, nor loads anything: only the pictures in it, such as the PNG of one that was uploaded
# as PNG, from data: addresses, which are part of the file.
SVG_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox"
    ),
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=31536000, immutable",  # the address has its version
}


@router.post(MY_ICONS)
async def add_icon(request: Request, principal: Reader) -> JSONResponse:
    """``svg``: the text of a pasted SVG, or ``file``: an uploaded one. ``name``: what to
    call it, if not the name of the file. Answers the tag to enter, and how to draw it."""
    await verify_csrf(request)
    try:
        tag = await _add(request, principal)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    icon = link_icon(tag)
    assert icon is not None
    return JSONResponse({"tag": tag, "url": icon.url, "mono": icon.mono})


async def _add(request: Request, principal: Principal) -> str:
    """Add the SVG that the form pastes, or the SVG or PNG that it uploads. Raises ValueError
    with a message."""
    rt: Runtime = request.app.state.runtime
    form = await request.form(max_part_size=MAX_SIZE * 4)
    upload, svg = form.get("file"), str(form.get("svg") or "")
    name = str(form.get("name") or "").strip()
    if isinstance(upload, UploadFile) and upload.filename:
        data = await upload.read(MAX_SIZE * 4 + 1)
        if is_png(data):
            svg = png_svg(data)
        else:
            try:
                svg = data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError("That file is not an SVG or a PNG.") from exc
        name = name or upload.filename
    if not svg.strip():
        raise ValueError("Paste an SVG, or upload an SVG or a PNG.")
    return await rt.my_icons.add(svg, name or _title(svg), principal.username)


@router.post(PAGE + "/icons")
async def add_icon_here(request: Request, principal: Reader) -> Response:
    """The same as above, from the form on the General page of Settings."""
    await verify_csrf(request)
    try:
        tag = await _add(request, principal)
    except ValueError as exc:
        flash(request, str(exc), "error")
    else:
        flash(request, f"Icon {tag} added.", "success")
    return RedirectResponse(f"{PAGE}#icons", 303)


@router.post(PAGE + "/icons/{name}/delete")
async def delete_icon(request: Request, name: str, principal: Admin) -> Response:
    """Wherever it is used, the usual icon is shown again."""
    await verify_csrf(request)
    rt: Runtime = request.app.state.runtime
    try:
        used = await rt.my_icons.remove(name, principal.username)
    except KeyError as exc:
        raise HTTPException(404, "There is no such icon.") from exc
    where = f" {used} place{'s' if used != 1 else ''} that used it show their usual icon again."
    flash(request, f"Icon my-{name} deleted." + (where if used else ""), "success")
    return RedirectResponse(f"{PAGE}#icons", 303)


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
