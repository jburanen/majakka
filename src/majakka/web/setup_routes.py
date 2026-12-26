"""First-run wizard.

Gated by a one-time setup token printed to the container log, so nobody who
merely reaches a fresh instance can claim it. Steps:
  1. setup token  2. local break-glass administrator  3. choose a login method
  4. configure it (or skip: local accounts only)  5. finish
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Role
from majakka.core.auth.providers import ProviderType, authentik
from majakka.core.auth.service import AuthError
from majakka.web import render
from majakka.web.authentik_guide import connect_page, connect_submit, guide_form, guide_submit
from majakka.web.provider_forms import (
    blueprint_info,
    blueprint_response,
    choose_method,
    endpoints,
    handle_provider_post,
    provider_form,
)
from majakka.web.security import flash, verify_csrf

router = APIRouter(prefix="/setup", include_in_schema=False)


def _rt(request: Request) -> Any:
    return request.app.state.runtime


def _gate(request: Request) -> Response | None:
    """Redirect away unless setup is pending and the token was entered."""
    if _rt(request).auth.setup_complete:
        return RedirectResponse("/", 303)
    if not request.session.get("setup_ok"):
        return RedirectResponse("/setup", 303)
    return None


@router.get("", response_class=HTMLResponse)
async def setup_start(request: Request) -> Response:
    if _rt(request).auth.setup_complete:
        return RedirectResponse("/", 303)
    if request.session.get("setup_ok"):
        return RedirectResponse("/setup/admin", 303)
    return await render(request, "setup/token.html")


@router.post("")
async def setup_token(request: Request) -> Response:
    await verify_csrf(request)
    rt = _rt(request)
    if rt.auth.setup_complete:
        return RedirectResponse("/", 303)
    form = await request.form()
    if not rt.auth.check_setup_token(str(form.get("token", ""))):
        flash(request, "That setup token is not valid. Find it in the container log.", "error")
        return RedirectResponse("/setup", 303)
    request.session["setup_ok"] = True
    return RedirectResponse("/setup/admin", 303)


@router.get("/admin", response_class=HTMLResponse)
async def setup_admin(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    if await _rt(request).auth.list_local_users():
        return RedirectResponse("/setup/method", 303)
    return await render(request, "setup/admin.html", username="admin", display_name="")


@router.post("/admin")
async def setup_admin_submit(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    await verify_csrf(request)
    form = await request.form()
    username = str(form.get("username", ""))
    display_name = str(form.get("display_name", ""))
    password = str(form.get("password", ""))
    if password != str(form.get("password_confirm", "")):
        return await render(
            request,
            "setup/admin.html",
            status_code=400,
            username=username,
            display_name=display_name,
            errors=["The passwords do not match."],
        )
    try:
        await _rt(request).auth.create_local_user(
            username, password, Role.ADMINISTRATOR, display_name=display_name, break_glass=True
        )
    except AuthError as exc:
        return await render(
            request,
            "setup/admin.html",
            status_code=400,
            username=username,
            display_name=display_name,
            errors=[str(exc)],
        )
    return RedirectResponse("/setup/method", 303)


@router.get("/method", response_class=HTMLResponse)
async def setup_method(request: Request, type: str | None = None) -> Response:
    if redirect := _gate(request):
        return redirect
    return await choose_method(request, mode="setup", type_=type)


@router.get("/authentik", response_class=HTMLResponse)
async def setup_authentik(request: Request, type: str = "saml") -> Response:
    if redirect := _gate(request):
        return redirect
    return await guide_form(request, mode="setup", type_=type)


@router.post("/authentik")
async def setup_authentik_submit(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    return await guide_submit(request, mode="setup")


async def _chosen(request: Request) -> Any:
    """The login method configured in this wizard run, or None."""
    pid = request.session.get("setup_provider")
    return await _rt(request).auth.get_provider(int(pid)) if pid else None


@router.get("/authentik/connect", response_class=HTMLResponse)
async def setup_connect(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    record = await _chosen(request)
    if record is None:
        return RedirectResponse("/setup/method", 303)
    return await connect_page(request, record, mode="setup")


@router.post("/authentik/connect")
async def setup_connect_submit(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    record = await _chosen(request)
    if record is None:
        return RedirectResponse("/setup/method", 303)
    return await connect_submit(request, record, mode="setup")


@router.get("/provider", response_class=HTMLResponse)
async def setup_provider(
    request: Request, type: str, preset: str | None = None, advanced: bool = False
) -> Response:
    if redirect := _gate(request):
        return redirect
    return await provider_form(
        request, mode="setup", type_=type, preset_id=preset, advanced=advanced
    )


@router.post("/provider")
async def setup_provider_submit(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    return await handle_provider_post(request, mode="setup", record=None)


@router.get("/finish", response_class=HTMLResponse)
async def setup_finish(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    rt = _rt(request)
    provider = await _chosen(request)
    urls: dict[str, str] = {}
    blueprint = None
    unfinished = provider is not None and authentik.unfinished(provider)
    if provider is not None:
        if not authentik.supports(provider.type, provider.preset):
            urls = endpoints(rt.auth.base_url, ProviderType(provider.type), provider.id)
        elif authentik.incomplete(provider) and not unfinished:  # made with the advanced form
            blueprint = blueprint_info(rt, provider, "/setup/authentik-blueprint", setup=True)
    return await render(
        request,
        "setup/finish.html",
        users=await rt.auth.list_local_users(),
        provider=provider,
        provider_urls=urls,
        blueprint=blueprint,
        unfinished=unfinished,
    )


@router.get("/authentik-blueprint")
async def setup_blueprint(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    provider = await _chosen(request)
    if provider is None:
        raise HTTPException(404, "no login method configured yet")
    return blueprint_response(_rt(request), provider)


@router.post("/finish")
async def setup_finish_submit(request: Request) -> Response:
    if redirect := _gate(request):
        return redirect
    await verify_csrf(request)
    try:
        await _rt(request).auth.complete_setup()
    except AuthError as exc:
        flash(request, str(exc), "error")
        return RedirectResponse("/setup/admin", 303)
    request.session.clear()
    flash(request, "Setup is complete. Sign in to continue.", "success")
    return RedirectResponse("/login", 303)
