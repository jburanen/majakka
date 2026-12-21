"""Ping: which address an entry stands for, whether it answers, and when it last did."""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime

from majakka.core.plugins import PingReply, PluginContext

from .server import ServerState, entry_id, identity

REPLIES = "replies"  # in the store: address -> when it last answered


def _usable(address: str) -> str | None:
    """Without those that say nothing about a machine, such as 127.0.0.1: that is Majakka."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return None
    unusable = (
        ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved
    )
    return None if unusable else str(ip)


def addresses(state: ServerState) -> dict[str, str]:
    """What to ping for each entry, by its id. Only A entries are pinged."""
    return {
        entry_id(identity(z.name, e.name, e.type, e.value)): found
        for z in state.zones
        for e in z.entries
        if e.type == "A" and (found := _usable(e.value))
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

    async def run(
        self, wanted: Collection[str], known: Collection[str] | None, *, only_new: bool = False
    ) -> None:
        """Ping the ``wanted`` ones, or only those without a result. ``known``: all addresses that
        there are, to forget others."""
        for gone in self._results.keys() - set(wanted):
            del self._results[gone]
        await asyncio.gather(
            *map(self._check, (a for a in wanted if not (only_new and a in self._results)))
        )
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
