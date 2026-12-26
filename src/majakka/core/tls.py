"""The certificate with which Majakka serves HTTPS itself, for those without a reverse proxy.

It comes from the web UI, or from files named in the environment (``MAJAKKA_TLS_CERT_FILE`` and
``MAJAKKA_TLS_KEY_FILE``), which then win. One from the web UI is kept together with its private
key as one entry of an encrypted vault that nothing else reads. web/https.py listens with it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import secrets as pysecrets
import ssl
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from majakka.config import Settings
from majakka.core.auth.urls import parse_origin
from majakka.core.db import Database
from majakka.core.logbook import AuditLog
from majakka.core.secrets import SecretVault
from majakka.log import get_logger

log = get_logger(__name__)

TLS_VAULT = "tls-vault"  # in the data directory
ENTRY = "https"  # the only one in it: the private key, then the certificates, in PEM
REDIRECT_KEY = "https_redirect"  # the https address that plain requests are sent to, or ""
MAX_FILE = 200_000  # bytes
RELOAD_SECONDS = 300  # how often to look whether the files of the environment changed
WARN_DAYS = 14


@dataclass(frozen=True)
class Identity:
    """A certificate with its private key, checked to belong together."""

    key: str  # PEM, not encrypted: never show or log it
    chain: str  # PEM: the certificate of Majakka first, then those of the authorities
    names: tuple[str, ...]
    issuer: str
    since: datetime
    until: datetime
    sha256: str  # "AB:CD:..."

    def __repr__(self) -> str:
        return f"Identity({', '.join(self.names)})"

    @property
    def days_left(self) -> int:
        return (self.until - datetime.now(UTC)).days

    def described(self) -> str:
        """For the audit log."""
        return f"{', '.join(self.names)}, until {self.until:%Y-%m-%d}, SHA-256 {self.sha256}"


def read_identity(certificate: bytes, key: bytes = b"", passphrase: str = "") -> Identity:
    """From PEM, or a PKCS#12 file (.pfx, .p12) that has both. The key can also be in the same PEM
    as the certificate. Raises ValueError with a message for the user, never with what was in it."""
    if len(certificate) > MAX_FILE or len(key) > MAX_FILE:
        raise ValueError("The file is too large for a certificate or key.")
    if not certificate.strip():
        raise ValueError("Choose or paste a certificate.")
    password = passphrase.encode() or None
    private: Any
    if b"-----BEGIN" in certificate:
        try:
            certs = x509.load_pem_x509_certificates(certificate)
        except ValueError as exc:
            raise ValueError("There is no certificate in PEM that can be read.") from exc
        private = _read_key(key if key.strip() else certificate, password)
    else:
        try:
            private, own, more = pkcs12.load_key_and_certificates(certificate, password)
        except (ValueError, UnsupportedAlgorithm) as exc:
            raise ValueError(
                "The certificate is neither PEM nor a PKCS#12 file (.pfx) that opens with this "
                "passphrase."
            ) from exc
        certs = [c for c in (own, *more) if c is not None]
        if private is None:
            raise ValueError("The file has no private key: export the certificate with its key.")
    spki = (ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
    public = private.public_key().public_bytes(*spki)
    own = next((c for c in certs if c.public_key().public_bytes(*spki) == public), None)
    if own is None:
        raise ValueError("The private key does not belong to the certificate.")
    pem = private.private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()
    ).decode()
    chain = "".join(c.public_bytes(ser.Encoding.PEM).decode() for c in _in_order(own, certs))
    digest = hashlib.sha256(own.public_bytes(ser.Encoding.DER)).hexdigest().upper()
    found = Identity(
        key=pem,
        chain=chain,
        names=_names(own),
        issuer=own.issuer.rfc4514_string(),
        since=own.not_valid_before_utc,
        until=own.not_valid_after_utc,
        sha256=":".join(digest[i : i + 2] for i in range(0, len(digest), 2)),
    )
    server_context(found)  # does OpenSSL accept it?
    return found


def _read_key(data: bytes, password: bytes | None) -> Any:
    begin = re.search(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", data)
    if begin is None:
        raise ValueError("Choose or paste the private key of the certificate too, in PEM.")
    try:
        return ser.load_pem_private_key(data[begin.start() :], password)
    except TypeError as exc:  # encrypted without a passphrase, or the other way around
        raise ValueError(
            "Enter the passphrase of the private key."
            if password is None
            else "The private key has no passphrase: leave that empty."
        ) from exc
    except (ValueError, UnsupportedAlgorithm) as exc:
        raise ValueError("The private key cannot be read, or its passphrase is wrong.") from exc


def _in_order(own: x509.Certificate, certs: list[x509.Certificate]) -> list[x509.Certificate]:
    """Each one followed by that of its issuer. Those that do not belong to it are left out."""
    chain = [own]
    while chain[-1].issuer != chain[-1].subject:
        above = next((c for c in certs if c.subject == chain[-1].issuer and c not in chain), None)
        if above is None:
            break
        chain.append(above)
    return chain


def _names(cert: x509.Certificate) -> tuple[str, ...]:
    with contextlib.suppress(x509.ExtensionNotFound, ValueError):
        found = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = [
            *found.get_values_for_type(x509.DNSName),
            *map(str, found.get_values_for_type(x509.IPAddress)),
        ]
        if names:
            return tuple(names)
    common = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return tuple(str(a.value) for a in common) or (cert.subject.rfc4514_string() or "no name",)


def server_context(identity: Identity) -> ssl.SSLContext:
    """Raises ValueError with a message for the user."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Python only takes these from a file. The key is encrypted in it, with a passphrase that is
    # nowhere else.
    passphrase = pysecrets.token_bytes(32).hex()
    key = ser.load_pem_private_key(identity.key.encode(), None).private_bytes(
        ser.Encoding.PEM,
        ser.PrivateFormat.PKCS8,
        ser.BestAvailableEncryption(passphrase.encode()),
    )
    with tempfile.TemporaryDirectory(prefix="majakka-") as folder:
        path = Path(folder) / "identity"
        path.write_bytes(key + identity.chain.encode())
        try:
            context.load_cert_chain(path, password=passphrase)
        except ssl.SSLError as exc:
            reason = exc.reason or "unknown reason"
            raise ValueError(f"This certificate cannot be used for HTTPS: {reason}.") from exc
    return context


class TlsService:
    def __init__(
        self, db: Database, audit: AuditLog, vault: SecretVault, configured: Settings
    ) -> None:
        self._db = db
        self._audit = audit
        self._vault = vault
        self._files = (configured.tls_cert_file.strip(), configured.tls_key_file.strip())
        self.port = configured.tls_port
        self.identity: Identity | None = None
        self.context: ssl.SSLContext | None = None
        self.redirect = ""
        self.error = ""  # why the certificate cannot be used, for the settings page
        self.listening = False  # these two are kept by web/https.py
        self.listen_error = ""
        self._task: asyncio.Task[None] | None = None

        async def nothing() -> None: ...

        self.on_change: Callable[[], Awaitable[None]] = nothing

    @property
    def from_files(self) -> bool:
        """Set in the environment, so it cannot be changed in the web UI."""
        return any(self._files)

    # ------------------------------------------------------------------ loading
    async def load(self) -> None:
        self.redirect = parse_origin(str(await self._db.get_setting(REDIRECT_KEY, "") or " ")) or ""
        try:
            found = await asyncio.to_thread(self._read)
        except ValueError as exc:
            self.error = str(exc)
            log.error("https.certificate_not_usable", error=self.error)
            return
        if found is not None:
            self._use(found)

    def _read(self) -> Identity | None:
        if self.from_files:
            cert, key = self._files
            try:
                # Without a key file: the key is in the same file.
                return read_identity(
                    Path(cert).read_bytes() if cert else b"", Path(key).read_bytes() if key else b""
                )
            except OSError as exc:
                raise ValueError(f"Cannot read {exc.filename}: {exc.strerror}.") from exc
        saved = self._vault.get(ENTRY)
        return read_identity(saved.reveal().encode()) if saved else None

    def _use(self, identity: Identity) -> None:
        self.context = server_context(identity)
        self.identity = identity
        self.error = ""
        if identity.days_left < WARN_DAYS:
            log.warning("https.certificate_expires", until=f"{identity.until:%Y-%m-%d}")

    async def reload(self) -> None:
        """Read the files again, such as after a renewal. One that is wrong changes nothing."""
        try:
            found = await asyncio.to_thread(self._read)
        except ValueError as exc:
            if self.error != str(exc):
                self.error = str(exc)
                log.error("https.certificate_not_usable", error=self.error)
            return
        self.error = ""
        if found is not None and found != self.identity:
            self._use(found)
            log.info("https.certificate_reloaded", until=f"{found.until:%Y-%m-%d}")
            await self.on_change()

    def start(self) -> None:
        if self.from_files:
            self._task = asyncio.create_task(self._reload_regularly())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _reload_regularly(self) -> None:
        while True:
            await asyncio.sleep(RELOAD_SECONDS)
            try:
                await self.reload()
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.error("https.reload_failed", error=repr(exc))

    # ------------------------------------------------------------------ changing
    async def save(self, identity: Identity) -> None:
        """Takes effect at once, for new connections. Raises ValueError."""
        self._check_changeable()
        now = datetime.now(UTC)
        if not identity.since <= now < identity.until:
            raise ValueError(
                f"The certificate is valid from {identity.since:%Y-%m-%d} until "
                f"{identity.until:%Y-%m-%d}, not today."
            )
        old = self.identity
        if identity == old:
            return
        await asyncio.to_thread(self._vault.put, ENTRY, identity.key + identity.chain)
        self._use(identity)
        await self.on_change()
        await self._audit.record(
            "settings.edit",
            "HTTPS certificate",
            old=old.described() if old else "none",
            new=identity.described(),
        )

    async def remove(self) -> None:
        self._check_changeable()
        old = self.identity
        await self.set_redirect("")  # there is nothing to send people to
        await asyncio.to_thread(self._vault.delete, ENTRY)
        self.identity = self.context = None
        self.error = self.listen_error = ""
        await self.on_change()
        await self._audit.record(
            "settings.edit",
            "HTTPS certificate",
            old=old.described() if old else "not usable",
            new="none",
        )

    def _check_changeable(self) -> None:
        if self.from_files:
            raise ValueError("The certificate is set in the environment: change it there.")

    async def set_redirect(self, origin: str) -> None:
        """``origin``: the https address that was just seen to work, or "" for no redirect."""
        old = self.redirect
        if origin == old:
            return
        await self._db.set_setting(REDIRECT_KEY, origin)
        self.redirect = origin
        await self._audit.record(
            "settings.edit", "Redirect to HTTPS", old=old or "off", new=origin or "off"
        )
