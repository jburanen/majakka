"""Sessions, authorization dependencies, CSRF and flash messages."""

from __future__ import annotations

import ipaddress
import secrets as pysecrets
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request
from pydantic import ValidationError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from majakka.core import audit
from majakka.core.auth.models import Principal, Role

SESSION_KEY = "principal"
SESSION_COOKIE = "majakka_session"
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class ForwardedClient:
    """Use the address in ``X-Forwarded-For`` when a reverse proxy passes it on.

    Only a private or loopback peer is believed, and only the last entry: the
    one that peer added itself. Anything before it may be made up by the client,
    and the address counts for the sign-in lockout and the audit log.
    Not used when FORWARDED_ALLOW_IPS names the proxies: uvicorn then does this.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        peer = scope.get("client")
        if scope["type"] in ("http", "websocket") and peer and _is_private(peer[0]):
            values = [v for k, v in scope["headers"] if k == b"x-forwarded-for"]
            address = _forwarded_address(values[-1].decode("latin-1")) if values else None
            if address:
                scope["client"] = (address, 0)
        await self.app(scope, receive, send)


def _is_private(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
    return (mapped or ip).is_private


def _forwarded_address(header: str) -> str | None:
    """The last address in the header, without its port. None if it is not an IP."""
    host = header.rpartition(",")[2].strip()
    if host.startswith("["):  # [IPv6]:port
        host = host[1:].partition("]")[0]
    elif host.count(":") == 1:  # IPv4:port
        host = host.partition(":")[0]
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None


class AuditContext:
    """Start each request with a clean audit context: its address, no user yet."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            client = scope.get("client")
            audit.begin_request(client[0] if client else None)
        await self.app(scope, receive, send)


class SecureSessionCookie:
    """Mark the session cookie Secure on requests for Majakka's https address.

    That address can be saved in the web UI, after the session middleware was
    built. Other addresses, such as the container's plain-http port, keep
    working, so a wrong address cannot lock the admin out.
    """

    def __init__(self, app: ASGIApp, base_url: Callable[[], str]) -> None:
        self.app = app
        self.base_url = base_url

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._is_public_https(scope):
            await self.app(scope, receive, send)
            return

        async def send_secure(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    (k, v + b"; secure" if k.lower() == b"set-cookie" and _needs_secure(v) else v)
                    for k, v in message.get("headers", [])
                ]
            await send(message)

        await self.app(scope, receive, send_secure)

    def _is_public_https(self, scope: Scope) -> bool:
        scheme, _, netloc = self.base_url().partition("://")
        host = dict(scope["headers"]).get(b"host", b"").decode("latin-1").lower()
        return scheme == "https" and host.removesuffix(":443") == netloc


def _needs_secure(cookie: bytes) -> bool:
    return cookie.startswith(SESSION_COOKIE.encode() + b"=") and b"; secure" not in cookie.lower()


class BackgroundRequests:
    """Leave the session cookie alone on requests a page makes by itself.

    Their answer can arrive after a newer page load, and would put the old
    session back: a message shown twice, or a sign-out undone.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        background = (
            scope["type"] == "http"
            and scope["method"] == "GET"
            and (scope["path"] == "/toasts" or scope["path"].startswith("/dashboard/panels/"))
        )
        if not background:
            await self.app(scope, receive, send)
            return

        async def send_without_cookie(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = message.get("headers", [])
                message["headers"] = [(k, v) for k, v in headers if k.lower() != b"set-cookie"]
            await send(message)

        await self.app(scope, receive, send_without_cookie)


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
    if principal is not None:
        audit.set_actor(principal.username)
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
