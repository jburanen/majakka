"""Dashboard page, panel contents, panel buttons, and saving a user's layout."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import Field, TypeAdapter, ValidationError

from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import AvailablePanel, PanelError, PanelSize, Placement
from majakka.core.models import ToastLevel
from majakka.core.plugins import ActionResult
from majakka.core.runtime import Runtime
from majakka.web import column_choices, render, templates
from majakka.web.diagram import layout as diagram_layout
from majakka.web.security import Forbidden, flash, require_page, verify_csrf
from majakka.web.tables import column_looks, table_page
from majakka.web.toast_routes import toast_json

router = APIRouter(include_in_schema=False)
# Saving a layout only needs read-only: it changes nothing but the user's own view.
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]

_placements = TypeAdapter(list[Placement])
_keys = TypeAdapter(Annotated[list[str], Field(max_length=1000)])
_places = TypeAdapter(Annotated[list[int], Field(max_length=1000)])
templates.env.globals["diagram_layout"] = diagram_layout
templates.env.globals["table_page"] = table_page
templates.env.globals["column_looks"] = column_looks
MAX_VIEW = 50  # values that choose what a panel shows
MAX_VIEW_TEXT = 1000


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _panel(request: Request, principal: Principal, source: str, panel: str) -> AvailablePanel:
    found = _rt(request).dashboard.panels(principal).get(f"{source}/{panel}")
    if found is None:
        raise HTTPException(404, "panel not found")
    return found


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, principal: Reader) -> Response:
    service = _rt(request).dashboard
    return await render(
        request,
        "index.html",
        available=service.available(principal),
        layout=await service.layout(principal),
    )


@router.get("/dashboard/panels/{source}/{panel}", response_class=HTMLResponse)
async def panel_content(request: Request, source: str, panel: str, principal: Reader) -> Response:
    found = _panel(request, principal, source, panel)
    can_write = principal.can_write(source)
    view = dict(request.query_params)
    if len(view) > MAX_VIEW or any(len(k) + len(v) > MAX_VIEW_TEXT for k, v in view.items()):
        raise HTTPException(400, "too many or too long values")
    content, error = None, ""
    try:
        # Names with a dot are core's: the search and page of tables.
        own = {k: v for k, v in view.items() if "." not in k}
        content = await _rt(request).dashboard.content(found, own)
    except PanelError as exc:
        error = str(exc)
    # Not render(): that would use up messages meant for the next full page.
    return templates.TemplateResponse(
        request,
        "_panel_content.html",
        {
            "content": content,
            "error": error,
            "can_write": can_write,
            "view": view,
            "panel_key": found.key,
            "column_choices": await column_choices(_rt(request).db, principal),
        },
    )


@router.post("/dashboard/panels/{source}/{panel}/actions/{action}")
async def panel_action(
    request: Request, source: str, panel: str, action: str, principal: Reader
) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    found = _panel(request, principal, source, panel)
    if not principal.can_write(source):
        raise Forbidden
    if action not in found.spec.actions:
        raise HTTPException(404, "action not found")
    form = await request.form()
    try:
        params = TypeAdapter(dict[str, str]).validate_json(str(form.get("params", "{}")))
    except ValidationError as exc:
        raise HTTPException(400, "invalid parameters") from exc
    try:
        result = await rt.dashboard.run_action(found, action, params)
    except PanelError as exc:
        result = ActionResult(ok=False, message=f"This didn't work: {exc}", persistent=True)
    level = ToastLevel.SUCCESS if result.ok else ToastLevel.ERROR
    # For the user who pressed the button; a persistent one follows them to other pages.
    toast = rt.toasts.add(
        source,
        result.message,
        level=level,
        persistent=result.persistent,
        owner=principal.key,
        job_id=result.job_id,
    )
    return JSONResponse({"ok": result.ok, "toast": toast_json(rt, toast), "view": result.view})


@router.post("/dashboard/panels/{source}/{panel}/size")
async def panel_size(request: Request, source: str, panel: str, principal: Reader) -> Response:
    """The size of a panel on the page of its plugin. Without one: back to the usual size."""
    await verify_csrf(request)
    found = _panel(request, principal, source, panel)
    form = await request.form()
    given = {k: form[k] for k in ("width", "height") if k in form}
    try:
        size = PanelSize.model_validate(given) if given else None
    except ValidationError as exc:
        raise HTTPException(400, "the size is not valid") from exc
    try:
        await _rt(request).dashboard.save_size(principal, found, size)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)


@router.post("/dashboard/add")
async def add_to_dashboard(request: Request, principal: Reader) -> Response:
    """Add a panel, from the page of its plugin."""
    await verify_csrf(request)
    form = await request.form()
    try:
        panel = await _rt(request).dashboard.add(principal, str(form.get("panel", "")))
    except ValueError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, 409)
    return JSONResponse({"ok": True, "message": f"Added {panel.spec.title} to your dashboard."})


@router.post("/dashboard/order")
async def reorder(request: Request, principal: Reader) -> Response:
    """The order of the panels: their keys in ``panels``, as JSON. On the dashboard, where one
    can be more than once, also the ``places`` where they were. Else on the page of a plugin."""
    await verify_csrf(request)
    form = await request.form()
    try:
        keys = _keys.validate_json(str(form.get("panels", "")))
        places = _places.validate_json(str(form["places"])) if "places" in form else None
    except ValidationError as exc:
        raise HTTPException(400, "the order is not valid") from exc
    service = _rt(request).dashboard
    try:
        if places is None:
            await service.save_order(principal, keys)
        else:
            await service.reorder(principal, places, keys)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)


@router.post("/dashboard/size")
async def resize(request: Request, principal: Reader) -> Response:
    """The size of one panel on the dashboard: the one at ``place``, from 0."""
    await verify_csrf(request)
    form = await request.form()
    try:
        place = TypeAdapter(int).validate_python(form.get("place"))
        size = PanelSize.model_validate({k: form.get(k) for k in ("width", "height")})
    except ValidationError as exc:
        raise HTTPException(400, "the size is not valid") from exc
    try:
        await _rt(request).dashboard.resize(principal, place, str(form.get("panel", "")), size)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)


@router.post("/dashboard/layout")
async def save_layout(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    try:
        placements = _placements.validate_python(json.loads(str(form.get("layout", ""))))
        await _rt(request).dashboard.save_layout(principal, placements)
        flash(request, "Dashboard saved.", "success")
    except (ValidationError, json.JSONDecodeError):
        flash(request, "The dashboard could not be saved: the layout is not valid.", "error")
    except ValueError as exc:
        flash(request, f"The dashboard could not be saved. {exc}", "error")
    return RedirectResponse("/", 303)


@router.post("/dashboard/reset")
async def reset_layout(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    await _rt(request).dashboard.reset_layout(principal)
    flash(request, "Dashboard reset to the default panels.", "success")
    return RedirectResponse("/", 303)
