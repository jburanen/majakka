"""Live updates: tells open pages that something changed, so that they ask for it at once.

Only what changed is sent, never its contents: the page then fetches those as always, with the
usual checks. A page that hears nothing asks regularly, so a lost message only costs time.
In memory and in this process, as the event bus.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from majakka.core.auth.models import Principal
from majakka.core.events import EventBus
from majakka.core.models import Event

GATHER = 0.1  # seconds: changes that come together are sent as one


class Topic(StrEnum):
    JOB = "job"  # one job started, went on or ended: Change.id
    BUSY = "busy"  # which jobs and plugins are working
    TOASTS = "toasts"
    PLUGIN = "plugin"  # the actions of one plugin ended, so its panels may be old: Change.id


@dataclass(frozen=True)
class Change:
    topic: Topic
    id: str = ""


class Listener:
    """One open page."""

    def __init__(self, principal: Principal) -> None:
        self.principal = principal
        self._loop = asyncio.get_running_loop()
        self._changes: dict[Change, None] = {}  # in order, each once
        self._wake = asyncio.Event()
        self.closed = False

    def tell(self, change: Change | None) -> None:
        """None ends it. From any thread: a plugin may show a toast from one."""
        with contextlib.suppress(RuntimeError):  # its loop has ended
            self._loop.call_soon_threadsafe(self._add, change)

    def _add(self, change: Change | None) -> None:
        if change is None:
            self.closed = True
        else:
            self._changes[change] = None
        self._wake.set()

    async def wait(self, seconds: float) -> list[Change]:
        """The changes since the last time, as soon as there are any. Empty if there are none
        for this long, or if it was closed."""
        try:
            async with asyncio.timeout(seconds):
                await self._wake.wait()
        except TimeoutError:
            return []
        if not self.closed:
            await asyncio.sleep(GATHER)
        found = list(self._changes)
        self._changes.clear()
        self._wake.clear()
        return found


class LiveUpdates:
    def __init__(self, events: EventBus) -> None:
        self._listeners: set[Listener] = set()
        self._closed = False
        events.subscribe("job.", self._on_job)

    async def _on_job(self, event: Event) -> None:
        if job_id := event.data.get("job_id"):
            self._tell(Change(Topic.JOB, str(job_id)))

    def busy_changed(self) -> None:
        self._tell(Change(Topic.BUSY))

    def plugin_done(self, plugin_id: str) -> None:
        for listener in list(self._listeners):
            if listener.principal.can_read(plugin_id):
                listener.tell(Change(Topic.PLUGIN, plugin_id))

    def toasts_changed(self, source: str, owner: str | None) -> None:
        """Only for this user (None: everyone) if they can see what the toast is from."""
        for listener in list(self._listeners):
            who = listener.principal
            if owner in (None, who.key) and who.can_read(source):
                listener.tell(Change(Topic.TOASTS))

    def _tell(self, change: Change) -> None:
        for listener in list(self._listeners):
            listener.tell(change)

    @contextlib.contextmanager
    def listen(self, principal: Principal) -> Iterator[Listener]:
        listener = Listener(principal)
        listener.closed = self._closed
        self._listeners.add(listener)
        try:
            yield listener
        finally:
            self._listeners.discard(listener)

    def close(self) -> None:
        """Majakka stops: end all of them, or the web server would wait for them."""
        self._closed = True
        for listener in list(self._listeners):
            listener.tell(None)
