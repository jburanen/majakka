"""Dashboard and settings pages."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.auth.providers import SPECS
from majakka.core.auth.service import AuthError, LocalAuthMode
from majakka.web import render
from majakka.web.provider_forms import blueprint_response, handle_provider_post, provider_form
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]


def _rt(request: Request) -> Any:
    return request.app.state.runtime


@router.get("/", response_class=HTMLResponse)
async def index(request: Request, _: Reader) -> Response:
    return await render(request, "index.html", runtime=_rt(request))


# ------------------------------------------------------------------ auth settings
@router.get("/settings/auth", response_class=HTMLResponse)
async def auth_settings(request: Request, _: Writer) -> Response:
    auth = _rt(request).auth
    return await render(
        request,
        "settings/auth.html",
        providers=await auth.list_providers(),
        specs=SPECS,
        users=await auth.list_local_users(),
        local_mode=(await auth.local_auth_mode()).value,
        has_external=await auth.has_external_provider(),
    )


@router.post("/settings/auth/local-mode")
async def set_local_mode(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    try:
        await _rt(request).auth.set_local_auth_mode(LocalAuthMode(str(form.get("mode"))))
        flash(request, "Local sign-in setting saved.", "success")
    except (AuthError, ValueError) as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings/auth", 303)


@router.get("/settings/auth/providers/new", response_class=HTMLResponse)
async def new_provider(
    request: Request, _: Writer, type: str, preset: str | None = None
) -> Response:
    return await provider_form(request, mode="settings", type_=type, preset_id=preset)


@router.post("/settings/auth/providers/new")
async def create_provider(request: Request, _: Writer) -> Response:
    return await handle_provider_post(request, mode="settings", record=None)


async def _record(request: Request, provider_id: int) -> Any:
    rec = await _rt(request).auth.get_provider(provider_id)
    if rec is None:
        raise HTTPException(404, "login method not found")
    return rec


@router.get("/settings/auth/providers/{provider_id}", response_class=HTMLResponse)
async def edit_provider(request: Request, provider_id: int, _: Writer) -> Response:
    return await provider_form(request, mode="settings", record=await _record(request, provider_id))


@router.post("/settings/auth/providers/{provider_id}")
async def update_provider(request: Request, provider_id: int, _: Writer) -> Response:
    return await handle_provider_post(
        request, mode="settings", record=await _record(request, provider_id)
    )


@router.get("/settings/auth/providers/{provider_id}/authentik-blueprint")
async def provider_blueprint(request: Request, provider_id: int, _: Writer) -> Response:
    return blueprint_response(_rt(request), await _record(request, provider_id))


@router.post("/settings/auth/providers/{provider_id}/delete")
async def delete_provider(request: Request, provider_id: int, _: Writer) -> Response:
    await verify_csrf(request)
    rec = await _record(request, provider_id)
    await _rt(request).auth.delete_provider(provider_id)
    flash(request, f"Deleted login method {rec.name!r}.", "success")
    return RedirectResponse("/settings/auth", 303)


# ------------------------------------------------------------------ local users
@router.post("/settings/auth/users")
async def create_user(request: Request, _: Writer) -> Response:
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
async def edit_user(request: Request, username: str, _: Writer) -> Response:
    user = await _rt(request).auth.get_local_user(username)
    if user is None:
        raise HTTPException(404, "user not found")
    return await render(request, "settings/local_user.html", user=user)


@router.post("/settings/auth/users/{username}")
async def update_user(request: Request, username: str, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    try:
        await _rt(request).auth.update_local_user(
            username,
            role=Role.from_label(str(form.get("role", "read-only"))),
            disabled="disabled" in form,
            break_glass="break_glass" in form,
            password=str(form.get("password", "")) or None,
        )
        flash(request, f"Saved {username}.", "success")
    except (AuthError, ValueError) as exc:
        flash(request, str(exc), "error")
        return RedirectResponse(f"/settings/auth/users/{username}", 303)
    return RedirectResponse("/settings/auth", 303)


@router.post("/settings/auth/users/{username}/delete")
async def delete_user(request: Request, username: str, _: Writer) -> Response:
    await verify_csrf(request)
    try:
        await _rt(request).auth.delete_local_user(username)
        flash(request, f"Deleted {username}.", "success")
    except AuthError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings/auth", 303)
