"""Fetching the certificate that a server shows, so that an administrator can compare and save it.

Nothing but the TLS handshake is sent. What comes back may be from anyone who is on the way to
the server: only the administrator can tell, by the fingerprint.
"""

from __future__ import annotations

import asyncio
import hashlib
import smtplib
import socket
import ssl
from dataclasses import dataclass

from cryptography import x509

TIMEOUT = 10  # seconds


@dataclass(frozen=True)
class ServerCertificate:
    pem: str
    sha256: str  # "AB:CD:..."
    subject: str
    issuer: str
    until: str  # the day it expires, "2027-01-31"
    trusted: bool  # the system trusts it, for this name: no need to save it


async def fetch_certificate(host: str, port: int, *, starttls: bool = False) -> ServerCertificate:
    """``starttls``: of a mail server that starts unencrypted. Raises ConnectionError with a
    message for the user."""
    try:
        der = await asyncio.to_thread(_shown, host, port, starttls, _any_certificate())
    except (OSError, smtplib.SMTPException) as exc:  # ssl.SSLError is an OSError
        said = str(exc)[:200]
        raise ConnectionError(f"No certificate from {host}:{port}: {said}") from exc
    try:
        cert = x509.load_der_x509_certificate(der)
        names = cert.subject.rfc4514_string(), cert.issuer.rfc4514_string()
        until = f"{cert.not_valid_after_utc:%Y-%m-%d}"
    except ValueError as exc:
        raise ConnectionError(f"{host}:{port} has a certificate that cannot be read.") from exc
    try:
        await asyncio.to_thread(_shown, host, port, starttls, ssl.create_default_context())
        trusted = True
    except (OSError, smtplib.SMTPException):
        trusted = False
    digest = hashlib.sha256(der).hexdigest().upper()
    sha256 = ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))
    return ServerCertificate(ssl.DER_cert_to_PEM_cert(der), sha256, *names, until, trusted)


def _any_certificate() -> ssl.SSLContext:
    """Only for looking at the certificate: no data goes over such a connection."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _shown(host: str, port: int, starttls: bool, context: ssl.SSLContext) -> bytes:
    if starttls:
        with smtplib.SMTP(host, port, timeout=TIMEOUT) as server:
            server.starttls(context=context)
            assert isinstance(server.sock, ssl.SSLSocket)
            der = server.sock.getpeercert(binary_form=True)
    else:
        with (
            socket.create_connection((host, port), timeout=TIMEOUT) as plain,
            context.wrap_socket(plain, server_hostname=host) as tls,
        ):
            der = tls.getpeercert(binary_form=True)
    if not der:
        raise ConnectionError("it showed none")
    return der
