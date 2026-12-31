"""Sessions, authorization dependencies, CSRF and flash messages."""

from __future__ import annotations

import secrets as pysecrets
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request
from pydantic import ValidationError
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from majakka.core import logbook
from majakka.core.auth.models import Principal, Role
from majakka.core.dashboard import CORE
from majakka.core.models import ToastLevel
from majakka.core.proxies import ProxyService
from majakka.core.toasts import Toast, now_id
from majakka.web.request_checks import SIGNED_IN, allow_body, from_elsewhere

SESSION_KEY = "principal"
SINCE_KEY = "since"  # when it began, as toasts.now_id()
PEER_KEY = "majakka.peer"  # in the ASGI scope: who connected, such as the proxy
TLS_KEY = "majakka.tls"  # and whether they did so over HTTPS, to Majakka itself
SESSION_COOKIE = "majakka_session"
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class ForwardedClient:
    """Use the client address and scheme that a trusted reverse proxy passes on."""

    def __init__(self, app: ASGIApp, proxies: ProxyService) -> None:
        self.app = app
        self.proxies = proxies

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and scope.get("client"):
            peer = scope["client"][0]
            scope[PEER_KEY] = peer
            scope[TLS_KEY] = scope.get("scheme") == "https"
            if self.proxies.trusts(peer):
                self._apply(scope)
        await self.app(scope, receive, send)

    def _apply(self, scope: Scope) -> None:
        def header(name: bytes) -> str:
            return b",".join(v for k, v in scope["headers"] if k == name).decode("latin-1")

        address = self.proxies.client(header(b"x-forwarded-for"))
        if address:
            scope["client"] = (address, 0)
        scheme = header(b"x-forwarded-proto").rpartition(",")[2].strip()
        if scope["type"] == "http" and scheme in ("http", "https"):
            scope["scheme"] = scheme


class LogContext:
    """Start each request with a clean log context: its address, no user yet."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            logbook.begin_request(client[0] if client else None)
        await self.app(scope, receive, send)


class Sessions(SessionMiddleware):
    """Session cookies that last as long as the Settings page says right now."""

    def __init__(self, app: ASGIApp, /, seconds: Callable[[], int], **options: Any) -> None:
        super().__init__(app, max_age=seconds(), **options)
        self.seconds = seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.max_age = self.seconds()
        await super().__call__(scope, receive, send)


class SecureSessionCookie:
    """Mark the session cookie Secure on requests for Majakka's https address, and on those that
    reach Majakka itself over HTTPS.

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
        if scope.get(TLS_KEY):
            return True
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
            and (
                scope["path"] in ("/toasts", "/live")
                or scope["path"].startswith("/dashboard/panels/")
                # A page that reads itself again: see the job page in majakka.js.
                or any(k == b"x-majakka-background" for k, _ in scope["headers"])
            )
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


def _runtime(request: HTTPConnection) -> Any:
    return request.app.state.runtime


async def current_principal(request: HTTPConnection) -> Principal | None:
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
        logbook.set_actor(principal.username)
        allow_body(request, SIGNED_IN)
    return principal


def sign_in(request: Request, principal: Principal) -> None:
    request.session.clear()  # new session on sign-in (no fixation)
    principal = principal.model_copy(update={"session_id": pysecrets.token_urlsafe(24)})
    request.session[SESSION_KEY] = principal.model_dump(mode="json")
    request.session[SINCE_KEY] = now_id()
    request.state.principal = principal


async def sign_out(request: Request) -> None:
    if principal := await current_principal(request):
        await _runtime(request).auth.end_session(principal)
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
    """Router dependency: reads need read-only, everything else operator.
    Routes that change Majakka itself add ``require_admin_api``.

    The module (plugin id) is passed to the role check so per-module RBAC can
    be added later without touching every route.

    There is no CSRF token here, so a change must not come from a page of another site.
    """
    if request.method not in READ_METHODS and from_elsewhere(
        request, _runtime(request).auth.base_url
    ):
        raise HTTPException(403, "requests from other sites are not allowed")
    principal = await current_principal(request)
    if principal is None:
        raise HTTPException(401, "authentication required")
    needed = Role.READ_ONLY if request.method in READ_METHODS else Role.OPERATOR
    if principal.role_for(module_for_path(request.url.path)) < needed:
        raise HTTPException(403, f"{needed.label} access required")
    return principal


async def require_admin_api(request: Request) -> Principal:
    """Route dependency, on top of authorize_api: for what changes Majakka for all users."""
    principal = await authorize_api(request)
    if not principal.can_administer(module_for_path(request.url.path)):
        raise HTTPException(403, f"{Role.ADMINISTRATOR.label} access required")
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


def flash_toasts(request: Request, principal: Principal) -> list[Toast]:
    """The messages for the next page, as toasts, so that they stay in the notifications.
    Not persistent: the page shows errors until the user leaves it, but no other page does."""
    add = request.app.state.runtime.toasts.add
    return [
        add(
            CORE,
            text,
            level=ToastLevel.WARNING if level == "warn" else ToastLevel(level),
            owner=principal.key,
        )
        for level, text in pop_flashes(request)
    ]


def notices(request: Request, principal: Principal) -> list[Toast]:
    """What is in the notifications in this session."""
    since = int(request.session.get(SINCE_KEY, 0))
    return request.app.state.runtime.toasts.kept(principal, since)  # type: ignore[no-any-return]


def safe_next(url: str | None) -> str:
    """Only allow local redirects (no //host or /\\host tricks)."""
    if not url or not url.startswith("/") or url.startswith(("//", "/\\")):
        return "/"
    return url


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"
