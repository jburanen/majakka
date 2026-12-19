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

__all__ = [
    "SUPPORTED",
    "CommandResult",
    "Login",
    "LoginRefusedError",
    "Transport",
    "TransportFactory",
]
