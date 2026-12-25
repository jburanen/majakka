"""The sections of Settings: general, personalization, logging, domain accounts and reverse
proxy. Read-write only, but for personalization."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.auth.service import AuthError, LocalAuthMode
from majakka.core.inventory import HostError
from majakka.core.logbook import MAX_RETENTION_DAYS
from majakka.core.proxies import ProxyMode
from majakka.core.runtime import Runtime
from majakka.core.schedule import DEFAULT_CRON, MIN_MINUTES, time_zones
from majakka.core.system import (
    ACCENTS,
    DEFAULT_SUBTITLE,
    DEFAULT_TILES,
    DEFAULT_TITLE,
    MAP_STYLES,
    MAX_TILES,
    MAX_TITLE,
    MODES,
    PING_INTERVALS,
    Look,
    check_accent,
    check_mode,
)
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
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]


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
async def settings(principal: Reader) -> Response:
    """The first section that this user can open."""
    return RedirectResponse(settings_for(principal)[0].entries[0].href, 303)


# ------------------------------------------------------------------ general
def _number(raw: str, wrong: int) -> int:
    raw = raw.strip()
    # isdecimal: int() would also take "1_0" or "+5".
    return int(raw) if raw.isascii() and raw.isdecimal() and len(raw) < 6 else wrong


async def _save_system(rt: Runtime, **changes: Any) -> None:
    """Save what one form changes, and keep the rest of the system settings as they are."""
    system = rt.system
    now: dict[str, Any] = {
        "session_hours": system.session_hours,
        "log_level": system.log_level,
        "title": system.own_title,
        "subtitle": system.own_subtitle,
        "host_refresh": system.host_refresh,
        "time_zone": system.time_zone,
        "ping_interval": system.ping_interval,
        "map_tiles": system.map_tiles,
        "map_style": system.map_style,
    }
    await system.save(**(now | changes))


async def _general(request: Request, values: dict[str, str], error: str = "") -> Response:
    """``values``: what the form shows, by the name of the field."""
    return await _section(
        request,
        "settings/general.html",
        error,
        **values,
        default_title=DEFAULT_TITLE,
        default_subtitle=DEFAULT_SUBTITLE,
        max_title=MAX_TITLE,
        default_refresh=DEFAULT_CRON,
        min_minutes=MIN_MINUTES,
        next_refresh=_rt(request).system.next_host_refresh(),
        time_zones=time_zones(),
        ping_intervals=PING_INTERVALS,
        default_tiles=DEFAULT_TILES,
        max_tiles=MAX_TILES,
        map_styles=MAP_STYLES,
        icons=sorted(_rt(request).my_icons.all().items()),
    )


GENERAL = (
    "title",
    "subtitle",
    "host_refresh",
    "time_zone",
    "ping_interval",
    "map_tiles",
    "map_style",
)


@router.get("/settings/general", response_class=HTMLResponse)
async def general(request: Request, _: Writer) -> Response:
    system = _rt(request).system
    return await _general(
        request,
        {
            "title": system.own_title,
            "subtitle": system.own_subtitle,
            "host_refresh": system.host_refresh,
            "time_zone": system.time_zone,
            "ping_interval": str(system.ping_interval),
            "map_tiles": system.map_tiles,
            "map_style": system.map_style,
        },
    )


@router.post("/settings/general")
async def save_general(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    values = {name: str(form.get(name, "")) for name in GENERAL}
    # The buttons always send one. Without: as it is.
    values["ping_interval"] = values["ping_interval"] or str(_rt(request).system.ping_interval)
    values["map_style"] = values["map_style"] or _rt(request).system.map_style
    try:
        await _save_system(_rt(request), **values)
    except ValueError as exc:
        return await _general(request, values, str(exc))
    flash(request, "Settings saved.", "success")
    return RedirectResponse("/settings/general", 303)


# ------------------------------------------------------------------ personalization
async def _personal(request: Request, look: Look, error: str = "") -> Response:
    rt = _rt(request)
    return await _section(
        request,
        "settings/personalization.html",
        error,
        mode=look.mode,
        accent=look.accent,
        modes=MODES,
        accents=ACCENTS,
        default=rt.system.default_look,
    )


@router.get("/settings/personalization", response_class=HTMLResponse)
async def personalization(request: Request, principal: Reader) -> Response:
    return await _personal(request, await _rt(request).system.look(principal.key))


@router.post("/settings/personalization")
async def save_personalization(request: Request, principal: Reader) -> Response:
    """Dark or light and the theme colour, for this user. With ``default``, for all users who
    chose none themselves too: read-write users only."""
    await verify_csrf(request)
    form = await request.form()
    mode, accent = str(form.get("mode", "")), str(form.get("accent", ""))
    if accent == "own":  # the hex field, not one of the colours to click
        accent = str(form.get("accent_own", ""))
    system = _rt(request).system
    try:
        look = Look(check_mode(mode), check_accent(accent))
    except ValueError as exc:
        return await _personal(request, Look(mode, accent), str(exc))
    await system.save_look(principal.key, look.mode, look.accent)
    if form.get("default") and principal.can_write():
        await system.save_default_look(look, principal.username)
        flash(request, "Saved, and made the default for all users.", "success")
    else:
        flash(request, "Saved.", "success")
    return RedirectResponse("/settings/personalization", 303)


# ------------------------------------------------------------------ logging
def _books(rt: Runtime) -> dict[str, Any]:
    """Each log, and the jobs, by the name of its field: see settings/logging.html."""
    return {"activity_days": rt.activity, "audit_days": rt.audit, "job_days": rt.jobs_kept}


async def _logging(request: Request, values: dict[str, str], error: str = "") -> Response:
    rt = _rt(request)
    return await _section(
        request,
        "settings/logging.html",
        error,
        **values,
        levels=LEVELS,
        max_days=MAX_RETENTION_DAYS,
        stats={name: await book.stats() for name, book in _books(rt).items()},
    )


@router.get("/settings/logging", response_class=HTMLResponse)
async def logging_settings(request: Request, _: Writer) -> Response:
    rt = _rt(request)
    values = {name: str(await book.retention_days()) for name, book in _books(rt).items()}
    return await _logging(request, values | {"log_level": rt.system.log_level})


@router.post("/settings/logging")
async def save_logging(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    rt = _rt(request)
    values = {"log_level": str(form.get("log_level", rt.system.log_level))}
    # How long to keep each. Without a field for it, that stays as it is.
    changes = []
    for name, book in _books(rt).items():
        kept = await book.retention_days()
        values[name] = str(form.get(name, kept))
        changes.append((book, kept, _number(values[name], -1)))
    try:
        for book, _kept, days in changes:
            book.check_days(days)
        await _save_system(rt, log_level=values["log_level"])
    except ValueError as exc:
        return await _logging(request, values, str(exc))
    entries = jobs = 0
    for book, kept, days in changes:
        if days != kept:
            deleted = await book.set_retention_days(days)
            if book is rt.jobs_kept:
                jobs = deleted
            else:
                entries += deleted
    more = f" {entries} old log entries deleted." if entries else ""
    more += f" {jobs} old jobs deleted." if jobs else ""
    flash(request, f"Settings saved.{more}", "success")
    return RedirectResponse("/settings/logging", 303)


# ------------------------------------------------------------------ session length
@router.post("/settings/auth/session")
async def save_session(request: Request, _: Writer) -> Response:
    """The Save of the Authentication page, see pages.py: the session length, and which local
    accounts may sign in."""
    await verify_csrf(request)
    form = await request.form()
    rt = _rt(request)
    hours = _number(str(form.get("session_hours", "")), 0)  # which is refused by save()
    try:
        await _save_system(rt, session_hours=hours)
        if mode := form.get("mode"):
            await rt.auth.set_local_auth_mode(LocalAuthMode(str(mode)))
        flash(request, "Settings saved.", "success")
    except (AuthError, ValueError) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings/auth", 303)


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
