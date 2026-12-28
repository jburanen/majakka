"""Drawers: the forms that slide in over a page. See static/drawer.js.

A drawer has an address of its own, such as /hosts/web-01/edit or /drawers/msft_dns/zone. The
script asks for it with a header and gets the contents. A browser that goes there gets the page
that it is over, with the drawer in the address: ?drawer=/hosts/web-01/edit.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from majakka.web import column_choices, templates
from majakka.web.security import csrf_token, current_principal, flash_toasts

HEADER = "X-Majakka-Drawer"  # in the request, and in every answer that is a drawer
PARAM = "drawer"  # in the address of a page


def wanted(request: Request) -> bool:
    return HEADER in request.headers


def over(page: str, request: Request) -> RedirectResponse:
    """To the page, with the drawer that was asked for open."""
    here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"{page}?{urlencode({PARAM: here})}", 303)


async def fragment(
    request: Request, template: str, status_code: int = 200, **ctx: Any
) -> HTMLResponse:
    """Not render(): that would use up messages meant for the next full page."""
    rt = request.app.state.runtime
    principal = await current_principal(request)
    return templates.TemplateResponse(
        request,
        template,
        {
            "principal": principal,
            "brand": rt.system,
            "csrf": csrf_token(request),
            "plugin_icons": rt.plugin_icons.all(),
            "column_choices": await column_choices(rt.db, principal) if principal else {},
            **ctx,
        },
        status_code=status_code,
        headers={HEADER: "1", "Cache-Control": "no-store"},
    )


async def go(request: Request, url: str) -> Response:
    """After a form in a drawer of Majakka itself was saved. To its next step if ``url`` is another
    drawer, with the messages so far. If it is a page, the drawer closes and the page where it is
    loads again, with the messages."""
    if not wanted(request):
        return RedirectResponse(url, 303)
    if urlsplit(url).path.count("/") > 1:
        principal = await current_principal(request)
        toasts = flash_toasts(request, principal) if principal else []
        messages = [{"id": t.id, "level": t.level, "message": t.message} for t in toasts]
        return JSONResponse({"drawer": url, "messages": messages})
    return JSONResponse({"done": True})
