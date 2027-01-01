"""HTTPS, for hosts with a management API, and for public services such as that of a registrar.

Plain HTTP is only for a server that an administrator entered in the settings of a plugin, and that
has nothing else. With HTTPS, the certificate is always checked: against the certificate
authorities that the system trusts, or, for the self-signed ones that appliances have, against the
one certificate that the caller knows. Nothing is sent before that. Redirects are not followed, and
proxies are not used.
"""

from __future__ import annotations

import json
import ssl
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.typing import Origin

TIMEOUT = 15  # seconds, unless a request sets another
MAX_MESSAGE = 1_000_000  # bytes of one message of a WebSocket


class CertificateError(ConnectionError):
    """The host has another certificate than the expected one, or one that is not trusted."""


class SocketRefusedError(ConnectionError):
    """The server answered, but opened no WebSocket."""

    def __init__(self, message: str, status: int, text: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.text = text


@dataclass(frozen=True, slots=True)
class ApiResponse:
    status: int
    reason: str  # some APIs put the error message here
    text: str
    # The headers of the answer, by their names in lower case, such as "content-type".
    headers: Mapping[str, str] = field(default_factory=dict)
    # The same answer as bytes, for a file (since plugin API 9.17). It may be a secret.
    content: bytes = field(default=b"", repr=False)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        """Raises ValueError if it is not JSON."""
        return json.loads(self.text)


def tls_context(certificate: str | None) -> ssl.SSLContext:
    """Checks against the authorities that the system trusts, or, with ``certificate`` (PEM),
    accepts only exactly that one, whatever name it has."""
    if certificate is None:
        return ssl.create_default_context()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Only this certificate counts, so the name in it does not matter: appliances are often
    # reached by an address that is not in there.
    context.check_hostname = False
    context.verify_flags |= ssl.VerifyFlags.VERIFY_X509_PARTIAL_CHAIN
    context.load_verify_locations(cadata=certificate)
    return context


class _Connect(connect):
    """The library follows redirects by itself. They could lead anywhere, so not here."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


class ApiSocket:
    """A WebSocket that is open. Get it from ``HttpsApi.open_socket()``."""

    def __init__(self, connection: ClientConnection, where: str) -> None:
        self._connection, self._where = connection, where

    async def send(self, data: str | bytes) -> None:
        """Text, or since plugin API 9.14 bytes. Raises ConnectionError."""
        try:
            await self._connection.send(data)
        except ConnectionClosed as exc:
            raise ConnectionError(f"{self._where} closed the connection.") from exc

    async def __aiter__(self) -> AsyncIterator[str]:
        """The messages, until the server closes the connection. Raises ConnectionError if it is
        lost. It waits for each as long as it takes: set a limit with asyncio.timeout()."""
        try:
            async for message in self._connection:
                yield message if isinstance(message, str) else message.decode(errors="replace")
        except ConnectionClosed as exc:
            raise ConnectionError(f"The connection to {self._where} was lost.") from exc

    async def chunks(self) -> AsyncIterator[bytes]:
        """The same for a server that sends bytes, such as those of a console (since plugin API
        9.14)."""
        try:
            async for message in self._connection:
                yield message.encode() if isinstance(message, str) else message
        except ConnectionClosed as exc:
            raise ConnectionError(f"The connection to {self._where} was lost.") from exc


class HttpsApi:
    """Use it as ``async with``. Get it from ``ctx.transports.open_api()``."""

    def __init__(
        self,
        address: str,
        port: int,
        headers: Mapping[str, str] | None = None,
        certificate: str | None = None,
        *,
        tls: bool = True,
    ) -> None:
        """``tls=False``: plain HTTP, which nothing protects on the way."""
        name = f"[{address}]" if ":" in address and not address.startswith("[") else address
        self._where = f"{name}:{port}"
        self._origin = f"{'https' if tls else 'http'}://{self._where}"
        self._headers = dict(headers or {})
        self._tls = tls_context(certificate) if tls else None
        # For plain HTTP a context that trusts nobody: httpx would read all certificate authorities
        # for each connection, which takes long, and never use them.
        verify = self._tls or ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._client = httpx.AsyncClient(
            base_url=self._origin,
            headers=self._headers,
            verify=verify,
            timeout=TIMEOUT,
            trust_env=False,
            follow_redirects=False,
        )

    async def __aenter__(self) -> HttpsApi:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        data: Mapping[str, str | int] | None = None,
        json: Any | None = None,
        files: Mapping[str, tuple[str, bytes]] | None = None,
        timeout: float = TIMEOUT,
    ) -> ApiResponse:
        """``data`` is sent as a form; ``json`` is sent as JSON; ``files``, as
        name -> (file name, content), as a form with uploads (since plugin API 9.17). Raises
        CertificateError, or ConnectionError if there is no answer. An answer with an error status
        is returned like any other."""
        if not path.startswith("/"):
            raise ValueError("the path must start with /")
        try:
            r = await self._client.request(
                method,
                path,
                params=params,
                data=data,
                json=json,
                files=files,
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            raise ConnectionError(f"{self._where} did not answer in time.") from exc
        except httpx.HTTPError as exc:
            if _is_about_certificate(exc):
                problem = f"{self._where} does not have the expected certificate."
                raise CertificateError(problem) from exc
            raise ConnectionError(f"Cannot connect to {self._where}: {str(exc)[:300]}") from exc
        headers = {k.lower(): v for k, v in r.headers.items()}
        return ApiResponse(r.status_code, r.reason_phrase, r.text, headers, r.content)

    @asynccontextmanager
    async def open_socket(self, path: str, *, compress: bool = True) -> AsyncIterator[ApiSocket]:
        """A WebSocket on the same server, with the same headers and check of its certificate, for
        an API that tells how something goes while it runs (since plugin API 8.14). Raises
        CertificateError, SocketRefusedError if the server answers but does not open it, or
        ConnectionError. ``compress=False`` (since 9.14): do not offer to compress messages."""
        if not path.startswith("/"):
            raise ValueError("the path must start with /")
        try:
            connection = await _Connect(
                f"ws{self._origin.removeprefix('http')}{path}",
                origin=Origin(self._origin),
                additional_headers=self._headers,
                ssl=self._tls,
                proxy=None,
                open_timeout=TIMEOUT,
                max_size=MAX_MESSAGE,
                compression="deflate" if compress else None,
            )
        except InvalidStatus as exc:
            status, body = exc.response.status_code, exc.response.body or b""
            said = f"{self._where} answered {status}, and opened no WebSocket."
            raise SocketRefusedError(said, status, bytes(body).decode(errors="replace")) from exc
        except TimeoutError as exc:
            raise ConnectionError(f"{self._where} did not answer in time.") from exc
        except (OSError, WebSocketException) as exc:
            if _is_about_certificate(exc):
                problem = f"{self._where} does not have the expected certificate."
                raise CertificateError(problem) from exc
            raise ConnectionError(f"Cannot connect to {self._where}: {str(exc)[:300]}") from exc
        try:
            yield ApiSocket(connection, self._where)
        finally:
            await connection.close()


def _is_about_certificate(exc: BaseException | None) -> bool:
    while exc is not None:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        exc = exc.__cause__ or exc.__context__
    return False
