"""The addresses of names in DNS, remembered for a while: to find out which host an item is."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import time
from collections.abc import Iterable

FRESH, FAILED_FRESH = 600, 120  # seconds that an answer, and that there was none, is good for
AT_ONCE = 8
_NAME = re.compile(r"[A-Za-z0-9_]([A-Za-z0-9_-]*[A-Za-z0-9_])?(\.[A-Za-z0-9_-]+)*\.?")
Addresses = frozenset[str]


def address(text: str) -> str:
    """An IP address in its usual form, or "" if it is not one."""
    try:
        return str(ipaddress.ip_address(text.strip().strip("[]")))
    except ValueError:
        return ""


async def resolve(name: str) -> Addresses:
    """Not those that every machine has, such as 127.0.0.1."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(name, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return frozenset()
    ips = {ipaddress.ip_address(str(f[4][0]).partition("%")[0]) for f in found}
    return frozenset(str(i) for i in ips if not (i.is_loopback or i.is_link_local))


class Lookups:
    def __init__(self) -> None:
        self._known: dict[str, tuple[Addresses, float]] = {}  # with when it is to be asked again
        self._asking: dict[str, asyncio.Task[None]] = {}
        self._limit = asyncio.Semaphore(AT_ONCE)

    async def find(self, names: Iterable[str], wait: float) -> dict[str, Addresses]:
        """The addresses of each name, and of an address itself. Waits so many seconds at most:
        what is not known by then has none, and is for the next time."""
        names = set(names)
        found = {n: frozenset({ip}) for n in names if (ip := address(n))}
        asked = {n for n in names - found.keys() if len(n) <= 253 and _NAME.fullmatch(n)}
        now = time.monotonic()
        for n in asked:
            if n not in self._asking and self._known.get(n, (None, 0.0))[1] <= now:
                self._asking[n] = asyncio.create_task(self._ask(n))
        # Those with an old answer do not have to wait for the new one.
        if tasks := [self._asking[n] for n in asked if n in self._asking and n not in self._known]:
            await asyncio.wait(tasks, timeout=wait)
        nothing: tuple[Addresses, float] = (frozenset(), 0.0)
        return {n: found.get(n) or self._known.get(n, nothing)[0] for n in names}

    async def _ask(self, name: str) -> None:
        try:
            async with self._limit:
                found = await resolve(name)
            again = time.monotonic() + (FRESH if found else FAILED_FRESH)
            self._known[name] = (found, again)
        finally:
            self._asking.pop(name, None)
