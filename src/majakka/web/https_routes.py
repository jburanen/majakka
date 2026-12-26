"""Settings → HTTPS: the certificate with which Majakka serves HTTPS itself."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from majakka.core.auth.models import Principal, Role
from majakka.core.auth.urls import parse_origin
from majakka.core.tls import MAX_FILE, WARN_DAYS, TlsService, read_identity
from majakka.web import render
from majakka.web.security import PEER_KEY, flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Admin = Annotated[Principal, Depends(require_page(Role.ADMINISTRATOR))]
PAGE = "/settings/https"


def _service(request: Request) -> TlsService:
    return request.app.state.runtime.tls  # type: ignore[no-any-return]


def _https_address(request: Request) -> str:
    """Where this request reached Majakka over https, or "" if it did not."""
    if request.scope["scheme"] != "https":
        return ""
    return parse_origin(f"https://{request.headers.get('host', '')}") or ""


def _through_proxy(request: Request) -> bool:
    """Whether a reverse proxy says that it got this request over https. Only to show, as anyone
    can send this header."""
    return ",".join(request.headers.getlist("x-forwarded-proto")).rpartition(",")[2].strip() == (
        "https"
    )


async def _page(request: Request, error: str = "") -> Response:
    return await render(
        request,
        "settings/https.html",
        status_code=400 if error else 200,
        errors=[error] if error else [],
        tls=_service(request),
        warn_days=WARN_DAYS,
        address=_https_address(request),
        proxied=_through_proxy(request),
        proxy_trusted=request.app.state.runtime.proxies.trusts(request.scope.get(PEER_KEY) or ""),
    )


@router.get(PAGE, response_class=HTMLResponse)
async def https(request: Request, _: Admin) -> Response:
    return await _page(request)


async def _given(form: Any, name: str) -> bytes:
    """The chosen file, or else what was pasted."""
    upload = form.get(f"{name}_file")
    if isinstance(upload, UploadFile) and (data := await upload.read(MAX_FILE + 1)):
        return data
    return str(form.get(name, "")).encode()


@router.post(PAGE)
async def save_https(request: Request, _: Admin) -> Response:
    await verify_csrf(request)
    form = await request.form()
    try:
        identity = await asyncio.to_thread(
            read_identity,
            await _given(form, "certificate"),
            await _given(form, "key"),
            str(form.get("passphrase", "")),
        )
        await _service(request).save(identity)
    except ValueError as exc:
        return await _page(request, str(exc))
    flash(request, "Certificate saved.", "success")
    return RedirectResponse(PAGE, 303)


@router.post(PAGE + "/delete")
async def delete_https(request: Request, _: Admin) -> Response:
    await verify_csrf(request)
    try:
        await _service(request).remove()
    except ValueError as exc:
        return await _page(request, str(exc))
    flash(request, "Certificate deleted. Majakka no longer serves HTTPS.", "success")
    return RedirectResponse(PAGE, 303)


@router.post(PAGE + "/redirect")
async def redirect_to_https(request: Request, _: Admin) -> Response:
    """Only from an https address, which it then sends people to: so that one works."""
    await verify_csrf(request)
    on = "redirect" in await request.form()
    address = _https_address(request)
    if on and not (address and _service(request).listening):
        return await _page(request, "Open Majakka over HTTPS first, and turn this on there.")
    await _service(request).set_redirect(address if on else "")
    flash(request, "Settings saved.", "success")
    return RedirectResponse(PAGE, 303)
