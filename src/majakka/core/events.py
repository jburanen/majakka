"""In-process async event bus.

Core and plugins publish :class:`~majakka.core.models.Event` objects; subscribers
(notifiers, audit log, UI live-updates) register by event-type prefix.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable

from majakka.core.models import Event
from majakka.log import get_logger

Handler = Callable[[Event], Awaitable[None]]
log = get_logger(__name__)


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, prefix: str, handler: Handler) -> None:
        """Subscribe to events whose type starts with ``prefix`` ("" = everything)."""
        self._subs[prefix].append(handler)

    async def publish(self, event: Event) -> None:
        handlers = [
            h for prefix, hs in self._subs.items() if event.type.startswith(prefix) for h in hs
        ]
        results = await asyncio.gather(*(h(event) for h in handlers), return_exceptions=True)
        for r in results:
            if isinstance(r, Exception):
                log.error("event.handler_failed", event_type=event.type, error=repr(r))
