"""What applies to every request: its size, and what the browser may do with the answer."""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlsplit

from fastapi import HTTPException
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

BODY_KEY = "majakka.body"  # in the ASGI scope: the _Body of the request
ANYONE = 1_000_000  # bytes
SIGNED_IN = 10_000_000

# Scripts only from Majakka itself. The browser gets the icons of links from jsDelivr, and the
# tiles of maps from any https address that an administrator chose. Styles: many elements have
# their size, depth or colour in a style attribute. No form-action: browsers also apply it to
# redirects, such as the one to the https port after someone turns that on.
_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https:",
        "connect-src 'self' https://cdn.jsdelivr.net{more}",
        "object-src 'none'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    )
)


def content_policy(send_to: Iterable[str] = ()) -> str:
    """``send_to``: the origins that pages may send files to, see core/direct_uploads.py."""
    return _POLICY.format(more="".join(f" {origin}" for origin in send_to))


CONTENT_POLICY = content_policy()
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


class _Body:
    def __init__(self) -> None:
        self.limit = ANYONE
        self.size = 0

    def check(self, size: int) -> None:
        if size > self.limit:
            raise HTTPException(413, "this is too large")


class BodyLimit:
    """Stop reading a request that is larger than it may be, whatever length it says it has. Has
    to be the innermost middleware: the error then becomes an answer like those of routes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body = scope[BODY_KEY] = _Body()
        said = dict(scope["headers"]).get(b"content-length", b"")
        length = int(said) if said.isdigit() else 0
        answered = False

        async def limited() -> Message:
            if not answered:
                body.check(length)  # before anything of it is read
            message = await receive()
            if message["type"] == "http.request":
                body.size += len(message.get("body", b""))
                if not answered:
                    body.check(body.size)
            return message

        async def watched(message: Message) -> None:
            nonlocal answered
            answered = True
            await send(message)

        await self.app(scope, limited, watched)


def allow_body(request: HTTPConnection, size: int) -> None:
    """Let this request be up to ``size`` bytes. Call it after the check of who sent it, and before
    anything reads it."""
    body: _Body | None = request.scope.get(BODY_KEY)
    if body is not None:  # a WebSocket has none
        body.limit = max(body.limit, size)


def from_elsewhere(request: HTTPConnection, own: str) -> bool:
    """Whether a page of another site made the browser send this, also one on the same domain.
    Programs send neither header. ``own``: Majakka's address, for a proxy that changes ``Host``."""
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is None:
        return False
    sent_from = _host(origin)
    return not sent_from or sent_from not in (
        _host(f"{urlsplit(origin).scheme}://{request.headers.get('host', '')}"),
        _host(own),
    )


def _host(address: str) -> str:
    """Host and port of an address, without the usual port."""
    try:
        parts = urlsplit(address)
        port = parts.port
    except ValueError:
        return ""
    usual = {"http": 80, "https": 443}.get(parts.scheme)
    if not parts.hostname:
        return ""
    return f"{parts.hostname}:{port or usual}"
