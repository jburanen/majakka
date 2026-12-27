"""Newer major versions of the OS of a host, such as Ubuntu 26.04 for one with 24.04, and when the
support of its own version ends.

The releases come from the public list of endoflife.date, once a day. Only the name of the OS is in
the request, such as "ubuntu": nothing about the hosts. What was read is kept, so that it is there
after a restart. It can be switched off in the general settings."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from majakka.core.db import Database
from majakka.log import get_logger

log = get_logger(__name__)

SOURCE = "https://endoflife.date/api/{product}.json"
KEY = "os_releases"  # the setting that keeps what was read
MAX_AGE = timedelta(hours=24)
CHECK_SECONDS = 600  # how often to look whether something is due, such as for a new kind of OS
RETRY = timedelta(hours=1)  # after a failure
TIMEOUT = 15
MAX_SIZE = 1_000_000  # bytes
SOON = timedelta(days=365)  # support that ends within this is pointed out

Version = tuple[int, ...]


@dataclass(frozen=True)
class Product:
    pattern: str  # of the names that access.os_name() makes. The groups are the version.
    label: str  # {} is the version
    stepwise: bool = False  # upgrades go through each version in between


PRODUCTS = {
    "ubuntu": Product(r"Ubuntu (\d+)\.(\d+)", "Ubuntu {}", stepwise=True),
    "debian": Product(r"Debian (\d+)", "Debian {}", stepwise=True),
    "proxmox-ve": Product(r"Proxmox VE (\d+)", "Proxmox VE {}", stepwise=True),
    "fedora": Product(r"Fedora(?: Linux)? (\d+)", "Fedora {}"),
    "rhel": Product(r"Red Hat Enterprise Linux (\d+)", "Red Hat Enterprise Linux {}"),
    "rocky-linux": Product(r"Rocky Linux (\d+)", "Rocky Linux {}"),
    "almalinux": Product(r"AlmaLinux (\d+)", "AlmaLinux {}"),
    "windows": Product(r"Windows (10|11) (\d\d)H(\d)", "Windows {}"),
    "windows-server": Product(r"Server (\d{4})( R2)?", "Server {}"),
}
# Only comes with some new devices. Others are never offered it, and it gets no later ones.
SPECIAL = {"windows": {(11, 26, 1)}}


_CYCLES = {
    "windows": re.compile(r"(10|11)-(\d\d)h(\d)-[ew]"),
    "windows-server": re.compile(r"(\d{4})(-r2)?"),
    "ubuntu": re.compile(r"(\d+)\.(\d+)"),
}


def _version(product: str, match: re.Match[str]) -> Version:
    if product == "windows-server":
        return int(match[1]), int(bool(match[2]))
    return tuple(int(g) for g in match.groups())


def parse(os: str) -> tuple[str, Version] | None:
    """The product and version of an OS, by the name that Majakka shows. None: not known."""
    for product, spec in PRODUCTS.items():
        if match := re.match(spec.pattern + r"(?![\w])", os):
            return product, _version(product, match)
    return None


def _is_lts(version: Version) -> bool:
    """Of Ubuntu."""
    return version[0] % 2 == 0 and version[1] == 4


def _release(product: str, entry: dict[str, Any]) -> Version | None:
    """The version of an entry in the list. None: not one to upgrade to."""
    cycle = str(entry.get("cycle", ""))
    if product == "windows":
        found = re.fullmatch(r"(10|11)-(\d\d)h(\d)(?:-[ew])?", cycle)
    elif product == "windows-server":
        found = re.fullmatch(r"(\d{4})(-r2)?", cycle, re.IGNORECASE)
    elif product == "ubuntu":
        found = re.fullmatch(r"(\d+)\.(\d+)", cycle)
    else:
        found = re.fullmatch(r"(\d+)", cycle)
    if not found:
        return None
    version = _version(product, found)
    if version in SPECIAL.get(product, ()):
        return None
    # Ubuntu offers an LTS version to the one before it from its first point release on.
    if product == "ubuntu" and _is_lts(version) and str(entry.get("latest", "")).count(".") < 2:
        return None
    return version


def read_releases(product: str, entries: Any) -> dict[str, str]:
    """Version, as text -> the day it was released. Raises ValueError if it is no such list."""
    if not isinstance(entries, list):
        raise ValueError("not a list of releases")
    found: dict[str, str] = {}
    for entry in entries:
        if isinstance(entry, dict) and (version := _release(product, entry)):
            day = date.fromisoformat(str(entry.get("releaseDate")))
            found[".".join(map(str, version))] = day.isoformat()
    if not found:
        raise ValueError("no releases in the list")
    return found


def read_ends(product: str, entries: list[dict[str, Any]]) -> dict[str, str]:
    """Version, as text -> the day when its free security updates end. For Windows 10 and 11 with
    "-e" or "-w", as Enterprise and Education have more time than the others."""
    found: dict[str, str] = {}
    for entry in entries:
        cycle, end = str(entry.get("cycle", "")).lower(), entry.get("eol")
        if not isinstance(end, str):
            continue  # no day is known yet
        for text in (cycle, f"{cycle}-e", f"{cycle}-w") if product == "windows" else (cycle,):
            if match := _CYCLES.get(product, re.compile(r"(\d+)")).fullmatch(text):
                version = ".".join(map(str, _version(product, match)))
                edition = text[-2:] if product == "windows" else ""
                found[version + edition] = date.fromisoformat(end).isoformat()
    return found


def end_of_support(os: str, edition: str, ends: dict[str, dict[str, str]]) -> date | None:
    """``edition``: of Windows, see access.py. None: not known."""
    if (known := parse(os)) is None:
        return None
    product, version = known
    text = ".".join(map(str, version))
    if product == "windows":
        if not edition or re.search(r"LTS|IoT", edition):
            return None  # these have dates of their own
        text += "-e" if re.search(r"Enterprise|Education", edition) else "-w"
    day = ends.get(product, {}).get(text)
    return date.fromisoformat(day) if day else None


def _name(product: str, version: Version) -> str:
    if product == "ubuntu":
        text = f"{version[0]}.{version[1]:02}" + (" LTS" if _is_lts(version) else "")
    elif product == "windows":
        text = f"{version[0]} {version[1]}H{version[2]}"
    elif product == "windows-server":
        text = f"{version[0]}{' R2' if version[1] else ''}"
    else:
        text = str(version[0])
    return PRODUCTS[product].label.format(text)


def newer(os: str, releases: dict[str, dict[str, str]], today: date) -> str:
    """The newest major version for this OS, and the one to upgrade to first if that is another
    one. Empty if there is none, or it is not known."""
    if (known := parse(os)) is None:
        return ""
    product, version = known
    if version in SPECIAL.get(product, ()):
        return ""
    later = sorted(
        v
        for text, day in releases.get(product, {}).items()
        if (v := tuple(int(n) for n in text.split("."))) > version
        and date.fromisoformat(day) <= today
        # Who runs an LTS version of Ubuntu stays with those.
        and (product != "ubuntu" or not _is_lts(version) or _is_lts(v))
    )
    if not later:
        return ""
    text = f"{_name(product, later[-1])} is available"
    steps = PRODUCTS[product].stepwise and (product != "ubuntu" or _is_lts(version))
    if steps and later[0] != later[-1]:
        text += f". Upgrade to {_name(product, later[0])} first"
    return text


async def fetch(product: str) -> Any:
    async with (
        httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as http,
        http.stream("GET", SOURCE.format(product=product)) as answer,
    ):
        answer.raise_for_status()
        body = b""
        async for part in answer.aiter_bytes():
            body += part
            if len(body) > MAX_SIZE:
                raise ValueError("the list is too large")
        return httpx.Response(200, content=body).json()


class OsReleases:
    def __init__(
        self, db: Database, names: Callable[[], Iterable[str]], enabled: Callable[[], bool]
    ) -> None:
        """``names``: the OS of each host, as Majakka shows it."""
        self._db = db
        self._names = names
        self._enabled = enabled
        self._releases: dict[str, dict[str, str]] = {}
        self._ends: dict[str, dict[str, str]] = {}
        self._read_at: dict[str, datetime] = {}
        self._failed_at: dict[str, datetime] = {}
        self._task: asyncio.Task[None] | None = None

    def upgrade(self, os: str) -> str:
        """What to say about a newer major version. Empty: none, or not known."""
        return newer(os, self._releases, datetime.now(UTC).date()) if self._enabled() else ""

    def ends(self, os: str, edition: str) -> date | None:
        """The last day of support. None: not known."""
        return end_of_support(os, edition, self._ends) if self._enabled() else None

    def ends_soon(self, os: str, edition: str) -> date | None:
        """The same, only if that is in less than a year, or was before today."""
        day = self.ends(os, edition)
        return day if day and day < datetime.now(UTC).date() + SOON else None

    async def load(self) -> None:
        saved = await self._db.get_setting(KEY, {})
        try:
            for product, kept in saved.items():
                at = datetime.fromisoformat(kept["read_at"])
                releases = {str(v): str(day) for v, day in kept["releases"].items()}
                for version, day in releases.items():
                    [int(n) for n in version.split(".")]
                    date.fromisoformat(day)
                ends = {str(v): str(day) for v, day in kept["ends"].items()}
                for day in ends.values():
                    date.fromisoformat(day)
                self._releases[product], self._ends[product] = releases, ends
                self._read_at[product] = at
        except (AttributeError, KeyError, TypeError, ValueError):  # from another version
            self._releases, self._ends, self._read_at = {}, {}, {}

    async def refresh(self) -> None:
        """Read the lists that are due, only for what the hosts run. Never raises for a list that
        cannot be read: what is known stays, and it is tried again later."""
        if not self._enabled():
            return
        now = datetime.now(UTC)
        changed = False
        for product in sorted({p[0] for name in self._names() if (p := parse(name))}):
            read, failed = self._read_at.get(product), self._failed_at.get(product)
            if (read and now - read < MAX_AGE) or (failed and now - failed < RETRY):
                continue
            try:
                entries = await fetch(product)
                releases = read_releases(product, entries)
                ends = read_ends(product, [e for e in entries if isinstance(e, dict)])
            except (httpx.HTTPError, ValueError) as exc:
                self._failed_at[product] = now
                log.warning("os_releases.not_read", product=product, error=type(exc).__name__)
                continue
            self._releases[product], self._ends[product] = releases, ends
            self._read_at[product] = now
            changed = True
        if changed:
            kept = {
                p: {
                    "read_at": self._read_at[p].isoformat(),
                    "releases": self._releases[p],
                    "ends": self._ends[p],
                }
                for p in self._releases
            }
            await self._db.set_setting(KEY, kept)

    async def _run(self) -> None:
        while True:
            try:
                await self.refresh()
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.error("os_releases.failed", error=repr(exc))
            await asyncio.sleep(CHECK_SECONDS)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
