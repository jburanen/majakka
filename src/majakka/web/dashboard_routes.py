"""Dashboard page, panel contents, panel buttons, and saving a user's layouts.

A layout is for the dashboard, the Hosts page, or the page of a plugin: its ``page`` is in
the form."""

from __future__ import annotations

import json
from typing import Annotated, Any, cast
from urllib.parse import parse_qsl, quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.datastructures import FormData
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import Field, TypeAdapter, ValidationError
from starlette.datastructures import UploadFile  # what request.form() gives, not FastAPI's

from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import (
    ALL_JOBS,
    DASHBOARD,
    HOSTS,
    JOB_RANGE,
    JOB_RANGES,
    JOBS,
    LINK_WIDGET,
    LINKS_PANEL,
    LOOK,
    MAJAKKA,
    MAX_NAME,
    AvailablePanel,
    DashboardTab,
    PanelError,
    PanelSize,
    Placement,
    is_dashboard,
    is_plugin_page,
)
from majakka.core.jobs import backup_choice
from majakka.core.links import MAX_LINKS, Link, icon_sources, icon_tag
from majakka.core.plugins import (
    ActionResult,
    UploadedFile,
    console_href,
    drawer_href,
    reboot_href,
)
from majakka.core.runtime import Runtime
from majakka.core.system import NUMBER_FORMATS
from majakka.core.workflows import BackupChoice
from majakka.web import column_choices, render, templates
from majakka.web.diagram import layout as diagram_layout
from majakka.web.diff import diff_rows
from majakka.web.drawers import fragment, go, over, wanted
from majakka.web.request_checks import allow_body
from majakka.web.security import Forbidden, flash, require_page, verify_csrf
from majakka.web.tables import column_groups, column_looks, table_page
from majakka.web.toast_routes import result_toast

router = APIRouter(include_in_schema=False)
# Saving a layout only needs read-only: it changes nothing but the user's own view.
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]

_placements = TypeAdapter(list[Placement])
# The keys of widgets, and link widgets with what they show: see LINK_WIDGET.
_widget_keys = TypeAdapter(
    Annotated[
        list[
            Annotated[str, Field(max_length=140)]
            | Annotated[dict[str, Annotated[str, Field(max_length=2000)]], Field(max_length=4)]
        ],
        Field(max_length=50),
    ]
)
_keys = TypeAdapter(Annotated[list[str], Field(max_length=1000)])
_places = TypeAdapter(Annotated[list[int], Field(max_length=1000)])
templates.env.globals["diagram_layout"] = diagram_layout
templates.env.globals["drawer_href"] = drawer_href
templates.env.globals["reboot_href"] = reboot_href
templates.env.globals["console_href"] = console_href
templates.env.globals["diff_rows"] = diff_rows
templates.env.globals["table_page"] = table_page
templates.env.globals["column_looks"] = column_looks
templates.env.globals["column_groups"] = column_groups
MAX_VIEW = 50  # values that choose what a panel shows
MAX_VIEW_TEXT = 1000
MAX_UPLOAD = 210_000_000  # bytes of one request, with the files in it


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
    widgets = service.widgets_available(principal, page)
    tabs = await service.dashboards(principal)
    on_each = [{p.panel for p in await service.layout(principal, t.page)} for t in tabs]
    if host:
        widgets = await service.with_host_links(widgets, host)
    return {
        "available": service.available(principal, page),
        "layout": await service.layout(principal, page),
        "page_drawers": service.page_drawers(principal, page),
        "panel_page": page,
        "panel_page_url": f"{url}?{urlencode(query)}" if query else url,
        "panel_host": host,
        "panel_query": urlencode(query or {}),
        # What the panels may change in the address, also if it is not there yet.
        "panel_address": list(query or {}),
        "panel_view": {"host": host} if host else query or {},
        "is_dashboard": is_dashboard(page),
        "dashboards": tabs,
        "dashboard_choices": [{"page": t.page, "name": t.name} for t in tabs],
        "customizable": service.can_change(page),
        "on_dashboard": set.intersection(*on_each),  # those that cannot be added to any
        "widgets": await service.widgets(principal, page, widgets),
        "panel_kinds": service.kinds(service.available(principal, page)),
        "widgets_available": widgets,
        "link_sources": icon_sources() if is_plugin_page(page) else {},  # for the link widget
    }


async def _tab(request: Request, principal: Principal, page: str) -> DashboardTab:
    tabs = await _rt(request).dashboard.dashboards(principal)
    found = next((t for t in tabs if t.page == page), None)
    if found is None:
        raise HTTPException(404, "dashboard not found")
    return found


async def _page(request: Request, principal: Principal, form: FormData) -> str:
    page = str(form.get("page", DASHBOARD))
    if is_dashboard(page):
        await _tab(request, principal, page)
    elif not _rt(request).dashboard.available(principal, page):
        raise HTTPException(404, "page not found")
    return page


async def _address(request: Request, principal: Principal, page: str, form: FormData) -> str:
    """Of a page that exists, see _page()."""
    if is_dashboard(page):
        return (await _tab(request, principal, page)).href
    if page == HOSTS:
        return "/hosts"
    if page == JOBS:  # with the time chosen there
        asked = parse_qsl(str(form.get("query", "")))
        query = urlencode([(k, v) for k, v in asked if k == "range"])
        return "/jobs" + (f"?{query}" if query else "")
    plugin, _, rest = page.partition("/")
    if rest.startswith("pages/"):
        query = urlencode(parse_qsl(str(form.get("query", ""))))
        return f"/plugins/{page}" + (f"?{query}" if query else "")
    host = str(form.get("host", ""))
    return f"/plugins/{plugin}" + (f"/hosts/{quote(host, safe='')}" if rest and host else "")


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, principal: Reader) -> Response:
    return await _dashboard(request, principal, "")


@router.get("/dashboards/{tab_id}", response_class=HTMLResponse)
async def other_dashboard(request: Request, tab_id: str, principal: Reader) -> Response:
    return await _dashboard(request, principal, tab_id)


async def _dashboard(request: Request, principal: Principal, tab_id: str) -> Response:
    tabs = await _rt(request).dashboard.dashboards(principal)
    tab = next((t for t in tabs if t.id == tab_id), tabs[0])
    if tab_id and tab.first:  # it has one address; one that was deleted has none
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"/{query}", 303)
    context = await layout_context(request, principal, tab.page, tab.href)
    return await render(request, "index.html", tab=tab, **context)


@router.get("/dashboard/tabs", response_class=HTMLResponse)
async def edit_tabs(request: Request, principal: Reader) -> Response:
    """The drawer with the dashboards of the user: add, rename, move and delete them."""
    if not wanted(request):
        return over("/", request)
    tabs = await _rt(request).dashboard.dashboards(principal)
    rows = [{"id": t.id, "name": t.name} for t in tabs]
    if request.query_params.get("add"):
        rows.append({"id": "", "name": ""})
    return await fragment(request, "dashboards.html", rows=rows, errors=[], max_name=MAX_NAME)


@router.post("/dashboard/tabs")
async def save_tabs(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    ids, names = ([str(v).strip() for v in form.getlist(k)] for k in ("id", "name"))
    given = [(i, n) for i, n in zip(ids, names, strict=False) if i or n]
    try:
        new = await _rt(request).dashboard.save_dashboards(principal, given)
    except ValueError as exc:
        rows = [{"id": i, "name": n} for i, n in given]
        errors = [str(exc)]
        return await fragment(
            request, "dashboards.html", 400, rows=rows, errors=errors, max_name=MAX_NAME
        )
    flash(request, "Dashboards saved.", "success")
    if new and wanted(request):  # to the first of the new ones, to put something on it
        return JSONResponse({"page": new[0].href})
    return await go(request, "/")


async def job_range_of(request: Request, principal: Principal) -> str:
    """The time this user chose on the Jobs page, a key of JOB_RANGES: all jobs at first."""
    chosen = await _rt(request).system.preference(principal.key, JOB_RANGE)
    return chosen if chosen in JOB_RANGES else ALL_JOBS


@router.get("/dashboard/widgets/{source}/{widget}")
async def widget_value(request: Request, source: str, widget: str, principal: Reader) -> Response:
    """The number of a widget in the title bar of a page, as JSON: value and href."""
    service = _rt(request).dashboard
    # ``page``: where it is. The job widgets count the jobs of the time this user chose on the Jobs
    # page, and on the pages of plugins, of that plugin. Elsewhere, active jobs are those of now.
    page = request.query_params.get("page", DASHBOARD)
    found = service.widgets_available(principal, page).get(f"{source}/{widget}")
    # A link widget is drawn with the page.
    if found is None or found.spec == LINK_WIDGET or found.spec.host_link:
        raise HTTPException(404, "widget not found")
    # The rest is what follows "?" in the address of the page, for a widget about it.
    view = {k: v for k, v in request.query_params.items() if k != "page"}
    if len(view) > MAX_VIEW or any(len(k) + len(v) > MAX_VIEW_TEXT for k, v in view.items()):
        raise HTTPException(400, "too many or too long values")
    plugin = page.split("/")[0] if is_plugin_page(page) else ""
    if plugin not in _rt(request).plugins.plugins:
        plugin = ""
    here = page == JOBS or plugin or widget != "active_jobs"
    job_range = await job_range_of(request, principal) if here else ""
    try:
        got = await service.widget_value(found, job_range, plugin, view)
    except PanelError as exc:
        return JSONResponse({"error": str(exc)[:300]}, status_code=502)
    answer: dict[str, Any] = {"value": got.value, "href": got.href}
    if got.total is not None:  # WidgetValue.total: "2 of 3"
        answer["total"] = got.total
    if got.unit:
        answer["unit"] = got.unit
    return JSONResponse(answer)


def _can_use(principal: Principal, source: str, panel: AvailablePanel) -> bool:
    """Whether this user gets the buttons and forms of the panel."""
    if panel.spec.admin_only:
        return principal.can_administer(source)
    return principal.can_write(source)


@router.get("/dashboard/panels/{source}/{panel}", response_class=HTMLResponse)
async def panel_content(request: Request, source: str, panel: str, principal: Reader) -> Response:
    found = _panel(request, principal, source, panel)
    can_write = _can_use(principal, source, found)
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
    rt = _rt(request)
    plugin = rt.plugins.get(source) if can_write else None
    updates = [a.short_name for a in plugin.manifest.actions if a.patches] if plugin else []
    backs_up = rt.jobs.backs_up() if updates else None
    # Not render(): that would use up messages meant for the next full page.
    return templates.TemplateResponse(
        request,
        "_panel_content.html",
        {
            "content": content,
            "error": error,
            "can_write": can_write,
            "own_drawers": rt.dashboard.drawers(principal),
            # The buttons whose question also asks whether to make a backup first.
            "backup_actions": updates if backs_up is not None else [],
            "backs_up": backs_up,
            "os_logo": _rt(request).inventory.os_logo,
            "view": view,
            "panel_key": found.key,
            "numbers": NUMBER_FORMATS[await rt.system.number_format(principal.key)],
            "column_choices": await column_choices(_rt(request).db, principal),
        },
    )


async def uploaded(form: FormData) -> list[UploadedFile]:
    return [
        UploadedFile(name=f.filename or "", data=await f.read())
        for f in form.getlist("files")
        if isinstance(f, UploadFile)
    ]


@router.post("/dashboard/panels/{source}/{panel}/actions/{action}")
async def panel_action(
    request: Request, source: str, panel: str, action: str, principal: Reader
) -> Response:
    rt = _rt(request)
    found = _panel(request, principal, source, panel)
    if not _can_use(principal, source, found):
        raise Forbidden
    # Before anything of it is read, as it may have files.
    size = request.headers.get("content-length", "")
    if not size.isdecimal():
        raise HTTPException(411, "the length of the request is missing")
    if int(size) > MAX_UPLOAD:
        raise HTTPException(413, f"at most {MAX_UPLOAD // 1_000_000} MB at a time")
    allow_body(request, MAX_UPLOAD)
    await verify_csrf(request)
    if action not in found.spec.actions:
        raise HTTPException(404, "action not found")
    form = await request.form()
    try:
        params = TypeAdapter(dict[str, str]).validate_json(str(form.get("params", "{}")))
    except ValidationError as exc:
        raise HTTPException(400, "invalid parameters") from exc
    backup = str(form.get("backup", ""))
    if backup not in ("", "yes", "no"):
        raise HTTPException(400, "invalid backup")
    files = await uploaded(form)
    chosen = backup_choice.set(cast(BackupChoice, backup))
    try:
        result = await rt.dashboard.run_action(found, action, params, files)
    except PanelError as exc:
        result = ActionResult(ok=False, message=f"This didn't work: {exc}", persistent=True)
    finally:
        backup_choice.reset(chosen)
    if result.ask:
        return JSONResponse({"ok": True, "ask": result.ask.model_dump(mode="json")})
    toast = result_toast(rt, principal, source, action, result)
    answer = {"ok": result.ok, "toast": toast}
    return JSONResponse(answer | {"view": result.view, "href": result.href})


@router.post("/plugins/{plugin_id}/refresh")
async def refresh_plugin(request: Request, plugin_id: str, principal: Reader) -> Response:
    """The Refresh button next to the title of a plugin's pages, see RefreshSpec.button."""
    await verify_csrf(request)
    rt = _rt(request)
    manifest = rt.plugin_refresh.users().get(plugin_id)
    if manifest is None or not manifest.refresh or not manifest.refresh.button:
        raise HTTPException(404, "plugin not found, or it has no such button")
    if not principal.can_write(plugin_id):
        raise Forbidden
    form = await request.form()
    page = _page(request, principal, form)
    if page.partition("/")[0] != plugin_id:
        raise HTTPException(404, "page not found")
    try:
        await rt.plugin_refresh.now(plugin_id)
        flash(request, f"Refreshing {manifest.long_name}. The panels follow by themselves.", "info")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(_address(page, form), 303)


@router.post("/dashboard/add")
async def add_to_dashboard(request: Request, principal: Reader) -> Response:
    """Add a panel, from the page of its plugin."""
    await verify_csrf(request)
    form = await request.form()
    service = _rt(request).dashboard
    tabs = await service.dashboards(principal)
    tab = await _tab(request, principal, str(form.get("to", tabs[0].page)))
    try:
        panel = await service.add(principal, str(form.get("panel", "")), tab.page)
    except ValueError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, 409)
    where = f"the dashboard {tab.name}" if len(tabs) > 1 else "your dashboard"
    # The button stays if it can still be added to another one.
    layouts = [await service.layout(principal, t.page) for t in tabs]
    everywhere = all(any(p.panel == panel.key for p in x) for x in layouts)
    return JSONResponse(
        {"ok": True, "message": f"Added {panel.spec.title} to {where}.", "everywhere": everywhere}
    )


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
    page = await _page(request, principal, form)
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
        given = ((k, form.get(k)) for k in ("width", "height", "chosen"))
        size = PanelSize.model_validate({k: v for k, v in given if v is not None})
    except ValidationError as exc:
        raise HTTPException(400, "the size is not valid") from exc
    page, panel = await _page(request, principal, form), str(form.get("panel", ""))
    try:
        await _rt(request).dashboard.resize(principal, place, panel, size, page)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)


@router.post("/dashboard/look")
async def set_look(request: Request, principal: Reader) -> Response:
    """How the panel at ``place`` looks there: any of LOOK, such as ``legend``, "beside" or
    "on_ring", or ``hide_tools`` or ``collapsed``, "true" or "false"."""
    await verify_csrf(request)
    form = await request.form()
    try:
        place = TypeAdapter(int).validate_python(form.get("place"))
    except ValidationError as exc:
        raise HTTPException(400, "the place is not valid") from exc
    page, panel = await _page(request, principal, form), str(form.get("panel", ""))
    look = {k: str(v) for k, v in form.items() if k in LOOK}
    try:
        await _rt(request).dashboard.set_look(principal, place, panel, look, page)
    except ValidationError as exc:
        raise HTTPException(400, "the look is not valid") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)


@router.post("/dashboard/layout")
async def save_layout(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    page = await _page(request, principal, form)
    what = "dashboard" if is_dashboard(page) else "page"
    try:
        placements = _placements.validate_python(json.loads(str(form.get("layout", ""))))
        given = str(form.get("widgets", ""))
        widgets = _widget_keys.validate_python(json.loads(given)) if given else None
        await _rt(request).dashboard.save_layout(principal, placements, page, widgets)
        flash(request, f"{what.capitalize()} saved.", "success")
        # The pencil of a Links panel, while customizing: a new panel has to be saved first.
        edit = str(form.get("edit", ""))
        if edit.isdecimal() and int(edit) < len(placements) and placements[int(edit)].id:
            return RedirectResponse(f"/dashboard/links/{placements[int(edit)].id}", 303)
    except (ValidationError, json.JSONDecodeError):
        flash(request, f"The {what} could not be saved: the layout is not valid.", "error")
    except ValueError as exc:
        flash(request, f"The {what} could not be saved. {exc}", "error")
    return RedirectResponse(await _address(request, principal, page, form), 303)


@router.post("/dashboard/reset")
async def reset_layout(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    page = await _page(request, principal, form)
    what = "Dashboard" if is_dashboard(page) else "Page"
    try:
        await _rt(request).dashboard.reset_layout(principal, page)
        flash(request, f"{what} reset to the default panels.", "success")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(await _address(request, principal, page, form), 303)


@router.get("/dashboard/links/{panel_id}", response_class=HTMLResponse)
async def edit_links(request: Request, panel_id: str, principal: Reader) -> Response:
    panel = await _rt(request).dashboard.links_panel(principal, panel_id)
    if panel is None:
        raise HTTPException(404, "panel not found")
    if not wanted(request):
        tab = await _rt(request).dashboard.links_tab(principal, panel_id)
        return over(tab.href if tab else "/", request)
    rows = [link.model_dump() for link in panel.links]
    head = {"title": panel.title, "subtitle": panel.subtitle, "icon": panel.icon}
    return await _links_form(request, panel_id, head, rows, [])


async def _links_form(
    request: Request,
    panel_id: str,
    head: dict[str, str],  # the title, subtitle and icon of the panel
    rows: list[dict[str, str]],
    errors: list[str],
) -> Response:
    return await fragment(
        request,
        "links.html",
        400 if errors else 200,
        panel_id=panel_id,
        title=head["title"],
        subtitle=head["subtitle"],
        panel_icon=head["icon"],
        usual=LINKS_PANEL.title,
        usual_subtitle=MAJAKKA,
        rows=rows or [{"url": "", "text": "", "note": "", "icon": ""}],
        errors=errors,
        sources=icon_sources(),
    )


@router.post("/dashboard/links/{panel_id}")
async def save_links(request: Request, panel_id: str, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    names = ("text", "url", "note", "icon")
    columns = [[str(v).strip() for v in form.getlist(name)] for name in names]
    rows = [dict(zip(names, row, strict=True)) for row in zip(*columns, strict=False) if any(row)]
    title = str(form.get("title", "")).strip()
    subtitle = str(form.get("subtitle", "")).strip()
    icon = str(form.get("panel_icon", "")).strip()
    head = {"title": title, "subtitle": subtitle, "icon": icon}
    links, errors = [], []
    if len(title) > 80:
        errors.append("Panel title: use up to 80 characters.")
    if len(subtitle) > 80:
        errors.append("Subtitle: use up to 80 characters.")
    try:
        icon = icon_tag(icon)
    except ValueError as exc:
        errors.append(f"Panel icon: {exc}.")
    for number, row in enumerate(rows[: MAX_LINKS + 1], 1):
        name = row["text"] or row["url"] or f"Link {number}"
        if not row["url"]:
            errors.append(f"{name}: enter a link.")
            continue
        try:
            links.append(Link.model_validate(row))
        except ValidationError as exc:
            errors += [f"{name}: {e['msg'].removeprefix('Value error, ')}." for e in exc.errors()]
    if not errors:
        try:
            await _rt(request).dashboard.save_links(
                principal, panel_id, title, links, subtitle, icon
            )
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        return await _links_form(request, panel_id, head, rows, errors)
    flash(request, f"Saved {title or LINKS_PANEL.title}.", "success")
    return await go(request, "/")
