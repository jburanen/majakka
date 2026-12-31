"""Certificates that administrators trust, in the settings of plugins (since plugin API 8.1)."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass

# Not .*?: with many beginnings and no end, that takes minutes. Base64 has no hyphens.
_PEM = re.compile(r"-----BEGIN CERTIFICATE-----([^-]*)-----END CERTIFICATE-----")


@dataclass(frozen=True)
class CertificateSource:
    """Where the certificate for a setting with ``fetch_certificate`` comes from."""

    host: str
    port: int
    starttls: bool = False  # a mail server that starts unencrypted


def pem(text: str) -> str | None:
    """The certificates in the text, as PEM, also if it was pasted on one line. None if there is
    none. Raises ValueError if there is text but no certificate."""
    if not text.strip():
        return None
    found = _PEM.findall(text)
    if not found:
        raise ValueError(
            "The trusted certificate in the settings of the plugin is not a certificate in PEM: "
            "it starts with -----BEGIN CERTIFICATE-----."
        )
    blocks = []
    for body in found:
        lines = "\n".join(textwrap.wrap("".join(body.split()), 64))
        blocks.append(f"-----BEGIN CERTIFICATE-----\n{lines}\n-----END CERTIFICATE-----\n")
    return "".join(blocks)
