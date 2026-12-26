"""Toasts: short messages shown in a corner of the web UI.

A transient toast fades after a few seconds. A persistent one stays, on every
page, until each user dismisses it. They are kept in memory only: anything that
must survive a restart belongs in the audit log or a notification.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from majakka.core.auth.models import Principal
from majakka.core.models import ToastLevel

PER_SOURCE = 20  # so one noisy plugin cannot push out another's messages
TRANSIENT_SECONDS = 60  # how long a browser that was away can still pick one up
MAX_LENGTH = 500


@dataclass
class Toast:
    id: int  # rises with time, also across restarts
    source: str  # plugin id
    message: str
    level: ToastLevel
    persistent: bool
    owner: str | None  # only for this user; None = everyone who can see the plugin
    job_id: str | None = None  # link to this job
    dismissed: set[str] = field(default_factory=set)


class ToastService:
    def __init__(self) -> None:
        self._toasts: dict[str, deque[Toast]] = {}
        self._last_id = 0
        # Called with the source and the owner of toasts that came or were dismissed.
        self.on_change: Callable[[str, str | None], None] = lambda source, owner: None

    def add(
        self,
        source: str,
        message: str,
        *,
        level: ToastLevel = ToastLevel.INFO,
        persistent: bool = False,
        owner: str | None = None,
        job_id: str | None = None,
    ) -> Toast:
        # Microseconds: fits a JavaScript number.
        self._last_id = max(self._last_id + 1, time.time_ns() // 1000)
        text = message if len(message) <= MAX_LENGTH else f"{message[: MAX_LENGTH - 1]}…"
        toast = Toast(self._last_id, source, text, ToastLevel(level), persistent, owner, job_id)
        self._toasts.setdefault(source, deque(maxlen=PER_SOURCE)).append(toast)
        self.on_change(source, owner)
        return toast

    def _visible(self, principal: Principal) -> list[Toast]:
        found = [
            t
            for source, toasts in self._toasts.items()
            if principal.can_read(source)
            for t in toasts
            if t.owner in (None, principal.key)
        ]
        return sorted(found, key=lambda t: t.id)

    def pending(self, principal: Principal, after: int) -> list[Toast]:
        """Persistent toasts not dismissed yet, and transient ones newer than ``after``."""
        oldest = max(after, time.time_ns() // 1000 - TRANSIENT_SECONDS * 1_000_000 - 1)
        return [
            t
            for t in self._visible(principal)
            if (principal.key not in t.dismissed if t.persistent else t.id > oldest)
        ]

    def dismiss(self, principal: Principal, toast_id: int) -> None:
        for t in self._visible(principal):
            if t.id == toast_id:
                t.dismissed.add(principal.key)
                self.on_change(t.source, principal.key)  # it may be shown in other tabs
