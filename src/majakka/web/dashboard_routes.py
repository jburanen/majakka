"""Dashboard page, panel contents, panel buttons, and saving a user's layouts.

A layout is for the dashboard, the Hosts page, or the page of a plugin: its ``page`` is in
the form."""

from __future__ import annotations

import json
from typing import Annotated, Any
from urllib.parse import parse_qsl, quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import Field, TypeAdapter, ValidationError

from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import (
    DASHBOARD,
    HOSTS,
    AvailablePanel,
    PanelError,
    PanelSize,
    Placement,
)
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


async def layout_context(
    request: Request,
    principal: Principal,
    page: str,
    url: str,
    host: str = "",
    query: dict[str, str] | None = None,
) -> dict[str, Any]:
    """What _panels.html needs. ``host``: the id of the host that the page is about.
    ``query``: what follows "?" in the address, if the panels are to get it."""
    service = _rt(request).dashboard
    return {
        "available": service.available(principal, page),
        "layout": await service.layout(principal, page),
        "panel_page": page,
        "panel_page_url": f"{url}?{urlencode(query)}" if query else url,
        "panel_host": host,
        "panel_query": urlencode(query or {}),
        "panel_view": {"host": host} if host else query or {},
        "is_dashboard": page == DASHBOARD,
        "customizable": service.can_change(page),
        "on_dashboard": {p.panel for p in await service.layout(principal)},
    }


def _page(request: Request, principal: Principal, form: FormData) -> str:
    page = str(form.get("page", DASHBOARD))
    if page != DASHBOARD and not _rt(request).dashboard.available(principal, page):
        raise HTTPException(404, "page not found")
    return page


def _address(page: str, form: FormData) -> str:
    """Of a page that exists, see _page()."""
    if page == DASHBOARD:
        return "/"
    if page == HOSTS:
        return "/hosts"
    plugin, _, rest = page.partition("/")
    if rest.startswith("pages/"):
        query = urlencode(parse_qsl(str(form.get("query", ""))))
        return f"/plugins/{page}" + (f"?{query}" if query else "")
    host = str(form.get("host", ""))
    return f"/plugins/{plugin}" + (f"/hosts/{quote(host, safe='')}" if rest and host else "")


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, principal: Reader) -> Response:
    context = await layout_context(request, principal, DASHBOARD, "/")
    return await render(request, "index.html", **context)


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
            "os_logo": _rt(request).inventory.os_logo,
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
    answer = {"ok": result.ok, "toast": toast_json(rt, toast)}
    return JSONResponse(answer | {"view": result.view, "href": result.href})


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
    """The order of the panels: their keys in ``panels``, as JSON, and the ``places`` where
    they were. ``new_rows`` has the places, in this order, of those that start a new row."""
    await verify_csrf(request)
    form = await request.form()
    try:
        keys = _keys.validate_json(str(form.get("panels", "")))
        places = _places.validate_json(str(form.get("places", "")))
        new_rows = _places.validate_json(str(form.get("new_rows", "[]")))
    except ValidationError as exc:
        raise HTTPException(400, "the order is not valid") from exc
    page = _page(request, principal, form)
    try:
        await _rt(request).dashboard.reorder(principal, places, keys, new_rows, page)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)


@router.post("/dashboard/size")
async def resize(request: Request, principal: Reader) -> Response:
    """The size of one panel: the one at ``place``, from 0."""
    await verify_csrf(request)
    form = await request.form()
    try:
        place = TypeAdapter(int).validate_python(form.get("place"))
        size = PanelSize.model_validate({k: form.get(k) for k in ("width", "height")})
    except ValidationError as exc:
        raise HTTPException(400, "the size is not valid") from exc
    page, panel = _page(request, principal, form), str(form.get("panel", ""))
    try:
        await _rt(request).dashboard.resize(principal, place, panel, size, page)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)


@router.post("/dashboard/layout")
async def save_layout(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    page = _page(request, principal, form)
    what = "dashboard" if page == DASHBOARD else "page"
    try:
        placements = _placements.validate_python(json.loads(str(form.get("layout", ""))))
        await _rt(request).dashboard.save_layout(principal, placements, page)
        flash(request, f"{what.capitalize()} saved.", "success")
    except (ValidationError, json.JSONDecodeError):
        flash(request, f"The {what} could not be saved: the layout is not valid.", "error")
    except ValueError as exc:
        flash(request, f"The {what} could not be saved. {exc}", "error")
    return RedirectResponse(_address(page, form), 303)


@router.post("/dashboard/reset")
async def reset_layout(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    page = _page(request, principal, form)
    what = "Dashboard" if page == DASHBOARD else "Page"
    try:
        await _rt(request).dashboard.reset_layout(principal, page)
        flash(request, f"{what} reset to the default panels.", "success")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(_address(page, form), 303)
