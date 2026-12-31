"""Certificates: those that Nginx UI has, and files with one that a user uploads.

A private key only passes through on its way to Nginx UI: it is never kept, logged or shown.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.types import PrivateKeyTypes
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_der_private_key,
    load_pem_private_key,
    pkcs12,
)
from cryptography.x509.oid import NameOID
from pydantic import BaseModel

SOON = timedelta(days=30)  # to replace one by hand
MAX_FILE = 200_000  # bytes, of an upload
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}", re.ASCII)
_DNS_NAME = re.compile(r"(\*\.)?[a-z0-9_-]+(\.[a-z0-9_-]+)+", re.ASCII | re.IGNORECASE)

# Who gets the next one. "acme": Nginx UI, from Let's Encrypt or another authority like it.
Kind = Literal["acme", "own", "self", "synced"]
Health = Literal["ok", "soon", "ended", "failed", "unknown"]


class Use(BaseModel):
    """What loads a certificate, as Nginx UI says."""

    kind: str = "site"  # or stream
    name: str
    on: bool = True


class Certificate(BaseModel):
    server: str
    id: int
    name: str
    names: list[str] = []  # that it is for
    issuer: str = ""
    expires: datetime | None = None
    kind: Kind = "own"
    renews: bool = False
    dns: bool = False  # Let's Encrypt looks for a DNS record
    state: str = ""  # as Nginx UI says: valid, expiring, expired, failed and so on
    error: str = ""  # of the last time that Nginx UI tried to renew it
    path: str = ""
    key_path: str = ""
    used_by: list[Use] = []
    # Older versions of Nginx UI do not say what uses it: then only sites that name it are known.
    tells_use: bool = True

    @property
    def key(self) -> str:
        return f"{self.server}/{self.id}"

    def ended(self, now: datetime | None = None) -> bool:
        return self.expires is not None and self.expires <= (now or datetime.now(UTC))

    def health(self, now: datetime | None = None) -> Health:
        now = now or datetime.now(UTC)
        if self.ended(now):
            return "ended"
        if self.state == "failed":
            return "failed"
        if self.expires is None:
            return "unknown"
        # One that renews by itself is always near its end just before that.
        if self.state == "expiring" or (not self.renews and self.expires - now < SOON):
            return "soon"
        return "ok"

    def covers(self, names: Iterable[str]) -> bool:
        return not uncovered(self.names, names)


def uncovered(have: Iterable[str], names: Iterable[str]) -> list[str]:
    """The names that a certificate for ``have`` is not for. A * stands for one part of a name."""
    there = {n.lower() for n in have}

    def covered(name: str) -> bool:
        name = name.lower()
        rest = name.partition(".")[2]
        return name in there or (not name.startswith("*.") and bool(rest) and f"*.{rest}" in there)

    return [n for n in names if not covered(n)]


def _time(text: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    at = at if at.tzinfo else at.replace(tzinfo=UTC)
    return at if at.year > 1 else None  # Go writes the year 1 for none


def read(server: str, row: dict[str, Any]) -> Certificate | None:
    """One of the list of Nginx UI."""
    if not str(row.get("id") or "").isdecimal():
        return None
    info = row.get("certificate_info")
    info = info if isinstance(info, dict) else {}
    auto = row.get("auto_cert")
    how = str(row.get("challenge_method") or "").lower()
    kind: Kind = "own"
    if auto == 3:
        kind = "self"
    elif auto == 2:
        kind = "synced"
    elif auto in (1, -2) or how in ("http01", "dns01"):
        kind = "acme"
    # Nginx UI leaves the name of the subject out of the others. Browsers do not look at that one,
    # but it is nearly always among those that the certificate is for.
    first = str(info.get("subject_name") or "")
    others = info.get("subject_alt_names") or row.get("domains") or []
    if others and not _DNS_NAME.fullmatch(first):  # such as "Our web server"
        first = ""
    names = dict.fromkeys(str(n) for n in (first, *others) if n)
    uses = [
        Use(
            kind=str(u.get("kind") or "site"),
            name=str(u["name"]),
            on=u.get("status") != "disabled",
        )
        for u in row.get("used_by") or []
        if isinstance(u, dict) and u.get("name")
    ]
    return Certificate(
        server=server,
        id=int(row["id"]),
        name=str(row.get("name") or f"Certificate {row['id']}")[:200],
        names=list(names)[:200],
        issuer=str(info.get("issuer_organization") or info.get("issuer_name") or "")[:200],
        expires=_time(info.get("not_after")),
        kind=kind,
        renews=auto in (1, 3),
        dns=how == "dns01",
        state=str(row.get("state") or ""),
        error=str(row.get("last_renewal_error") or row.get("last_error") or "")[:1000],
        path=str(row.get("ssl_certificate_path") or ""),
        key_path=str(row.get("ssl_certificate_key_path") or ""),
        used_by=uses,
        tells_use="renewal_method" in row,
    )


def same_file(path: str, written: str) -> bool:
    """Whether what a site names is this file. A path without "/" is in the folder of nginx."""
    if not path or not written or "$" in written:
        return False
    return path == written if written.startswith("/") else path.endswith(f"/{written}")


def check_name(name: str) -> str:
    name = " ".join(name.split())
    if not _NAME.fullmatch(name):
        raise ValueError(
            "Enter a name for the certificate, of up to 60 letters, digits, spaces and . _ -"
        )
    return name


def folder(name: str) -> str:
    """Where its files go, in the folder of nginx."""
    return f"ssl/{re.sub(r'[^a-z0-9._-]+', '-', name.lower())}"


# ------------------------------------------------------------------ uploads
@dataclass(frozen=True, slots=True)
class Pair:
    """A certificate with its key, ready for nginx."""

    names: list[str]
    expires: datetime
    chain: str  # PEM, its own first and then those that signed it
    key: str = field(repr=False)
    signed: bool = True  # with the certificate of who signed it, or by itself


def _blocks(data: bytes) -> list[tuple[bytes, bytes]]:
    """The PEM blocks in a file, each with its label. Not a pattern: one that looks for the end of
    each beginning takes seconds if there are many without an end."""
    found = []
    for part in data.split(b"-----BEGIN ")[1:]:
        label, _, rest = part.partition(b"-----")
        end = b"-----END " + label + b"-----"
        body, ended, _ = rest.partition(end)
        if ended:
            found.append((label, b"-----BEGIN " + label + b"-----" + body + end))
    return found


def read_upload(files: list[bytes], password: str = "") -> Pair:
    """The certificate and key in these files, in any order: PEM, DER or PKCS #12 (.pfx). Raises
    ValueError, which never repeats what is in them."""
    found: list[x509.Certificate] = []
    keys: list[PrivateKeyTypes] = []
    secret = password.encode() or None
    if any(len(data) > MAX_FILE for data in files):
        raise ValueError("One of the files is too large for a certificate.")
    for data in files:
        blocks = _blocks(data)
        if not blocks:
            _binary(data, secret, found, keys)
        for label, block in blocks:
            if label in (b"CERTIFICATE", b"TRUSTED CERTIFICATE", b"X509 CERTIFICATE"):
                try:
                    found.append(x509.load_pem_x509_certificate(block))
                except ValueError as exc:
                    raise ValueError("One of the certificates cannot be read.") from exc
            elif label.endswith(b"PRIVATE KEY"):
                keys.append(_key(block, secret))
    if not found:
        raise ValueError("There is no certificate in these files. Choose it together with its key.")
    if not keys:
        raise ValueError("There is no private key in these files. Choose it with the certificate.")
    return _pair(found, keys)


def _key(data: bytes, secret: bytes | None) -> PrivateKeyTypes:
    locked = b"ENCRYPTED" in data
    if locked and not secret:
        raise ValueError("The private key has a password. Enter it too.")
    try:
        return load_pem_private_key(data, secret if locked else None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        said = "The password of the private key is wrong." if locked else "It cannot be read."
        raise ValueError(f"The private key does not work. {said}") from exc


def _binary(
    data: bytes, secret: bytes | None, found: list[x509.Certificate], keys: list[PrivateKeyTypes]
) -> None:
    try:
        found.append(x509.load_der_x509_certificate(data))
        return
    except ValueError:
        pass
    try:
        keys.append(load_der_private_key(data, None))
        return
    except (ValueError, TypeError, UnsupportedAlgorithm):
        pass
    try:
        key, own, others = pkcs12.load_key_and_certificates(data, secret)
    except (ValueError, UnsupportedAlgorithm) as exc:
        # It says the same for a wrong password as for a file of another kind.
        raise ValueError(
            "One of the files is no certificate or key, or its password is missing or wrong. PEM, "
            "DER and PKCS #12 (.pfx) work."
        ) from exc
    found += [c for c in (own, *others) if c is not None]
    if key is not None:
        keys.append(key)


def _public(of: x509.Certificate | PrivateKeyTypes) -> bytes:
    return of.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


def _pair(found: list[x509.Certificate], keys: list[PrivateKeyTypes]) -> Pair:
    key, own = next(((k, c) for k in keys for c in found if _public(k) == _public(c)), (None, None))
    if key is None or own is None:
        raise ValueError("The private key does not belong to the certificate.")
    ends = own.not_valid_after_utc
    if ends <= datetime.now(UTC):
        raise ValueError(f"This certificate ended on {ends:%Y-%m-%d}.")
    if own.not_valid_before_utc > datetime.now(UTC) + timedelta(hours=1):
        raise ValueError(f"This certificate only starts on {own.not_valid_before_utc:%Y-%m-%d}.")
    # nginx sends them in this order, and browsers have the last one, which signed itself.
    chain, last = [own], own
    while last.issuer != last.subject:
        above = next((c for c in found if c.subject == last.issuer and c not in chain), None)
        if above is None or above.issuer == above.subject:
            break
        chain.append(above)
        last = above
    signed = own.issuer == own.subject or any(c.subject == own.issuer for c in found)
    pem = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()
    text = "".join(c.public_bytes(Encoding.PEM).decode() for c in chain)
    return Pair(names=_names(own), expires=ends, chain=text, key=pem, signed=signed)


def _names(own: x509.Certificate) -> list[str]:
    try:
        more = own.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (x509.ExtensionNotFound, ValueError):  # browsers no longer look at the other name
        said = own.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        return [str(a.value) for a in said][:1]
    ips: list[ipaddress.IPv4Address | Any] = more.get_values_for_type(x509.IPAddress)
    return [*more.get_values_for_type(x509.DNSName), *map(str, ips)]
