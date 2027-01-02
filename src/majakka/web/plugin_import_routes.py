"""The drawer to import a plugin, from a file or from GitHub, and removing one that was imported.
See core/plugin_import.py for its two steps."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.github import GitHubError
from majakka.core.plugin_import import Pending
from majakka.core.plugin_package import MAX_ARCHIVE, PackageError, Problem
from majakka.core.plugins import CAPABILITIES, DATA_POINTS
from majakka.core.runtime import Runtime
from majakka.web.drawers import fragment, go, over, wanted
from majakka.web.request_checks import allow_body
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Admin = Annotated[Principal, Depends(require_page(Role.ADMINISTRATOR))]
FORM_SIZE = 100_000  # bytes of the request around the file


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def _form(request: Request, problems: list[Problem], status: int = 200) -> Response:
    return await fragment(
        request, "plugin_import.html", status, problems=problems, max_size=MAX_ARCHIVE
    )


@router.get("/plugins/import", response_class=HTMLResponse)
async def import_drawer(request: Request, _: Admin) -> Response:
    if not wanted(request):
        return over("/plugins", request)
    return await _form(request, [])


@router.post("/plugins/import")
async def check(request: Request, who: Admin) -> Response:
    """The first step: nothing of the plugin runs, and nothing is installed."""
    size = request.headers.get("content-length", "")  # before anything of it is read
    if not size.isdecimal():
        raise HTTPException(411, "the length of the request is missing")
    if int(size) > MAX_ARCHIVE + FORM_SIZE:
        text = f"The file is larger than {MAX_ARCHIVE // 1_000_000} MB."
        return await _form(request, [Problem(text)], 400)
    allow_body(request, MAX_ARCHIVE + FORM_SIZE)
    await verify_csrf(request)
    form = await request.form()
    file, link = form.get("file"), str(form.get("link", "")).strip()
    chosen = file if isinstance(file, UploadFile) or hasattr(file, "read") else None
    name = chosen.filename or "" if chosen else ""  # type: ignore[union-attr]
    service = _rt(request).plugin_import
    try:
        if bool(name) == bool(link):
            raise PackageError(Problem("Choose a file or enter a link, one of the two."))
        if name:
            data = await chosen.read()  # type: ignore[union-attr]
            pending = await service.from_file(name, data, who.key)
        else:
            pending = await service.from_github(link, who.key)
    except PackageError as exc:
        return await _form(request, exc.problems, 400)
    except GitHubError as exc:
        return await _form(request, [Problem(str(exc))], 400)
    return await go(request, f"/plugins/import/{pending.token}")


async def _review(
    request: Request,
    pending: Pending | None,
    problems: list[Problem],
    status: int = 200,
    updating: str = "",
) -> Response:
    rt = _rt(request)
    m = pending.package.manifest if pending else None
    tag = (m.default_tag or "").casefold() if m and m.uses_hosts else ""
    if m and rt.plugin_import.installed(m.id):
        tag = rt.host_use.tag(m.id).casefold()  # it keeps the one that was set
    return await fragment(
        request,
        "plugin_import_review.html",
        status,
        pending=pending,
        updating=updating,
        m=m,
        problems=problems,
        old=rt.plugin_import.installed(m.id) if m else None,
        old_origin=rt.plugin_import.origin(m.id) if m else None,
        stays_off=m is not None and m.id in rt.plugins.unwanted(),
        tag=tag,
        claimed=sorted(
            (h.name for h in rt.inventory.all() if tag in {t.casefold() for t in h.tags}),
            key=str.lower,
        )
        if tag
        else [],
        meanings=CAPABILITIES,
        data_points=DATA_POINTS,
        names={i: f.manifest.long_name for i, f in rt.plugins.found.items()},
    )


# Below /plugins/import, as no plugin can have that id: these are never the page of one.
@router.post("/plugins/import/updates")
async def look_for_updates(request: Request, _: Admin) -> Response:
    await verify_csrf(request)
    found = await _rt(request).plugin_updates.check()
    for one in found:
        if one.failed:
            flash(request, f"{one.name} could not be checked: {one.note}", "warn")
        elif one.update and one.update.problem:
            text = f"{one.name} {one.update.version} cannot be installed yet: {one.update.problem}"
            flash(request, text, "warn")
        elif one.update:
            flash(request, f"{one.name} {one.update.version} is available. You have {one.old}.")
        elif one.note:
            flash(request, f"No update for {one.name}: {one.note}.".replace("..", "."))
    if not any(one.update or one.note for one in found):
        flash(request, "The plugins from GitHub are up to date.")
    return RedirectResponse("/plugins", 303)


@router.get("/plugins/import/updates/{plugin_id}", response_class=HTMLResponse)
async def update(request: Request, plugin_id: str, who: Admin) -> Response:
    """The first step of an update: the same as that of an import, from where the plugin came."""
    if not wanted(request):
        return over("/plugins", request)
    service = _rt(request).plugin_import
    old = service.installed(plugin_id)
    if old is None:
        raise HTTPException(404, "plugin not found")
    try:
        pending = await service.from_origin(plugin_id, who.key)
    except PackageError as exc:
        return await _review(request, None, exc.problems, updating=old.long_name)
    except GitHubError as exc:
        return await _review(request, None, [Problem(str(exc))], updating=old.long_name)
    return await _review(request, pending, [])


@router.get("/plugins/import/{token}", response_class=HTMLResponse)
async def review(request: Request, token: str, who: Admin) -> Response:
    """What the plugin says that it does."""
    if not wanted(request):
        return over("/plugins", request)
    return await _review(request, _rt(request).plugin_import.waiting(token, who.key), [])


@router.post("/plugins/import/{token}")
async def confirm(request: Request, token: str, who: Admin) -> Response:
    await verify_csrf(request)
    service = _rt(request).plugin_import
    pending = service.waiting(token, who.key)
    if pending is None:
        return await _review(request, None, [], 400)
    old = service.installed(pending.package.manifest.id)
    try:
        m = await service.install(pending)
    except PackageError as exc:
        return await _review(request, pending, exc.problems, 400)
    was = f" in place of {old.version}" if old else ""
    flash(request, f"Imported {m.long_name} {m.version}{was}.", "success")
    return await go(request, "/plugins")


@router.post("/plugins/{plugin_id}/remove")
async def remove(request: Request, plugin_id: str, _: Admin) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    if plugin_id not in rt.plugins.found:
        raise HTTPException(404, "plugin not found")
    try:
        m = await rt.plugin_import.remove(plugin_id)
        flash(request, f"Removed {m.long_name}.", "success")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/plugins", 303)
