"""SSH host keys: which keys a host's address may present.

Keys trusted in the web UI or API are stored per address and port. If there are
any for an address they are the only ones accepted; the ``known_hosts`` file
counts for addresses without stored keys. Keys the file marks as revoked are
always refused.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import asyncssh
from asyncssh.known_hosts import KnownHostsArg
from sqlalchemy import select

from majakka.core.db import Database, HostKeyRecord
from majakka.core.logbook import ActivityLog, AuditLog
from majakka.core.models import Host
from majakka.log import get_logger

log = get_logger(__name__)

SCAN_TIMEOUT = 10  # seconds per connection
# One connection per group: a server presents a single key each time.
SCAN_ALGORITHMS = (
    ("ssh-ed25519",),
    ("ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521"),
    ("rsa-sha2-512", "rsa-sha2-256"),
)
_PORT_RE = re.compile(r"\[([^\]]+)\]:(\d{1,5})")

Endpoint = tuple[str, int]


class HostKeyError(ConnectionError):
    """A host key cannot be trusted, read or fetched. The message is for the user."""


class HostKeyChangedError(HostKeyError):
    """The host presents another key than the trusted one."""


@dataclass(frozen=True)
class HostKey:
    algorithm: str
    fingerprint: str
    public_key: str  # "<algorithm> <base64>"


class KeySource(StrEnum):
    STORED = "stored"  # trusted in the web UI or API
    FILE = "file"  # known_hosts
    NONE = "none"


class KeyState(StrEnum):
    TRUSTED = "trusted"
    NEW = "new"
    CHANGED = "changed"  # another key of the same type is trusted


@dataclass
class ImportResult:
    added: int = 0
    replaced: int = 0
    unchanged: int = 0
    skipped: list[str] = field(default_factory=list)  # "line 3: reason"


def endpoint(host: Host) -> Endpoint:
    c = host.connection
    return c.address.lower(), c.port or 22


def display(host: str, port: int) -> str:
    """The way known_hosts writes it."""
    return host if port == 22 else f"[{host}]:{port}"


def parse_key(text: str) -> HostKey:
    try:
        return _host_key(asyncssh.import_public_key(text.strip()))
    except (asyncssh.KeyImportError, ValueError) as exc:
        raise HostKeyError("not a valid SSH public key") from exc


def _host_key(key: asyncssh.SSHKey) -> HostKey:
    public = " ".join(key.export_public_key("openssh").decode().split()[:2])
    return HostKey(public.split()[0], key.get_fingerprint(), public)


def compare(offered: Iterable[HostKey], known: Iterable[HostKey]) -> dict[str, KeyState]:
    """The state of each offered key, by fingerprint."""
    known = list(known)
    trusted = {k.fingerprint for k in known}
    types = {k.algorithm for k in known}
    return {
        k.fingerprint: KeyState.TRUSTED
        if k.fingerprint in trusted
        else KeyState.CHANGED
        if k.algorithm in types
        else KeyState.NEW
        for k in offered
    }


class HostKeyService:
    def __init__(
        self, db: Database, audit: AuditLog, activity: ActivityLog, known_hosts: Path
    ) -> None:
        self._db = db
        self._audit = audit
        self._activity = activity
        self._path = known_hosts
        # With an address whose stored keys changed.
        self.on_change: Callable[[Endpoint], None] = lambda _: None

    # ------------------------------------------------------------------ lookups
    async def all(self) -> list[HostKeyRecord]:
        query = select(HostKeyRecord).order_by(
            HostKeyRecord.host, HostKeyRecord.port, HostKeyRecord.algorithm
        )
        async with self._db.session() as s:
            return list((await s.execute(query)).scalars())

    async def stored(self, host: str, port: int) -> list[HostKey]:
        return _by_endpoint(await self.all()).get((host, port), [])

    async def known(self, host: Host) -> tuple[list[HostKey], KeySource]:
        return (await self.known_for([host]))[host.id]

    async def known_for(self, hosts: list[Host]) -> dict[str, tuple[list[HostKey], KeySource]]:
        """The trusted keys of each host, and where they come from."""
        stored = _by_endpoint(await self.all())
        try:
            file = self._file()
        except HostKeyError:
            file = None  # connecting reports it
        out = {}
        for t in hosts:
            at = endpoint(t)
            if at in stored:
                out[t.id] = (stored[at], KeySource.STORED)
                continue
            keys, authorities, _ = _match(file, at) if file else ([], [], [])
            out[t.id] = (
                [_host_key(k) for k in keys],
                KeySource.FILE if keys or authorities else KeySource.NONE,
            )
        return out

    async def known_hosts_for(self, host: Host) -> KnownHostsArg:
        """The ``known_hosts`` argument for asyncssh. None turns checking off."""
        if not host.connection.verify_host_key:
            return None
        at = endpoint(host)
        stored = await self.stored(*at)
        file = self._file()
        if stored:
            keys = [asyncssh.import_public_key(k.public_key) for k in stored]
            return (keys, [], _match(file, at)[2] if file else [], [], [], [], [])
        if file is None:
            raise HostKeyError(
                f"No host key is trusted for {display(*at)}. "
                "Fetch and accept it on its SSH host key page."
            )
        return file

    def _file(self) -> asyncssh.SSHKnownHosts | None:
        if not self._path.is_file():
            return None
        try:
            return asyncssh.import_known_hosts(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.error("host_keys.file_unreadable", error=repr(exc))
            raise HostKeyError("The known_hosts file cannot be read.") from exc

    # ------------------------------------------------------------------ changes
    async def scan(self, host: Host) -> list[HostKey]:
        """The keys the host presents right now. This trusts nothing."""
        try:
            found = await self._scan(host.connection.address, host.connection.port or 22)
        except HostKeyError as exc:
            await self._activity.record(
                "hostkey.scan", host, success=False, detail={"reason": str(exc)[:300]}
            )
            raise
        await self._activity.record(
            "hostkey.scan", host, detail={"fingerprints": [k.fingerprint for k in found]}
        )
        return found

    @staticmethod
    async def _scan(host: str, port: int) -> list[HostKey]:
        found: list[HostKey] = []
        for algorithms in SCAN_ALGORITHMS:
            try:
                async with asyncio.timeout(SCAN_TIMEOUT):
                    key = await asyncssh.get_server_host_key(
                        host, port, server_host_key_algs=list(algorithms), config=None
                    )
            except asyncssh.KeyExchangeFailed:
                continue  # the server has no key of this type
            except (OSError, asyncssh.Error) as exc:  # TimeoutError is an OSError
                reason = "timed out" if isinstance(exc, TimeoutError) else str(exc)
                raise HostKeyError(f"Cannot connect to {display(host, port)}: {reason}") from exc
            if key is not None:
                found.append(_host_key(key))
        if not found:
            raise HostKeyError(f"{display(host, port)} did not present a supported host key.")
        return found

    async def trust(self, host: str, port: int, keys: list[HostKey]) -> None:
        """Accept exactly these keys for an address, in place of earlier ones."""
        if not keys:
            raise HostKeyError("No host key was given.")
        replaced = await self._save((host, port), keys, replace_all=True)
        await self._audit.record(
            "hostkey.trust",
            display(host, port),
            fingerprints=[k.fingerprint for k in keys],
            replaced=replaced,
        )

    async def delete(self, key_id: int) -> None:
        async with self._db.session() as s:
            rec = await s.get(HostKeyRecord, key_id)
            if rec is None:
                raise HostKeyError("There is no such host key.")
            await s.delete(rec)
            await s.commit()
        self.on_change((rec.host, rec.port))
        await self._audit.record(
            "hostkey.delete", display(rec.host, rec.port), fingerprint=rec.fingerprint
        )

    async def forget(self, host: str, port: int) -> None:
        """Delete every stored key of an address."""
        async with self._db.session() as s:
            query = select(HostKeyRecord).where(
                HostKeyRecord.host == host, HostKeyRecord.port == port
            )
            gone = list((await s.execute(query)).scalars())
            for rec in gone:
                await s.delete(rec)
            await s.commit()
        if gone:
            self.on_change((host, port))
            await self._audit.record(
                "hostkey.delete", display(host, port), fingerprints=[r.fingerprint for r in gone]
            )

    async def import_text(
        self, text: str, hosts: list[Host], *, only: Endpoint | None = None
    ) -> ImportResult:
        """Store the keys in ``known_hosts`` or ``ssh-keyscan`` output.

        A key replaces stored keys of the same type for the same address. Hashed
        names can only be recognized if they belong to one of ``hosts``. With ``only``,
        keys for other addresses are skipped.
        """
        result = ImportResult()
        keys: dict[Endpoint, dict[str, HostKey]] = defaultdict(dict)
        candidates = {endpoint(t) for t in hosts}
        for number, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                names, key = _parse_line(line, candidates)
                if only is not None:
                    if only not in names:
                        raise HostKeyError(f"not for {display(*only)}")
                    names = [only]
            except HostKeyError as exc:
                result.skipped.append(f"line {number}: {exc}")
                continue
            for at in names:
                keys[at][key.fingerprint] = key
        for at, found in keys.items():
            before = {k.fingerprint for k in await self.stored(*at)}
            replaced = await self._save(at, list(found.values()), replace_all=False)
            new = [f for f in found if f not in before]
            result.added += len(new)
            result.unchanged += len(found) - len(new)
            result.replaced += len(replaced)
            if new or replaced:
                await self._audit.record(
                    "hostkey.import", display(*at), fingerprints=new, replaced=replaced
                )
        return result

    async def _save(self, at: Endpoint, keys: list[HostKey], *, replace_all: bool) -> list[str]:
        """Returns the fingerprints of the keys that are no longer trusted."""
        wanted = {k.fingerprint: k for k in keys}
        types = {k.algorithm for k in keys}
        replaced = []
        async with self._db.session() as s:
            query = select(HostKeyRecord).where(
                HostKeyRecord.host == at[0], HostKeyRecord.port == at[1]
            )
            for rec in (await s.execute(query)).scalars():
                if rec.fingerprint in wanted:
                    del wanted[rec.fingerprint]
                elif replace_all or rec.algorithm in types:
                    replaced.append(rec.fingerprint)
                    await s.delete(rec)
            for k in wanted.values():
                s.add(
                    HostKeyRecord(
                        host=at[0],
                        port=at[1],
                        algorithm=k.algorithm,
                        fingerprint=k.fingerprint,
                        public_key=k.public_key,
                    )
                )
            await s.commit()
        if wanted or replaced:
            self.on_change(at)
        return replaced


def _by_endpoint(records: Iterable[HostKeyRecord]) -> dict[Endpoint, list[HostKey]]:
    out: dict[Endpoint, list[HostKey]] = defaultdict(list)
    for r in records:
        out[r.host, r.port].append(HostKey(r.algorithm, r.fingerprint, r.public_key))
    return dict(out)


def _match(
    file: asyncssh.SSHKnownHosts, at: Endpoint
) -> tuple[list[asyncssh.SSHKey], list[asyncssh.SSHKey], list[asyncssh.SSHKey]]:
    """Trusted, CA and revoked keys in the file."""
    found = file.match(at[0], "", None if at[1] == 22 else at[1])
    return list(found[0]), list(found[1]), list(found[2])


def _parse_line(line: str, candidates: set[Endpoint]) -> tuple[list[Endpoint], HostKey]:
    if line.startswith("@"):
        raise HostKeyError("certificate authorities and revoked keys only work in the file")
    names, _, data = line.partition(" ")
    key = parse_key(data)
    if names.startswith("|"):
        found = [at for at in candidates if _hash_matches(names, display(*at))]
        if not found:
            raise HostKeyError("the hashed name is not the address of a host")
        return found, key
    out = []
    for name in names.lower().split(","):
        if not name or any(c in name for c in "*?!"):
            raise HostKeyError("patterns are not supported")
        m = _PORT_RE.fullmatch(name)
        host, port = (m[1], int(m[2])) if m else (name, 22)
        if len(host) > 255 or not 1 <= port <= 65535:
            raise HostKeyError("not a valid host name")
        out.append((host, port))
    return out, key


def _hash_matches(pattern: str, name: str) -> bool:
    try:
        _, magic, salt, expected = pattern.split("|")
        # SHA-1 is what OpenSSH's HashKnownHosts uses; it only hides names.
        made = hmac.new(base64.b64decode(salt), name.encode(), hashlib.sha1).digest()
        return magic == "1" and hmac.compare_digest(made, base64.b64decode(expected))
    except (ValueError, binascii.Error):
        return False
