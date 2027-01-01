"""In-process async event bus.

Core and plugins publish :class:`~majakka.core.models.Event` objects; subscribers
(notifiers, audit log, UI live-updates) register by event-type prefix.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable

from majakka.core.logbook import SYSTEM, set_actor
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

    def unsubscribe(self, prefix: str, handler: Handler) -> None:
        self._subs[prefix].remove(handler)

    async def publish(self, event: Event) -> None:
        handlers = [
            h for prefix, hs in self._subs.items() if event.type.startswith(prefix) for h in hs
        ]
        results = await asyncio.gather(*(h(event) for h in handlers), return_exceptions=True)
        for r in results:
            if isinstance(r, Exception):
                log.error("event.handler_failed", event_type=event.type, error=repr(r))


class PluginEvents(EventBus):
    """The bus as one plugin gets it: its subscriptions end when it is disabled, and it can only
    publish the events that its manifest declares, in its own name."""

    def __init__(self, bus: EventBus, plugin_id: str) -> None:
        super().__init__()
        self._bus = bus
        self._plugin_id = plugin_id
        self._declared: frozenset[str] = frozenset()
        # The prefix, the handler of the plugin, and what the bus calls for it.
        self._mine: list[tuple[str, Handler, Handler]] = []

    def subscribe(self, prefix: str, handler: Handler) -> None:
        async def handle(event: Event) -> None:
            # Each handler has a context of its own. The user whose request or job published the
            # event did not ask the plugin for anything.
            set_actor(SYSTEM)
            await handler(event)

        self._bus.subscribe(prefix, handle)
        self._mine.append((prefix, handler, handle))

    def unsubscribe(self, prefix: str, handler: Handler) -> None:
        # Compared with ==, as each use of a method makes a new object.
        found = next((m for m in self._mine if m[:2] == (prefix, handler)), None)
        if found is None:
            raise ValueError("this handler is not subscribed")
        self._mine.remove(found)
        self._bus.unsubscribe(prefix, found[2])

    def declare(self, types: Iterable[str]) -> None:
        """The types in PluginManifest.events: called by the loader, before setup()."""
        self._declared = frozenset(types)

    async def publish(self, event: Event) -> None:
        """Raises ValueError for an event that the manifest does not declare."""
        if event.type not in self._declared:
            raise ValueError(f"{event.type!r} is not in PluginManifest.events")
        # Rules choose events by where they come from, so a plugin cannot name another one.
        data = {k: v for k, v in event.data.items() if k != "plugins"}
        own = event.model_copy(update={"source": self._plugin_id, "data": data})
        await self._bus.publish(own)

    def close(self) -> None:
        for prefix, handler, _ in list(self._mine):
            self.unsubscribe(prefix, handler)
