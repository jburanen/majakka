"""Sending email through an SMTP server, for notifier plugins: they never open the connection
themselves. TLS certificates are checked against the certificate authorities that the system
trusts, as for HTTPS. smtplib is blocking, so it runs in a thread.
"""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from collections.abc import Sequence
from email.message import EmailMessage
from enum import StrEnum

from majakka.core.transport.https import CertificateError, tls_context

TIMEOUT = 30  # seconds, for connecting and for each command


class SmtpSecurity(StrEnum):
    STARTTLS = "starttls"  # plain at first, then TLS before anything is sent: port 587
    TLS = "tls"  # TLS from the start: port 465
    NONE = "none"  # no encryption: only for a relay on the local network, port 25


async def send_mail(
    message: EmailMessage,
    to: Sequence[str],
    *,
    host: str,
    port: int,
    security: str = SmtpSecurity.STARTTLS,
    username: str = "",
    password: str = "",
    certificate: str | None = None,
) -> None:
    """Send it to these addresses, whatever its headers say, so that Bcc stays hidden. With
    ``certificate`` (PEM), only exactly that one is accepted, as for a self-signed one. Raises
    CertificateError, ValueError if the server refuses it (the login, the sender, every
    recipient) and ConnectionError if it cannot be reached, each with a message for the user."""
    mode = SmtpSecurity(security)
    if not host or not 1 <= port <= 65535:
        raise ValueError("Enter the name and port of the mail server.")
    if not to or any("\r" in a or "\n" in a for a in to):
        raise ValueError("No address to send to.")
    if password and mode is SmtpSecurity.NONE:
        raise ValueError("A password is only sent encrypted: choose STARTTLS or TLS.")
    try:
        context = tls_context(certificate or None)
    except ssl.SSLError as exc:
        raise ValueError("The trusted certificate is not a certificate in PEM.") from exc
    try:
        await asyncio.to_thread(
            _send, message, list(to), host, port, mode, username, password, context
        )
    except ssl.SSLCertVerificationError as exc:
        raise CertificateError(f"{host} does not have a certificate that is trusted.") from exc
    except smtplib.SMTPAuthenticationError as exc:
        raise ValueError("The mail server refused the username or password.") from exc
    except smtplib.SMTPNotSupportedError as exc:
        raise ValueError(f"{host} does not offer STARTTLS: choose TLS, or another port.") from exc
    except smtplib.SMTPSenderRefused as exc:
        raise ValueError(f"The mail server refused the sender: {_said(exc.smtp_error)}") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise ValueError("The mail server refused every recipient.") from exc
    except smtplib.SMTPResponseException as exc:
        said = f"The mail server answered {exc.smtp_code}: {_said(exc.smtp_error)}"
        raise ValueError(said) from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise ConnectionError(f"Cannot send through {host}:{port}: {str(exc)[:200]}") from exc


def _said(raw: bytes | str) -> str:
    text = raw.decode(errors="replace") if isinstance(raw, bytes) else raw
    return text.strip()[:200]


def _send(
    message: EmailMessage,
    to: list[str],
    host: str,
    port: int,
    mode: SmtpSecurity,
    username: str,
    password: str,
    context: ssl.SSLContext,
) -> None:
    server: smtplib.SMTP
    if mode is SmtpSecurity.TLS:
        server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=TIMEOUT)
    with server:
        if mode is SmtpSecurity.STARTTLS:
            server.starttls(context=context)
        if username:
            server.login(username, password)
        server.send_message(message, to_addrs=to)
