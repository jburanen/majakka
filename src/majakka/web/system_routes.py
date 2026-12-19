"""The general and reverse proxy sections of Settings. Read-write only."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.proxies import ProxyMode
from majakka.core.runtime import Runtime
from majakka.core.system import DEFAULT_SUBTITLE, DEFAULT_TITLE, MAX_SESSION_HOURS, MAX_TITLE
from majakka.log import LEVELS
from majakka.web import render
from majakka.web.nav import settings_for
from majakka.web.security import (
    PEER_KEY,
    client_address,
    flash,
    require_page,
    verify_csrf,
)

router = APIRouter(include_in_schema=False)
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def _section(request: Request, template: str, error: str = "", **values: Any) -> Response:
    return await render(
        request,
        template,
        status_code=400 if error else 200,
        errors=[error] if error else [],
        **values,
    )


@router.get("/settings")
async def settings(principal: Writer) -> Response:
    """The first section that this user can open."""
    return RedirectResponse(settings_for(principal)[0].entries[0].href, 303)


# ------------------------------------------------------------------ general
async def _general(
    request: Request, hours: str, level: str, title: str, subtitle: str, error: str = ""
) -> Response:
    return await _section(
        request,
        "settings/general.html",
        error,
        session_hours=hours,
        max_hours=MAX_SESSION_HOURS,
        log_level=level,
        levels=LEVELS,
        title=title,
        subtitle=subtitle,
        default_title=DEFAULT_TITLE,
        default_subtitle=DEFAULT_SUBTITLE,
        max_title=MAX_TITLE,
    )


@router.get("/settings/general", response_class=HTMLResponse)
async def general(request: Request, _: Writer) -> Response:
    system = _rt(request).system
    return await _general(
        request,
        str(system.session_hours),
        system.log_level,
        system.own_title,
        system.own_subtitle,
    )


@router.post("/settings/general")
async def save_general(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    raw, level = str(form.get("session_hours", "")).strip(), str(form.get("log_level", ""))
    title, subtitle = str(form.get("title", "")), str(form.get("subtitle", ""))
    # isdecimal: int() would also take "1_0" or "+5". 0 is refused by save().
    hours = int(raw) if raw.isascii() and raw.isdecimal() and len(raw) < 6 else 0
    try:
        await _rt(request).system.save(hours, level, title, subtitle)
    except ValueError as exc:
        return await _general(request, raw, level, title, subtitle, str(exc))
    flash(request, "Settings saved.", "success")
    return RedirectResponse("/settings/general", 303)


# ------------------------------------------------------------------ reverse proxy
async def _proxy(request: Request, mode: str, listed: str, error: str = "") -> Response:
    peer = request.scope.get(PEER_KEY) or "unknown"
    return await _section(
        request,
        "settings/proxy.html",
        error,
        mode=mode,
        listed=listed,
        peer=peer,
        client=client_address(request),
        forwarded="x-forwarded-for" in request.headers,
        trusted=_rt(request).proxies.trusts(peer),
    )


@router.get("/settings/proxy", response_class=HTMLResponse)
async def proxy(request: Request, _: Writer) -> Response:
    proxies = _rt(request).proxies
    return await _proxy(request, proxies.mode.value, "\n".join(proxies.listed))


@router.post("/settings/proxy")
async def save_proxies(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    mode, listed = str(form.get("mode", "")), str(form.get("proxies", ""))
    if mode not in set(ProxyMode):
        return await _proxy(request, mode, listed, "Choose which proxies to trust.")
    entries = listed.replace(",", " ").split() if mode == ProxyMode.LISTED else []
    try:
        await _rt(request).proxies.save(ProxyMode(mode), entries)
    except ValueError as exc:
        return await _proxy(request, mode, listed, str(exc))
    flash(request, "Reverse proxy setting saved.", "success")
    return RedirectResponse("/settings/proxy", 303)
