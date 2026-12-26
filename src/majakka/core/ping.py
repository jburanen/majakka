"""Ping: whether the hosts that ask for it answer. The latest result is in memory.

Uses unprivileged ICMP sockets, so the container needs no extra capability. The
kernel setting ``net.ipv4.ping_group_range`` must allow it; Docker does by default.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import socket
import struct
import time
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel

from majakka.core.events import EventBus
from majakka.core.inventory import InventoryService
from majakka.core.models import Event, Host
from majakka.core.plugins.ping import PingReply
from majakka.log import get_logger

log = get_logger(__name__)

INTERVAL = 60  # seconds between rounds, unless the settings say otherwise
ATTEMPTS = 3
TIMEOUT = 2  # seconds per attempt
CONCURRENCY = 50


class PingState(StrEnum):
    UP = "up"
    DOWN = "down"
    WAITING = "waiting"  # no result yet
    UNAVAILABLE = "unavailable"  # Majakka is not allowed to ping


class PingStatus(BaseModel):
    state: PingState
    latency_ms: float | None = None
    message: str = ""
    checked_at: datetime | None = None
    since: datetime | None = None  # when the state last changed


class PingUnavailableError(Exception):
    pass


async def ping(address: str) -> tuple[float | None, str]:
    """Round-trip time in milliseconds, or None and why there was no answer."""
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout(TIMEOUT * ATTEMPTS):
            found = await loop.getaddrinfo(address.strip("[]"), None, type=socket.SOCK_DGRAM)
    except (OSError, UnicodeError):  # TimeoutError is an OSError
        return None, "The name cannot be looked up"
    family, _, _, _, where = found[0]
    v6 = family == socket.AF_INET6
    protocol = socket.IPPROTO_ICMPV6 if v6 else socket.IPPROTO_ICMP
    try:
        sock = socket.socket(family, socket.SOCK_DGRAM, protocol)
    except OSError as exc:
        raise PingUnavailableError(str(exc)) from exc
    with sock:
        sock.setblocking(False)
        reason = "No reply"
        for number in range(ATTEMPTS):
            token = secrets.token_bytes(16)
            started = time.perf_counter()
            try:
                sock.connect(where)
                sock.send(_echo_request(128 if v6 else 8, number, token))
                async with asyncio.timeout(TIMEOUT):
                    # Skip late answers to an earlier attempt.
                    while not (await loop.sock_recv(sock, 1024)).endswith(token):
                        pass
                return (time.perf_counter() - started) * 1000, ""
            except TimeoutError:
                reason = "No reply"
            except OSError as exc:
                reason = exc.strerror or "No reply"
                await asyncio.sleep(0.2)
        return None, reason


def _echo_request(type_: int, number: int, payload: bytes) -> bytes:
    # The kernel fills in the identifier, and the checksum.
    return struct.pack("!BBHHH", type_, 0, 0, 0, number) + payload


class PluginPings:
    """``ctx.ping()``. These have their own limit, so that hosts never wait for them."""

    def __init__(self) -> None:
        self._limit = asyncio.Semaphore(CONCURRENCY)

    async def ping(self, address: str) -> PingReply:
        async with self._limit:
            try:
                latency, message = await ping(address)
            except PingUnavailableError as exc:
                return PingReply(ok=None, message=f"Majakka is not allowed to ping: {exc}")
        if latency is None:
            return PingReply(ok=False, message=message)
        return PingReply(ok=True, latency_ms=round(latency, 1))


class PingMonitor:
    def __init__(
        self,
        inventory: InventoryService,
        interval: Callable[[], int] = lambda: INTERVAL,
        events: EventBus | None = None,
    ) -> None:
        self._inventory = inventory
        self._events = events  # told when a host stops answering, or answers again
        # Seconds between rounds, as set in the settings. 0: no host is pinged.
        self._interval = interval
        self._results: dict[str, tuple[str, PingStatus]] = {}  # id -> address, status
        self._wake = asyncio.Event()
        self._limit = asyncio.Semaphore(CONCURRENCY)
        self._task: asyncio.Task[None] | None = None

    def status(self, host: Host) -> PingStatus | None:
        """None if the host is not to be pinged."""
        if not host.ping or not self._interval():
            return None
        address, status = self._results.get(host.id, ("", None))
        if status is None or address != host.connection.address:
            return PingStatus(state=PingState.WAITING)
        return status

    def check_soon(self) -> None:
        """Hosts changed: don't wait for the next round."""
        self._wake.set()

    async def check_all(self) -> None:
        hosts = [t for t in self._inventory.all() if t.ping] if self._interval() else []
        for gone in self._results.keys() - {t.id for t in hosts}:
            del self._results[gone]
        await asyncio.gather(*(self._check(t) for t in hosts))

    async def _check(self, host: Host) -> None:
        address = host.connection.address
        latency, message = None, ""
        async with self._limit:
            try:
                latency, message = await ping(address)
                state = PingState.DOWN if latency is None else PingState.UP
            except PingUnavailableError as exc:
                state, message = PingState.UNAVAILABLE, f"Majakka is not allowed to ping: {exc}"
        now = datetime.now(UTC)
        before = self._results.get(host.id)
        same = before is not None and before[0] == address and before[1].state is state
        if not same:
            log.info("ping.changed", host=host.id, state=state)
            answered = before is not None and before[0] == address
            if answered and before and {before[1].state, state} == {PingState.UP, PingState.DOWN}:
                await self._changed(host, state)
        self._results[host.id] = (
            address,
            PingStatus(
                state=state,
                latency_ms=None if latency is None else round(latency, 1),
                message=message,
                checked_at=now,
                since=before[1].since if same and before else now,
            ),
        )

    async def _changed(self, host: Host, state: PingState) -> None:
        if self._events is None:
            return
        up = state is PingState.UP
        said = "answers pings again" if up else "does not answer pings"
        await self._events.publish(
            Event(
                type="host.up" if up else "host.down",
                source="core",
                host_id=host.id,
                data={
                    "title": f"{host.name} {said}",
                    "body": f"Address {host.connection.address}.",
                    "link": f"/hosts/{host.id}",
                    "key": host.id,
                },
            )
        )

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self.check_all()
            except Exception as exc:  # noqa: BLE001 - try again next round
                log.error("ping.failed", error=repr(exc))
            with contextlib.suppress(TimeoutError):
                # Switched off, it looks again after INTERVAL, or when the setting changes.
                async with asyncio.timeout(self._interval() or INTERVAL):
                    await self._wake.wait()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
