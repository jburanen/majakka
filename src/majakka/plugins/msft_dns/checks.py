"""Ping: which address an entry stands for, whether it answers, and when it last did."""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime

from majakka.core.plugins import PingReply, PluginContext

from .server import Entry, ServerState, entry_id, identity

REPLIES = "replies"  # in the store: address -> when it last answered
MAX_ALIASES = 8  # in a row
_TARGETS = {"CNAME", "MX", "NS", "SRV"}  # their value ends with the name of a machine


def _full(name: str, zone: str) -> str:
    return (zone if name == "@" else f"{name}.{zone}").casefold()


def _reversed(name: str) -> str | None:
    """The address that the full name of a PTR entry is about."""
    if name.endswith(".in-addr.arpa"):
        parts = name.removesuffix(".in-addr.arpa").split(".")
        text = ".".join(reversed(parts)) if len(parts) == 4 else ""
    elif name.endswith(".ip6.arpa"):
        digits = "".join(reversed(name.removesuffix(".ip6.arpa").split(".")))
        text = ":".join(digits[i : i + 4] for i in range(0, 32, 4)) if len(digits) == 32 else ""
    else:
        text = ""
    return text or None


def _usable(address: str | None) -> str | None:
    """Without those that say nothing about a machine, such as 127.0.0.1: that is Majakka."""
    if not address:
        return None
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:  # a name
        return address if len(address) < 254 and "*" not in address else None
    unusable = (
        ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved
    )
    return None if unusable else str(ip)


def addresses(state: ServerState) -> dict[str, str]:
    """What to ping for each entry, by its id. Names are looked up in the zones of the server
    itself. Entries that are not about a machine, such as TXT, are left out."""
    known: dict[str, dict[str, str]] = {}  # full name -> type -> value; the first one
    for z in state.zones:
        for e in z.entries:
            if e.type in ("A", "AAAA", "CNAME"):
                known.setdefault(_full(e.name, z.name), {}).setdefault(e.type, e.value)

    def look_up(name: str) -> str:
        name = name.casefold().rstrip(".")
        for _ in range(MAX_ALIASES):
            found = known.get(name, {})
            if address := found.get("A") or found.get("AAAA"):
                return address
            if "CNAME" not in found:
                break
            name = found["CNAME"].casefold().rstrip(".")
        return name  # of another server: the resolver of Majakka may know it

    def address(e: Entry, zone: str) -> str | None:
        if e.type in ("A", "AAAA"):
            return e.value
        if e.type == "PTR":
            return _reversed(_full(e.name, zone))
        words = e.value.split()
        return look_up(words[-1]) if e.type in _TARGETS and words else None

    return {
        entry_id(identity(z.name, e.name, e.type, e.value)): found
        for z in state.zones
        for e in z.entries
        if (found := _usable(address(e, z.name)))
    }


def short_date(day: date) -> str:
    """Such as 26/3/9, for the 9th of March 2026."""
    return f"{day:%y}/{day.month}/{day.day}"


@dataclass(frozen=True, slots=True)
class Check:
    reply: PingReply | None  # None: not tried yet
    last: datetime | None  # when it last answered


class Checks:
    """The latest result for each address, and in the store when it last answered."""

    def __init__(self, ctx: PluginContext) -> None:
        self._ctx = ctx
        self._results: dict[str, PingReply] = {}
        self._last: dict[str, datetime] = {}
        self._saved: dict[str, date] = {}

    async def load(self) -> None:
        entry = await self._ctx.store.get(REPLIES)
        for address, at in (entry.value if entry else {}).items():
            self._last[address] = datetime.fromisoformat(at)
        self._saved = self._days()

    def _days(self) -> dict[str, date]:
        return {address: at.astimezone().date() for address, at in self._last.items()}

    def get(self, address: str) -> Check:
        return Check(self._results.get(address), self._last.get(address))

    def forget_results(self) -> None:
        """Pings are off: what was found gets old."""
        self._results.clear()

    async def run(self, wanted: Collection[str], known: Collection[str] | None) -> None:
        """Ping the ``wanted`` ones. ``known``: all addresses that there are, to forget others."""
        for gone in self._results.keys() - set(wanted):
            del self._results[gone]
        await asyncio.gather(*map(self._check, wanted))
        if known is not None:
            for gone in self._last.keys() - set(known):
                del self._last[gone]
        await self.save()

    async def _check(self, address: str) -> None:
        reply = await self._ctx.ping(address)
        self._results[address] = reply
        if reply.ok:
            self._last[address] = datetime.now(UTC)

    async def save(self) -> None:
        """Only if a day changed: that is all that is shown."""
        days = self._days()
        if days == self._saved:
            return
        value = {address: at.isoformat(timespec="seconds") for address, at in self._last.items()}
        await self._ctx.store.set(REPLIES, value)
        self._saved = days
