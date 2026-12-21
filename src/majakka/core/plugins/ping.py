"""The result of ``ctx.ping()``. Part of the public plugin API."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PingReply:
    ok: bool | None  # whether it answered. None: Majakka is not allowed to ping
    latency_ms: float | None = None  # if it answered
    message: str = ""  # for the user: why not
