"""Serving HTTPS next to plain HTTP, on a port of its own, while there is a certificate.

The plain port stays, for the health check of the container, for a reverse proxy, and as the way
back in if the certificate is wrong.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
import ssl
from collections.abc import Iterator

import uvicorn
from fastapi.responses import RedirectResponse
from starlette.datastructures import URL
from starlette.types import ASGIApp, Receive, Scope, Send

from majakka.core.tls import TlsService
from majakka.log import get_logger
from majakka.web.security import PEER_KEY

log = get_logger(__name__)
STOP_SECONDS = 5  # for open requests, such as the live updates of pages


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """The server of the plain port handles them, and stops this one."""
        yield


class HttpsListener:
    def __init__(self, app: ASGIApp, host: str, tls: TlsService) -> None:
        self._app = app
        self._host = host
        self._tls = tls
        self._server: _Server | None = None
        self._task: asyncio.Task[None] | None = None
        self._stopping: set[asyncio.Task[None]] = set()

    async def apply(self) -> None:
        """Start or stop, as there is a certificate or not. Never waits for open requests: this
        may run in one of them."""
        if self._tls.context is None:
            self._end()
        elif self._server is None:
            await self._start(self._tls.context)
        # Else it runs: _pick() uses the new certificate from the next connection on.

    async def _start(self, first: ssl.SSLContext) -> None:
        # One that just stopped may still have the port.
        await asyncio.gather(*self._stopping, return_exceptions=True)
        port = self._tls.port
        family = socket.AF_INET6 if ":" in self._host else socket.AF_INET
        try:
            listening = socket.create_server((self._host, port), family=family)
        except OSError as exc:
            self._tls.listen_error = f"Port {port} cannot be used: {exc.strerror}."
            log.error("https.not_listening", port=port, error=str(exc))
            return
        config = uvicorn.Config(
            self._app,
            lifespan="off",  # the server of the plain port starts and stops the app
            log_config=None,  # as is
            proxy_headers=False,
            timeout_graceful_shutdown=STOP_SECONDS,
        )
        config.load()
        first.sni_callback = self._pick
        config.ssl = first
        self._server = _Server(config)
        self._task = asyncio.create_task(self._server.serve(sockets=[listening]))
        self._tls.listening, self._tls.listen_error = True, ""
        log.info("https.listening", port=port)

    def _pick(self, connection: ssl.SSLObject, name: str | None, _: ssl.SSLContext) -> None:
        """For each new connection, with or without a server name in it."""
        if self._tls.context is not None:
            connection.context = self._tls.context

    def _end(self) -> None:
        if self._server is None or self._task is None:
            return
        self._server.should_exit = True
        self._stopping.add(self._task)
        self._task.add_done_callback(self._stopping.discard)
        self._server = self._task = None
        self._tls.listening = False
        log.info("https.stopped")

    async def stop(self) -> None:
        self._end()
        await asyncio.gather(*self._stopping, return_exceptions=True)


class HttpsRedirect:
    """Send plain requests to the https address, if an administrator turned that on. Not those from
    this machine, such as the health check, nor those that a proxy got over https."""

    def __init__(self, app: ASGIApp, tls: TlsService) -> None:
        self.app = app
        self.tls = tls

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["scheme"] == "http"
            and self.tls.redirect
            and self.tls.listening
            and scope["path"] != "/api/health"
            and not _is_local(scope.get(PEER_KEY, ""))
        ):
            url = URL(scope=scope)
            query = f"?{url.query}" if url.query else ""
            # 308: a form or API call stays what it is.
            response = RedirectResponse(f"{self.tls.redirect}{url.path}{query}", 308)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _is_local(peer: str) -> bool:
    try:
        return ipaddress.ip_address(peer).is_loopback
    except ValueError:
        return False
