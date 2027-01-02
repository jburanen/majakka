"""The sections of Settings: general, logging, host credentials and reverse proxy. For
administrators, except host credentials: those are logins of hosts, which operators manage.
What each user chooses for themselves is in account_routes.py."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from majakka.core.auth.models import Principal, Role
from majakka.core.auth.service import AuthError, LocalAuthMode
from majakka.core.inventory import HostError
from majakka.core.logbook import MAX_RETENTION_DAYS
from majakka.core.organization import MAIL_LABELS, MAX_LOGO
from majakka.core.proxies import ProxyMode
from majakka.core.runtime import Runtime
from majakka.core.schedule import DEFAULT_CRON, MIN_MINUTES, explain_cron, time_zones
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
    SWITCH,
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
Admin = Annotated[Principal, Depends(require_page(Role.ADMINISTRATOR))]
Operator = Annotated[Principal, Depends(require_page(Role.OPERATOR))]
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


@router.get("/schedule/explain")
async def explain_schedule(_: Reader, cron: Annotated[str, Query(max_length=200)]) -> Response:
    """A schedule in words, for the hint below a field that has one in crontab format."""
    try:
        return JSONResponse({"ok": True, "text": explain_cron(cron)})
    except ValueError as exc:
        return JSONResponse({"ok": False, "text": str(exc)})


@router.get("/settings")
async def settings(principal: Operator) -> Response:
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
        "os_releases": "on" if system.os_releases else "off",
        "plugin_updates": "on" if system.plugin_updates else "off",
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
        switch=SWITCH,
        icons=sorted(_rt(request).my_icons.all().items()),
    )


def _default_look(form: Any) -> Look:
    """The look for all users, from the User defaults of Organization. Raises ValueError."""
    accent = str(form.get("default_accent", ""))
    if accent == "own":  # the hex field, not one of the colours to click
        accent = str(form.get("default_accent_own", ""))
    return Look(check_mode(str(form.get("default_mode", ""))), check_accent(accent))


GENERAL = (
    "title",
    "subtitle",
    "host_refresh",
    "time_zone",
    "ping_interval",
    "map_tiles",
    "map_style",
    "os_releases",
    "plugin_updates",
)


@router.get("/settings/general", response_class=HTMLResponse)
async def general(request: Request, _: Admin) -> Response:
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
            "os_releases": "on" if system.os_releases else "off",
            "plugin_updates": "on" if system.plugin_updates else "off",
        },
    )


@router.post("/settings/general")
async def save_general(request: Request, _: Admin) -> Response:
    await verify_csrf(request)
    form = await request.form()
    values = {name: str(form.get(name, "")) for name in GENERAL}
    # The buttons always send one. Without: as it is.
    values["ping_interval"] = values["ping_interval"] or str(_rt(request).system.ping_interval)
    values["map_style"] = values["map_style"] or _rt(request).system.map_style
    now = "on" if _rt(request).system.os_releases else "off"
    values["os_releases"] = values["os_releases"] or now
    now = "on" if _rt(request).system.plugin_updates else "off"
    values["plugin_updates"] = values["plugin_updates"] or now
    try:
        await _save_system(_rt(request), **values)
    except ValueError as exc:
        return await _general(request, values, str(exc))
    flash(request, "Settings saved.", "success")
    return RedirectResponse("/settings/general", 303)


# ------------------------------------------------------------------ organization
ORGANIZATION = "/settings/organization"


async def _organization(request: Request, values: dict[str, str], error: str = "") -> Response:
    org = _rt(request).organization
    return await _section(
        request,
        "settings/organization.html",
        error,
        **values,
        modes=MODES,
        accents=ACCENTS,
        mail_labels=MAIL_LABELS,
        served_domain=org.served_domain,
        logo=org.logo,
        max_logo=MAX_LOGO,
    )


@router.get(ORGANIZATION, response_class=HTMLResponse)
async def organization(request: Request, _: Admin) -> Response:
    rt = _rt(request)
    org = rt.organization
    return await _organization(
        request,
        {
            "default_mode": rt.system.mode,
            "default_accent": rt.system.accent,
            "mail_mode": org.mail_mode.value,
            "mail_domains": ", ".join(org.mail_domains),
        },
    )


@router.post(ORGANIZATION)
async def save_organization(request: Request, principal: Admin) -> Response:
    await verify_csrf(request)
    form = await request.form()
    rt = _rt(request)
    org = rt.organization
    mode = str(form.get("mail_mode", org.mail_mode.value))
    domains = str(form.get("mail_domains", ", ".join(org.mail_domains)))
    values = {"mail_mode": mode, "mail_domains": domains}
    values |= {"default_mode": rt.system.mode, "default_accent": rt.system.accent}
    try:
        look = _default_look(form)
    except ValueError as exc:
        return await _organization(request, values, str(exc))
    values |= {"default_mode": look.mode, "default_accent": look.accent}
    try:
        await org.save_mail(mode, domains, principal.username)
    except ValueError as exc:
        return await _organization(request, values, str(exc))
    if look != rt.system.default_look:
        await rt.system.save_default_look(look, principal.username)
    flash(request, "Settings saved.", "success")
    return RedirectResponse(ORGANIZATION, 303)


@router.post(ORGANIZATION + "/logo")
async def upload_logo(request: Request, principal: Admin) -> Response:
    await verify_csrf(request)
    form = await request.form()
    upload = form.get("file")
    data = await upload.read(MAX_LOGO + 1) if isinstance(upload, UploadFile) else b""
    try:
        await _rt(request).organization.set_logo(data, principal.username)
    except ValueError as exc:
        flash(request, str(exc), "error")
    else:
        flash(request, "Logo saved.", "success")
    return RedirectResponse(ORGANIZATION + "#logo", 303)


@router.post(ORGANIZATION + "/logo/delete")
async def delete_logo(request: Request, principal: Admin) -> Response:
    await verify_csrf(request)
    await _rt(request).organization.delete_logo(principal.username)
    flash(request, "Logo deleted.", "success")
    return RedirectResponse(ORGANIZATION + "#logo", 303)


@router.get("/org/logo")
async def logo(request: Request, _: Reader) -> Response:
    """For every signed-in user, in the sidebar. Its address changes with it."""
    found = _rt(request).organization.logo
    if found is None:
        raise HTTPException(404, "no logo")
    return Response(
        found.data,
        media_type=found.media_type,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        },
    )


# ------------------------------------------------------------------ logging
def _books(rt: Runtime) -> dict[str, Any]:
    """Each log, and the jobs, by the name of its field: see settings/logging.html."""
    return {
        "activity_days": rt.activity,
        "audit_days": rt.audit,
        "exception_days": rt.exceptions,
        "job_days": rt.jobs_kept,
    }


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
async def logging_settings(request: Request, _: Admin) -> Response:
    rt = _rt(request)
    values = {name: str(await book.retention_days()) for name, book in _books(rt).items()}
    return await _logging(request, values | {"log_level": rt.system.log_level})


@router.post("/settings/logging")
async def save_logging(request: Request, _: Admin) -> Response:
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
async def save_session(request: Request, _: Admin) -> Response:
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


# ------------------------------------------------------------------ host credentials
@router.get("/settings/domain-accounts", response_class=HTMLResponse)
async def domain_accounts(request: Request, _: Operator) -> Response:
    accounts = _rt(request).domains.all()
    return await _section(request, "settings/domain_accounts.html", accounts=accounts)


@router.post("/settings/domain-accounts")
async def change_domain_password(request: Request, _: Operator) -> Response:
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
async def proxy(request: Request, _: Admin) -> Response:
    proxies = _rt(request).proxies
    return await _proxy(request, proxies.mode.value, "\n".join(proxies.listed))


@router.post("/settings/proxy")
async def save_proxies(request: Request, _: Admin) -> Response:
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
