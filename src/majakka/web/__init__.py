"""Server-rendered web UI (Jinja templates)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from majakka import __version__
from majakka.core.auth.models import Role
from majakka.web.security import csrf_token, current_principal, pop_flashes

WEB_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=WEB_DIR / "templates")
templates.env.globals["Role"] = Role


async def render(
    request: Request, template: str, status_code: int = 200, **ctx: Any
) -> HTMLResponse:
    rt = request.app.state.runtime
    principal = await current_principal(request) if rt.auth.setup_complete else None
    show_idp_nudge = bool(
        principal and principal.can_write() and not await rt.auth.has_external_provider()
    )
    return templates.TemplateResponse(
        request,
        template,
        {
            "version": __version__,
            "principal": principal,
            "flashes": pop_flashes(request),
            "csrf": csrf_token(request),
            "show_idp_nudge": show_idp_nudge,
            "setup_complete": rt.auth.setup_complete,
            **ctx,
        },
        status_code=status_code,
    )
