"""Toasts: short messages shown in a corner of the web UI.

A transient toast fades after a few seconds. A persistent one stays, on every
page, until each user dismisses it. Those about a change, or about something that
is needed, stay in the notifications, behind the bell in the title bar, until
then. One that only says that something worked goes when the session ends that it
came in. They are kept in memory only: anything that
must survive a restart belongs in the audit log or a notification.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from majakka.core.auth.models import Principal
from majakka.core.models import ToastLevel

PER_SOURCE = 20  # so one noisy plugin cannot push out another's messages
TRANSIENT_SECONDS = 60  # how long a browser that was away can still pick one up
MAX_LENGTH = 500
ALERTS = (ToastLevel.WARNING, ToastLevel.ERROR)  # the bell has a dot for these only


def now_id() -> int:
    """An id for now: toasts with a lower one came before."""
    return time.time_ns() // 1000  # microseconds: fits a JavaScript number


@dataclass
class Toast:
    id: int  # rises with time, also across restarts
    source: str  # plugin id
    message: str
    level: ToastLevel
    persistent: bool
    owner: str | None  # only for this user; None = everyone who can see the plugin
    job_id: str | None = None  # link to this job
    notice: bool = True  # False: not in the notifications, as nothing was changed or is needed
    dismissed: set[str] = field(default_factory=set)

    @property
    def at(self) -> datetime:
        return datetime.fromtimestamp(self.id / 1_000_000, UTC)


class ToastService:
    def __init__(self) -> None:
        # By source, owner and whether it is a notification: what one user does, or only reads,
        # cannot push out other messages.
        self._toasts: dict[tuple[str, str | None, bool], deque[Toast]] = {}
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
        notice: bool = True,
    ) -> Toast:
        self._last_id = max(self._last_id + 1, now_id())
        text = message if len(message) <= MAX_LENGTH else f"{message[: MAX_LENGTH - 1]}…"
        toast = Toast(
            self._last_id, source, text, ToastLevel(level), persistent, owner, job_id, notice
        )
        self._toasts.setdefault((source, owner, notice), deque(maxlen=PER_SOURCE)).append(toast)
        self.on_change(source, owner)
        return toast

    def _visible(self, principal: Principal) -> list[Toast]:
        found = [
            t
            for (source, owner, _), toasts in self._toasts.items()
            if owner in (None, principal.key) and principal.can_read(source)
            for t in toasts
        ]
        return sorted(found, key=lambda t: t.id)

    def pending(self, principal: Principal, after: int) -> list[Toast]:
        """Persistent toasts not dismissed yet, and transient ones newer than ``after``."""
        oldest = max(after, now_id() - TRANSIENT_SECONDS * 1_000_000 - 1)
        return [
            t
            for t in self._visible(principal)
            if principal.key not in t.dismissed and (t.persistent or t.id > oldest)
        ]

    def kept(self, principal: Principal, since: int = 0) -> list[Toast]:
        """For the notifications: all that the user did not dismiss, newest first. ``since``: when
        the session began (now_id). What only says that something worked is gone after that."""
        return [
            t
            for t in reversed(self._undismissed(principal))
            if t.notice and (t.persistent or t.level is not ToastLevel.SUCCESS or t.id >= since)
        ]

    def _undismissed(self, principal: Principal) -> list[Toast]:
        return [t for t in self._visible(principal) if principal.key not in t.dismissed]

    def dismiss(self, principal: Principal, toast_id: int) -> None:
        self._dismiss(principal, [t for t in self._undismissed(principal) if t.id == toast_id])

    def dismiss_until(self, principal: Principal, toast_id: int) -> None:
        """This one and all before it: not those that came after the user looked."""
        self._dismiss(principal, [t for t in self.kept(principal) if t.id <= toast_id])

    def _dismiss(self, principal: Principal, toasts: list[Toast]) -> None:
        for t in toasts:
            t.dismissed.add(principal.key)
        for source in {t.source for t in toasts}:
            self.on_change(source, principal.key)  # they may be shown in other tabs
