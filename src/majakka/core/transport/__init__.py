"""Transports: how core and plugins talk to hosts.

Policy: prefer a platform's API (HTTPS) where one exists; fall back to SSH.
Plugins obtain transports from ``ctx.transports`` rather than opening their
own connections, so credentials, timeouts, auditing and concurrency limits
are enforced in one place.
"""

from majakka.core.transport.base import (
    SUPPORTED,
    CommandResult,
    Login,
    LoginRefusedError,
    Transport,
    TransportFactory,
)
from majakka.core.transport.https import (
    ApiResponse,
    ApiSocket,
    CertificateError,
    HttpsApi,
    SocketRefusedError,
)

__all__ = [
    "SUPPORTED",
    "ApiResponse",
    "ApiSocket",
    "CertificateError",
    "CommandResult",
    "HttpsApi",
    "Login",
    "LoginRefusedError",
    "SocketRefusedError",
    "Transport",
    "TransportFactory",
]
