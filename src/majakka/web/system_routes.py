"""System settings page. Read-write only."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.proxies import ProxyMode, ProxyService
from majakka.web import render
from majakka.web.security import (
    PEER_KEY,
    client_address,
    flash,
    require_page,
    verify_csrf,
)

router = APIRouter(include_in_schema=False)
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]


def _proxies(request: Request) -> ProxyService:
    return request.app.state.runtime.proxies  # type: ignore[no-any-return]


async def _page(request: Request, mode: str, listed: str, error: str = "") -> Response:
    proxies = _proxies(request)
    peer = request.scope.get(PEER_KEY) or "unknown"
    return await render(
        request,
        "settings/system.html",
        status_code=400 if error else 200,
        mode=mode,
        listed=listed,
        errors=[error] if error else [],
        peer=peer,
        client=client_address(request),
        forwarded="x-forwarded-for" in request.headers,
        trusted=proxies.trusts(peer),
    )


@router.get("/settings/system", response_class=HTMLResponse)
async def system_settings(request: Request, _: Writer) -> Response:
    proxies = _proxies(request)
    return await _page(request, proxies.mode.value, "\n".join(proxies.listed))


@router.post("/settings/system/proxies")
async def save_proxies(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    mode, listed = str(form.get("mode", "")), str(form.get("proxies", ""))
    if mode not in set(ProxyMode):
        return await _page(request, mode, listed, "Choose which proxies to trust.")
    entries = listed.replace(",", " ").split() if mode == ProxyMode.LISTED else []
    try:
        await _proxies(request).save(ProxyMode(mode), entries)
    except ValueError as exc:
        return await _page(request, mode, listed, str(exc))
    flash(request, "Reverse proxy setting saved.", "success")
    return RedirectResponse("/settings/system", 303)
