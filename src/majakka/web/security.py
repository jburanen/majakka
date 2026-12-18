"""Sessions, authorization dependencies, CSRF and flash messages."""

from __future__ import annotations

import secrets as pysecrets
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request
from pydantic import ValidationError

from majakka.core.auth.models import Principal, Role

SESSION_KEY = "principal"
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class LoginRequired(Exception):
    def __init__(self, next_url: str = "/") -> None:
        self.next_url = next_url


class Forbidden(Exception):
    pass


def _runtime(request: Request) -> Any:
    return request.app.state.runtime


async def current_principal(request: Request) -> Principal | None:
    if hasattr(request.state, "principal"):
        return request.state.principal  # type: ignore[no-any-return]
    principal: Principal | None = None
    raw = request.session.get(SESSION_KEY)
    if raw:
        try:
            principal = await _runtime(request).auth.validate_session(Principal.model_validate(raw))
        except ValidationError:
            principal = None
        if principal is None:
            request.session.clear()
        else:
            request.session[SESSION_KEY] = principal.model_dump(mode="json")
    request.state.principal = principal
    return principal


def sign_in(request: Request, principal: Principal) -> None:
    request.session.clear()  # new session on sign-in (no fixation)
    request.session[SESSION_KEY] = principal.model_dump(mode="json")
    request.state.principal = principal


def sign_out(request: Request) -> None:
    request.session.clear()
    request.state.principal = None


def require_page(role: Role) -> Callable[[Request], Awaitable[Principal]]:
    """Dependency for HTML pages: redirect to sign-in, or 403."""

    async def dependency(request: Request) -> Principal:
        principal = await current_principal(request)
        if principal is None:
            target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            raise LoginRequired(target)
        if principal.role_for() < role:
            raise Forbidden
        return principal

    return dependency


def module_for_path(path: str) -> str | None:
    parts = path.split("/")
    # /api/plugins/<id>/...
    if len(parts) > 3 and parts[1] == "api" and parts[2] == "plugins" and parts[3]:
        return parts[3]
    return None


async def authorize_api(request: Request) -> Principal:
    """Router dependency: reads need read-only, everything else read-write.

    The module (plugin id) is passed to the role check so per-module RBAC can
    be added later without touching every route.
    """
    principal = await current_principal(request)
    if principal is None:
        raise HTTPException(401, "authentication required")
    needed = Role.READ_ONLY if request.method in READ_METHODS else Role.READ_WRITE
    if principal.role_for(module_for_path(request.url.path)) < needed:
        raise HTTPException(403, f"{needed.label} access required")
    return principal


# ---------------------------------------------------------------- CSRF
def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = pysecrets.token_urlsafe(24)
        request.session["csrf"] = token
    return str(token)


async def verify_csrf(request: Request) -> None:
    form = await request.form()
    sent = form.get("csrf")
    expected = request.session.get("csrf")
    if not (isinstance(sent, str) and expected and pysecrets.compare_digest(sent, str(expected))):
        raise HTTPException(400, "This form has expired. Go back, reload the page and try again.")


# ---------------------------------------------------------------- misc
def flash(request: Request, message: str, level: str = "info") -> None:
    request.session.setdefault("flash", []).append([level, message])


def pop_flashes(request: Request) -> list[tuple[str, str]]:
    return [tuple(x) for x in request.session.pop("flash", [])]


def safe_next(url: str | None) -> str:
    """Only allow local redirects (no //host or /\\host tricks)."""
    if not url or not url.startswith("/") or url.startswith(("//", "/\\")):
        return "/"
    return url


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"
