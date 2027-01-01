"""The drawers of plugins: their contents, and their buttons."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import TypeAdapter, ValidationError

from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import AvailableDrawer, NotThere, PanelError
from majakka.core.plugins import (
    ActionResult,
    DrawerContent,
    DrawerGroup,
    Fields,
    Rows,
    Switch,
    host_href,
)
from majakka.core.runtime import Runtime
from majakka.web.dashboard_routes import MAX_UPLOAD, uploaded
from majakka.web.direct_uploads import end_upload, start_upload
from majakka.web.drawers import fragment, over, wanted
from majakka.web.request_checks import allow_body
from majakka.web.security import Forbidden, require_page, verify_csrf
from majakka.web.toast_routes import result_toast

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
MAX_VIEW = 50  # values that say what a drawer is about
MAX_VIEW_TEXT = 1000
MAX_PARAMS = 2_000_000  # characters of what a drawer sends, without files


@dataclass(frozen=True, slots=True)
class Layout:
    """Where the groups go. Those that the Switch is about are in one frame with it."""

    columns: list[list[DrawerGroup]]  # the others
    frame: DrawerGroup | None = None  # the one with the switch
    beside: list[DrawerGroup] = field(default_factory=list)
    below: list[DrawerGroup] = field(default_factory=list)  # rows of several fields need the width


def layout_of(content: DrawerContent) -> Layout:
    groups = [g for column in content.columns for g in column]
    frame = next((g for g in groups if any(isinstance(p, Switch) for p in g.parts)), None)
    if frame is None:
        return Layout(content.columns)
    own = [
        g
        for g in groups
        if g is not frame and any(isinstance(p, Fields | Rows) and p.shown_for for p in g.parts)
    ]
    below = [g for g in own if any(isinstance(p, Rows) and len(p.columns) > 1 for p in g.parts)]
    framed = {id(g) for g in (frame, *own)}
    columns = [[g for g in column if id(g) not in framed] for column in content.columns]
    return Layout(
        columns=[column for column in columns if column],
        frame=frame,
        beside=[g for g in own if all(g is not b for b in below)],
        below=below,
    )


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _drawer(request: Request, principal: Principal, source: str, drawer: str) -> AvailableDrawer:
    loaded = _rt(request).plugins.plugins.get(source)
    if loaded is None or all(d.id != drawer for d in loaded.instance.manifest.drawers):
        raise HTTPException(404, "drawer not found")
    found = _rt(request).dashboard.drawers(principal).get(f"{source}/{drawer}")
    if found is None:  # not for this user, by their role for this plugin
        raise Forbidden
    return found


@router.get("/drawers/{source}/{drawer}", response_class=HTMLResponse)
async def drawer_content(request: Request, source: str, drawer: str, principal: Reader) -> Response:
    found = _drawer(request, principal, source, drawer)
    if not wanted(request):
        return over(f"/plugins/{source}", request)
    view = dict(request.query_params)
    if found.spec.host_settings:  # they have no drawer of their own
        return RedirectResponse(host_href(source, view.get("host", "")), 303)
    if len(view) > MAX_VIEW or any(len(k) + len(v) > MAX_VIEW_TEXT for k, v in view.items()):
        raise HTTPException(400, "too many or too long values")
    content, error, status = None, "", 200
    try:
        content = await _rt(request).dashboard.drawer(found, view)
    except NotThere as exc:
        error, status = str(exc), 404
    except PanelError as exc:
        error, status = f"This could not be loaded: {exc}", 502
    return await fragment(
        request,
        "_drawer.html",
        status,
        drawer=found,
        content=content,
        layout=layout_of(content) if content else None,
        error=error,
    )


@router.post("/drawers/{source}/{drawer}/actions/{action}")
async def drawer_action(
    request: Request, source: str, drawer: str, action: str, principal: Reader
) -> Response:
    rt = _rt(request)
    found = _drawer(request, principal, source, drawer)
    size = request.headers.get("content-length", "")
    if not size.isdecimal():
        raise HTTPException(411, "the length of the request is missing")
    if int(size) > MAX_UPLOAD:
        raise HTTPException(413, "this is too large")
    allow_body(request, MAX_UPLOAD)
    await verify_csrf(request)
    if action not in found.spec.actions:
        raise HTTPException(404, "action not found")
    form = await request.form()
    given = str(form.get("params", "{}"))
    if len(given) > MAX_PARAMS:
        raise HTTPException(413, "this is too large")
    try:
        params = TypeAdapter(dict[str, str]).validate_json(given)
    except ValidationError as exc:
        raise HTTPException(400, "invalid parameters") from exc
    files = await uploaded(form)
    try:
        result = await rt.dashboard.run_drawer(found, action, params, files)
    except PanelError as exc:
        result = ActionResult(ok=False, message=f"This didn't work: {exc}")
    if result.ask:
        return JSONResponse({"ok": True, "ask": result.ask.model_dump(mode="json")})
    if not result.ok:  # the drawer stays open, and says it
        return JSONResponse({"ok": False, "message": result.message, "errors": result.errors})
    toast = result_toast(rt, principal, source, action, result)
    return JSONResponse({"ok": True, "toast": toast, "href": result.href})


@router.post("/drawers/{source}/{drawer}/actions/{action}/uploads")
async def drawer_upload_ticket(
    request: Request, source: str, drawer: str, action: str, principal: Reader
) -> Response:
    found = _drawer(request, principal, source, drawer)
    return await start_upload(request, principal, found, action)


@router.post("/drawers/{source}/{drawer}/actions/{action}/uploads/{upload}")
async def drawer_upload_ended(
    request: Request, source: str, drawer: str, action: str, upload: str, principal: Reader
) -> Response:
    found = _drawer(request, principal, source, drawer)
    return await end_upload(request, principal, found, action, upload)
