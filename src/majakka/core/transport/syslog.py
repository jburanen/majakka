"""Sending messages to a syslog server: RFC 5424 over UDP (RFC 5426), TCP (RFC 6587) or TLS
(RFC 5425). What is sent and when is up to core/syslog.py.

A syslog server never answers. Over UDP nobody knows whether a message arrived. Over TCP and TLS,
what was written right before a connection broke can be lost.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import ssl
from datetime import UTC, datetime
from enum import StrEnum

from majakka.core.transport.https import CertificateError, tls_context

TIMEOUT = 10  # seconds, for connecting and for each message
# The number for documentation in RFC 5612: Majakka has no enterprise number of its own.
SD_ID = "majakka@32473"


class SyslogProtocol(StrEnum):
    UDP = "udp"
    TCP = "tcp"
    TLS = "tls"


def format_message(
    *,
    facility: int,
    severity: int,
    at: datetime,
    hostname: str,
    message_id: str,
    data: dict[str, str],
    text: str,
) -> bytes:
    """One RFC 5424 message, without framing. ``data`` becomes its structured data."""
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    params = "".join(f' {k}="{_escaped(v)}"' for k, v in data.items())
    header = f"<{facility * 8 + severity}>1 {stamp} {_name(hostname, 255)} majakka -"
    return f"{header} {_name(message_id, 32)} [{SD_ID}{params}] {_one_line(text)}".encode()


def _name(value: str, longest: int) -> str:
    """Header fields are printable ASCII without spaces."""
    return re.sub(r"[^\x21-\x7e]", "_", value)[:longest] or "-"


def _one_line(value: str) -> str:
    """Without control characters: a line break could pass for the start of another message."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", value)


def _escaped(value: str) -> str:
    return re.sub(r'(["\\\]])', r"\\\1", _one_line(value))


class SyslogConnection:
    """To one server. Connects with the first message, and again if the server hung up."""

    def __init__(
        self, host: str, port: int, protocol: SyslogProtocol, certificate: str | None = None
    ) -> None:
        self._host = host
        self._port = port
        self._protocol = protocol
        self._certificate = certificate
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._udp: asyncio.DatagramTransport | None = None

    async def send(self, message: bytes) -> None:
        """Raises CertificateError, or ConnectionError, with a message for the user."""
        try:
            async with asyncio.timeout(TIMEOUT):
                if self._protocol is SyslogProtocol.UDP:
                    await self._send_datagram(message)
                else:
                    await self._send_framed(message)
        except CertificateError:
            self.close()
            raise
        except ssl.SSLCertVerificationError as exc:
            self.close()
            problem = f"{self._host} does not have a certificate that is trusted."
            raise CertificateError(problem) from exc
        except TimeoutError as exc:
            self.close()
            raise ConnectionError(f"{self._host}:{self._port} did not answer in time.") from exc
        except OSError as exc:  # ssl.SSLError is one too
            self.close()
            said = str(exc)[:200]
            raise ConnectionError(f"Cannot send to {self._host}:{self._port}: {said}") from exc

    async def _send_datagram(self, message: bytes) -> None:
        if self._udp is None or self._udp.is_closing():
            loop = asyncio.get_running_loop()
            self._udp, _ = await loop.create_datagram_endpoint(
                asyncio.DatagramProtocol, remote_addr=(self._host, self._port)
            )
        self._udp.sendto(message)

    async def _send_framed(self, message: bytes) -> None:
        # Servers send nothing, so the end of what they sent means that they hung up.
        if self._reader is None or self._reader.at_eof():
            self.close()
            self._reader, self._writer = await self._connect()
        assert self._writer is not None
        self._writer.write(b"%d %b" % (len(message), message))  # "octet counting"
        await self._writer.drain()

    async def _connect(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._protocol is SyslogProtocol.TCP:
            return await asyncio.open_connection(self._host, self._port)
        if self._certificate is None:
            return await self._open_tls(tls_context(None))
        # The certificate in the settings is that of the server itself, whatever name it has, or
        # of the authority that signed it. Then the name has to be right.
        reader, writer = await self._open_tls(tls_context(self._certificate))
        tls = writer.get_extra_info("ssl_object")
        trusted = {
            ssl.PEM_cert_to_DER_cert(f"{p.strip()}\n{ssl.PEM_FOOTER}")
            for p in self._certificate.split(ssl.PEM_FOOTER)
            if p.strip()
        }
        if tls.getpeercert(binary_form=True) in trusted:
            return reader, writer
        writer.close()
        context = tls_context(self._certificate)
        context.check_hostname = True
        return await self._open_tls(context)

    async def _open_tls(
        self, context: ssl.SSLContext
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return await asyncio.open_connection(
            self._host, self._port, ssl=context, server_hostname=self._host
        )

    def close(self) -> None:
        """What was written before still goes out."""
        if self._writer is not None:
            with contextlib.suppress(OSError):
                self._writer.close()
        if self._udp is not None:
            self._udp.close()
        self._reader = self._writer = self._udp = None
