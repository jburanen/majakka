"""Files with a certificate that a user uploads. The private key only passes through."""

from __future__ import annotations

import re
from collections.abc import Sequence

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
)

MAX_FILE = 200_000  # bytes
_KEY = re.compile(rb"-----BEGIN ([A-Z ]*)PRIVATE KEY-----.+?-----END \1PRIVATE KEY-----", re.DOTALL)
_CERTIFICATE = re.compile(rb"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL)

Files = dict[str, tuple[str, bytes]]


def read_upload(given: Sequence[bytes]) -> Files:
    """What Nginx Proxy Manager wants, from PEM files in any order: the certificate, its key, and
    those that signed it. Raises ValueError, never with anything that is in the files."""
    if any(len(data) > MAX_FILE for data in given):
        raise ValueError("These files are too large for a certificate.")
    text = b"\n".join(given)
    keys = [m.group(0) for m in _KEY.finditer(text)]
    if len(keys) != 1:
        raise ValueError("Choose the certificate and its private key, as PEM files: one key.")
    if b"ENCRYPTED" in keys[0]:
        raise ValueError("The private key has a password. Nginx needs one without.")
    try:
        key = load_pem_private_key(keys[0], None).public_key()
        mine = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        own, others = [], []
        for block in dict.fromkeys(m.group(0) for m in _CERTIFICATE.finditer(text)):
            public = x509.load_pem_x509_certificate(block).public_key()
            same = public.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo) == mine
            (own if same else others).append(block)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ValueError("These files have no certificate and key that can be read.") from None
    if not own:
        raise ValueError("None of these certificates belongs to the private key.")
    found: Files = {
        "certificate": ("certificate.pem", own[0] + b"\n"),
        "certificate_key": ("key.pem", keys[0] + b"\n"),
    }
    if others:
        found["intermediate_certificate"] = ("chain.pem", b"\n".join(others) + b"\n")
    return found
