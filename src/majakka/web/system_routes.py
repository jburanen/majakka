"""The general, domain accounts and reverse proxy sections of Settings. Read-write only."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.inventory import HostError
from majakka.core.proxies import ProxyMode
from majakka.core.runtime import Runtime
from majakka.core.schedule import DEFAULT_CRON, MIN_MINUTES, time_zones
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
async def _general(request: Request, values: dict[str, str], error: str = "") -> Response:
    """``values``: what the form shows, by the name of the field."""
    return await _section(
        request,
        "settings/general.html",
        error,
        **values,
        max_hours=MAX_SESSION_HOURS,
        levels=LEVELS,
        default_title=DEFAULT_TITLE,
        default_subtitle=DEFAULT_SUBTITLE,
        max_title=MAX_TITLE,
        default_refresh=DEFAULT_CRON,
        min_minutes=MIN_MINUTES,
        next_refresh=_rt(request).system.next_host_refresh(),
        time_zones=time_zones(),
    )


@router.get("/settings/general", response_class=HTMLResponse)
async def general(request: Request, _: Writer) -> Response:
    system = _rt(request).system
    return await _general(
        request,
        {
            "session_hours": str(system.session_hours),
            "log_level": system.log_level,
            "title": system.own_title,
            "subtitle": system.own_subtitle,
            "host_refresh": system.host_refresh,
            "time_zone": system.time_zone,
        },
    )


@router.post("/settings/general")
async def save_general(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    names = ("session_hours", "log_level", "title", "subtitle", "host_refresh", "time_zone")
    values = {name: str(form.get(name, "")) for name in names}
    raw = values["session_hours"].strip()
    # isdecimal: int() would also take "1_0" or "+5". 0 is refused by save().
    hours = int(raw) if raw.isascii() and raw.isdecimal() and len(raw) < 6 else 0
    try:
        await _rt(request).system.save(hours, *(values[n] for n in names[1:]))
    except ValueError as exc:
        return await _general(request, values, str(exc))
    flash(request, "Settings saved.", "success")
    return RedirectResponse("/settings/general", 303)


# ------------------------------------------------------------------ domain accounts
@router.get("/settings/domain-accounts", response_class=HTMLResponse)
async def domain_accounts(request: Request, _: Writer) -> Response:
    accounts = _rt(request).domains.all()
    return await _section(request, "settings/domain_accounts.html", accounts=accounts)


@router.post("/settings/domain-accounts")
async def change_domain_password(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    domains = _rt(request).domains
    try:
        done = await domains.change_password(
            str(form.get("account", "")), str(form.get("password", ""))
        )
    except HostError as exc:
        return await _section(
            request, "settings/domain_accounts.html", str(exc), accounts=domains.all()
        )
    count = f"{len(done.hosts)} host{'s' if len(done.hosts) != 1 else ''}"
    flash(
        request,
        f"{done.checked_on.name} accepted the new password of {done.account}. "
        f"Saved it for {count}.",
        "success",
    )
    return RedirectResponse("/settings/domain-accounts", 303)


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
