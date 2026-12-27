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
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

TIMEOUT = 15  # seconds, unless a request sets another


class CertificateError(ConnectionError):
    """The host has another certificate than the expected one, or one that is not trusted."""


@dataclass(frozen=True, slots=True)
class ApiResponse:
    status: int
    reason: str  # some APIs put the error message here
    text: str
    # The headers of the answer, by their names in lower case, such as "content-type".
    headers: Mapping[str, str] = field(default_factory=dict)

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
        self._client = httpx.AsyncClient(
            base_url=f"{'https' if tls else 'http'}://{self._where}",
            headers=dict(headers or {}),
            verify=tls_context(certificate) if tls else True,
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
        timeout: float = TIMEOUT,
    ) -> ApiResponse:
        """``data`` is sent as a form; ``json`` is sent as JSON. Raises CertificateError, or
        ConnectionError if there is no answer. An answer with an error status is returned like
        any other."""
        if not path.startswith("/"):
            raise ValueError("the path must start with /")
        try:
            r = await self._client.request(
                method, path, params=params, data=data, json=json, timeout=timeout
            )
        except httpx.TimeoutException as exc:
            raise ConnectionError(f"{self._where} did not answer in time.") from exc
        except httpx.HTTPError as exc:
            if _is_about_certificate(exc):
                problem = f"{self._where} does not have the expected certificate."
                raise CertificateError(problem) from exc
            raise ConnectionError(f"Cannot connect to {self._where}: {str(exc)[:300]}") from exc
        headers = {k.lower(): v for k, v in r.headers.items()}
        return ApiResponse(r.status_code, r.reason_phrase, r.text, headers)


def _is_about_certificate(exc: BaseException | None) -> bool:
    while exc is not None:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        exc = exc.__cause__ or exc.__context__
    return False
