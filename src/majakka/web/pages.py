"""Settings pages."""

from __future__ import annotations

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.auth.providers import SPECS, authentik
from majakka.core.auth.service import AuthError, LocalAuthMode
from majakka.core.system import MAX_SESSION_HOURS
from majakka.web import render
from majakka.web.authentik_guide import connect_page, connect_submit, guide_form, guide_submit
from majakka.web.provider_forms import (
    blueprint_response,
    choose_method,
    handle_provider_post,
    provider_form,
)
from majakka.web.security import flash, require_page, sign_in, verify_csrf

router = APIRouter(include_in_schema=False)
Admin = Annotated[Principal, Depends(require_page(Role.ADMINISTRATOR))]


def _rt(request: Request) -> Any:
    return request.app.state.runtime


# ------------------------------------------------------------------ auth settings
@router.get("/settings/auth", response_class=HTMLResponse)
async def auth_settings(request: Request, _: Admin) -> Response:
    auth = _rt(request).auth
    providers = await auth.list_providers()
    return await render(
        request,
        "settings/auth.html",
        providers=providers,
        mappings={p.id: auth.mapping(p) for p in providers},
        unfinished={p.id for p in providers if authentik.unfinished(p)},
        specs=SPECS,
        users=await auth.list_local_users(),
        local_mode=(await auth.local_auth_mode()).value,
        has_external=await auth.has_external_provider(),
        session_hours=_rt(request).system.session_hours,
        max_hours=MAX_SESSION_HOURS,
    )


@router.post("/settings/auth/local-mode")
async def set_local_mode(request: Request, _: Admin) -> Response:
    await verify_csrf(request)
    form = await request.form()
    try:
        await _rt(request).auth.set_local_auth_mode(LocalAuthMode(str(form.get("mode"))))
        flash(request, "Local sign-in setting saved.", "success")
    except (AuthError, ValueError) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings/auth", 303)


@router.get("/settings/auth/add", response_class=HTMLResponse)
async def add_login_method(request: Request, _: Admin, type: str | None = None) -> Response:
    return await choose_method(request, mode="settings", type_=type)


@router.get("/settings/auth/authentik", response_class=HTMLResponse)
async def authentik_guide(request: Request, _: Admin, type: str = "saml") -> Response:
    return await guide_form(request, mode="settings", type_=type)


@router.post("/settings/auth/authentik")
async def authentik_guide_submit(request: Request, _: Admin) -> Response:
    return await guide_submit(request, mode="settings")


@router.get("/settings/auth/providers/new", response_class=HTMLResponse)
async def new_provider(
    request: Request, _: Admin, type: str, preset: str | None = None, advanced: bool = False
) -> Response:
    return await provider_form(
        request, mode="settings", type_=type, preset_id=preset, advanced=advanced
    )


@router.post("/settings/auth/providers/new")
async def create_provider(request: Request, _: Admin) -> Response:
    return await handle_provider_post(request, mode="settings", record=None)


async def _record(request: Request, provider_id: int) -> Any:
    rec = await _rt(request).auth.get_provider(provider_id)
    if rec is None:
        raise HTTPException(404, "login method not found")
    return rec


@router.get("/settings/auth/providers/{provider_id}", response_class=HTMLResponse)
async def edit_provider(request: Request, provider_id: int, _: Admin) -> Response:
    return await provider_form(request, mode="settings", record=await _record(request, provider_id))


@router.post("/settings/auth/providers/{provider_id}")
async def update_provider(request: Request, provider_id: int, _: Admin) -> Response:
    return await handle_provider_post(
        request, mode="settings", record=await _record(request, provider_id)
    )


@router.get("/settings/auth/providers/{provider_id}/connect", response_class=HTMLResponse)
async def provider_connect(request: Request, provider_id: int, _: Admin) -> Response:
    return await connect_page(request, await _record(request, provider_id), mode="settings")


@router.post("/settings/auth/providers/{provider_id}/connect")
async def provider_connect_submit(request: Request, provider_id: int, _: Admin) -> Response:
    return await connect_submit(request, await _record(request, provider_id), mode="settings")


@router.get("/settings/auth/providers/{provider_id}/authentik-blueprint")
async def provider_blueprint(request: Request, provider_id: int, _: Admin) -> Response:
    return blueprint_response(_rt(request), await _record(request, provider_id))


@router.post("/settings/auth/providers/{provider_id}/delete")
async def delete_provider(request: Request, provider_id: int, _: Admin) -> Response:
    await verify_csrf(request)
    rec = await _record(request, provider_id)
    await _rt(request).auth.delete_provider(provider_id)
    flash(request, f"Deleted login method {rec.name!r}.", "success")
    return RedirectResponse("/settings/auth", 303)


# ------------------------------------------------------------------ local users
@router.post("/settings/auth/users")
async def create_user(request: Request, _: Admin) -> Response:
    await verify_csrf(request)
    form = await request.form()
    try:
        await _rt(request).auth.create_local_user(
            str(form.get("username", "")),
            str(form.get("password", "")),
            Role.from_label(str(form.get("role", "read-only"))),
            display_name=str(form.get("display_name", "")),
            break_glass="break_glass" in form,
        )
        flash(request, "Local user created.", "success")
    except (AuthError, ValueError) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings/auth", 303)


@router.get("/settings/auth/users/{username}", response_class=HTMLResponse)
async def edit_user(request: Request, username: str, _: Admin) -> Response:
    user = await _rt(request).auth.get_local_user(username)
    if user is None:
        raise HTTPException(404, "user not found")
    return await render(request, "settings/local_user.html", user=user)


@router.post("/settings/auth/users/{username}")
async def update_user(request: Request, username: str, who: Admin) -> Response:
    await verify_csrf(request)
    form = await request.form()
    password = str(form.get("password", "")) or None
    try:
        await _rt(request).auth.update_local_user(
            username,
            role=Role.from_label(str(form.get("role", "read-only"))),
            disabled="disabled" in form,
            break_glass="break_glass" in form,
            password=password,
        )
        if password and who.provider == "local" and who.username == username:
            # A new password ends the sessions of the account, but not the one it was set in.
            sign_in(request, who.model_copy(update={"auth_time": time.time()}))
        flash(request, f"Saved {username}.", "success")
    except (AuthError, ValueError) as exc:
        flash(request, str(exc), "error")
        return RedirectResponse(f"/settings/auth/users/{username}", 303)
    return RedirectResponse("/settings/auth", 303)


@router.post("/settings/auth/users/{username}/delete")
async def delete_user(request: Request, username: str, _: Admin) -> Response:
    await verify_csrf(request)
    try:
        await _rt(request).auth.delete_local_user(username)
        flash(request, f"Deleted {username}.", "success")
    except AuthError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings/auth", 303)
