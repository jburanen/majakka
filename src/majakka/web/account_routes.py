"""The settings of the signed-in user, opened from their name in the sidebar: their profile and
picture, their look, and what Majakka keeps about them. Every role has them."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from majakka.core.auth.models import Principal, Role
from majakka.core.profiles import ITEMS, MAX_AVATAR, MAX_EMAIL, MAX_NAME, Profiles
from majakka.core.runtime import Runtime
from majakka.core.system import (
    ACCENTS,
    CLOCKS,
    DATE_FORMATS,
    MODES,
    NUMBER_FORMATS,
    PLUGIN_VIEWS,
    Look,
    TimeFormat,
    check_accent,
    check_mode,
    check_number_format,
    check_plugin_view,
    check_time_format,
)
from majakka.web import render
from majakka.web.nav import ACCOUNT
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
PROFILE, LOOK, DATA = f"{ACCOUNT}/profile", f"{ACCOUNT}/personalization", f"{ACCOUNT}/data"


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _profiles(request: Request) -> Profiles:
    return _rt(request).profiles


async def _page(request: Request, template: str, error: str = "", **values: Any) -> Response:
    return await render(
        request,
        template,
        status_code=400 if error else 200,
        errors=[error] if error else [],
        **values,
    )


@router.get(ACCOUNT)
async def account(_: Reader) -> Response:
    return RedirectResponse(PROFILE, 303)


# ------------------------------------------------------------------ profile
async def _profile(
    request: Request, principal: Principal, values: dict[str, Any], error: str = ""
) -> Response:
    return await _page(
        request,
        "account/profile.html",
        error,
        **values,
        learned=await _profiles(request).learned(principal.key),
        org=_rt(request).organization,
        max_name=MAX_NAME,
        max_email=MAX_EMAIL,
        max_avatar=MAX_AVATAR,
    )


@router.get(PROFILE, response_class=HTMLResponse)
async def profile(request: Request, principal: Reader) -> Response:
    mine = await _profiles(request).of(principal)
    values = {
        "display_name": mine.own_name,
        "email": mine.own_email,
        "keep_learned": mine.keep_learned,
    }
    return await _profile(request, principal, values)


@router.post(PROFILE)
async def save_profile(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    name, email = str(form.get("display_name", "")), str(form.get("email", ""))
    keep = form.get("keep_learned", "1") != "0"
    org = _rt(request).organization
    try:
        if email.strip() and not org.email_allowed(email):
            raise ValueError(f"Enter an email address at {org.allowed_text()}; or leave it empty.")
        await _profiles(request).save(principal, name, email, keep)
    except ValueError as exc:
        values = {"display_name": name, "email": email, "keep_learned": keep}
        return await _profile(request, principal, values, str(exc))
    flash(request, "Saved.", "success")
    return RedirectResponse(PROFILE, 303)


# ------------------------------------------------------------------ picture
@router.post(f"{ACCOUNT}/avatar")
async def upload_avatar(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    form = await request.form()
    upload = form.get("file")
    data = await upload.read(MAX_AVATAR + 1) if isinstance(upload, UploadFile) else b""
    try:
        await _profiles(request).set_avatar(principal.key, data)
    except ValueError as exc:
        flash(request, str(exc), "error")
    else:
        flash(request, "Picture saved.", "success")
    return RedirectResponse(f"{PROFILE}#picture", 303)


@router.post(f"{ACCOUNT}/avatar/delete")
async def delete_avatar(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    await _profiles(request).forget(principal.key, ("avatar",))
    flash(request, "Picture deleted.", "success")
    return RedirectResponse(f"{PROFILE}#picture", 303)


@router.get(f"{ACCOUNT}/avatar")
async def avatar(request: Request, principal: Reader) -> Response:
    """The user's own picture. Its address changes with it, so browsers may keep it."""
    found = await _profiles(request).avatar(principal.key)
    if found is None:
        raise HTTPException(404, "no picture")
    data, media_type = found
    return Response(
        data,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


# ------------------------------------------------------------------ personalization
async def _look(
    request: Request,
    principal: Principal,
    look: Look,
    times: TimeFormat,
    numbers: str,
    view: str,
    error: str = "",
) -> Response:
    system = _rt(request).system
    own = await system.preference(principal.key, "look")
    return await _page(
        request,
        "account/personalization.html",
        error,
        mode=look.mode,
        accent=look.accent,
        modes=MODES,
        accents=ACCENTS,
        chosen_times=times,
        date_formats=DATE_FORMATS,
        clocks=CLOCKS,
        chosen_numbers=numbers,
        number_formats={k: f.write(1234567.89) for k, f in NUMBER_FORMATS.items()},
        chosen_view=view,
        plugin_views=PLUGIN_VIEWS,
        default=system.default_look,
        own=isinstance(own, dict),
    )


@router.get(LOOK, response_class=HTMLResponse)
async def personalization(request: Request, principal: Reader) -> Response:
    system = _rt(request).system
    look, times = await system.look(principal.key), await system.time_format(principal.key)
    numbers, view = (
        await system.number_format(principal.key),
        await system.plugin_view(principal.key),
    )
    return await _look(request, principal, look, times, numbers, view)


@router.post(LOOK)
async def save_personalization(request: Request, principal: Reader) -> Response:
    """The look, the view of plugins, and how dates, times and numbers are written, for this
    user. With ``usual``: the default look again, which for all is on the General page of
    Settings."""
    await verify_csrf(request)
    form = await request.form()
    if form.get("usual"):
        await _profiles(request).forget(principal.key, ("look",))
        flash(request, "You have the default look again.", "success")
        return RedirectResponse(LOOK, 303)
    mode, accent = str(form.get("mode", "")), str(form.get("accent", ""))
    if accent == "own":  # the hex field, not one of the colours to click
        accent = str(form.get("accent_own", ""))
    system = _rt(request).system
    now = await system.time_format(principal.key)
    times = TimeFormat(str(form.get("date_format", now.date)), str(form.get("clock", now.clock)))
    numbers = str(form.get("number_format", await system.number_format(principal.key)))
    view = str(form.get("plugin_view", await system.plugin_view(principal.key)))
    try:
        look = Look(check_mode(mode), check_accent(accent))
        chosen = check_time_format(times.date, times.clock)
        check_number_format(numbers)
        check_plugin_view(view)
    except ValueError as exc:
        return await _look(request, principal, Look(mode, accent), times, numbers, view, str(exc))
    # Who only changes something else keeps following the default look.
    if look != await system.look(principal.key):
        await system.save_look(principal.key, look.mode, look.accent)
    await system.save_time_format(principal.key, chosen)
    await system.save_number_format(principal.key, numbers)
    await system.save_plugin_view(principal.key, view)
    flash(request, "Saved.", "success")
    return RedirectResponse(LOOK, 303)


# ------------------------------------------------------------------ data
@router.get(DATA, response_class=HTMLResponse)
async def data(request: Request, principal: Reader) -> Response:
    profiles = _profiles(request)
    return await _page(
        request,
        "account/data.html",
        stored=await profiles.stored(principal.key),
        keep_learned=(await profiles.of(principal)).keep_learned,
    )


@router.post(f"{DATA}/delete")
async def forget_all(request: Request, principal: Reader) -> Response:
    await verify_csrf(request)
    await _profiles(request).forget(principal.key)
    flash(request, "Deleted everything Majakka kept about you.", "success")
    return RedirectResponse(DATA, 303)


@router.post(DATA + "/{item}/delete")
async def forget(request: Request, item: str, principal: Reader) -> Response:
    await verify_csrf(request)
    if item not in ITEMS:
        raise HTTPException(404, "nothing such is kept")
    await _profiles(request).forget(principal.key, (item,))
    flash(request, "Deleted.", "success")
    return RedirectResponse(DATA, 303)
