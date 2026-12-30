"""Starts workflows that nobody has to: on a schedule, or when something happens.

Schedules are read in the time zone from the settings. As in plugin_refresh.py, runs that were due
while Majakka was not running are skipped, and so is one while the last run still goes on.

Events are those that users can be notified of, see notifications.py. A workflow is not started by
what its own run caused, also not through another workflow, and only once in a while for the same
event of the same host: a host that comes and goes would start it all the time.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

from majakka.core.events import EventBus
from majakka.core.jobs import JobEngine, workflow_chain
from majakka.core.logbook import set_actor
from majakka.core.models import Event, Host
from majakka.core.schedule import next_run
from majakka.core.workflow_spec import EventTrigger, ScheduleTrigger, Workflow
from majakka.core.workflows import WorkflowService
from majakka.log import get_logger

log = get_logger(__name__)

MINUTE = timedelta(minutes=1)  # the smallest step in a crontab
AGAIN = 300  # seconds until the same event of the same host starts a workflow again
ACTOR = "system"


class WorkflowTriggers:
    def __init__(
        self,
        workflows: WorkflowService,
        jobs: JobEngine,
        bus: EventBus,
        zone: Callable[[], str],
        host: Callable[[str], Host | None],
        plugins_for: Callable[[Host], Iterable[str]],
    ) -> None:
        self._host = host
        self._plugins_for = plugins_for
        self._workflows = workflows
        self._jobs = jobs
        self._bus = bus
        self._zone = zone
        self._known: list[Workflow] | None = None  # those with triggers. None: read them again
        self._reading = asyncio.Lock()
        self._stale = False  # one was changed while they were read
        self._last: dict[tuple[str, str, str], float] = {}  # workflow, event, host -> when
        self._task: asyncio.Task[None] | None = None

    def next_run(self, workflow: Workflow) -> datetime | None:
        """When a schedule starts it next, if one does."""
        now = datetime.now(UTC)
        crons = [t.cron for t in workflow.triggers if isinstance(t, ScheduleTrigger) and t.enabled]
        return min((next_run(c, self._zone(), now) for c in crons), default=None)

    def _changed(self) -> None:
        self._known = None
        self._stale = True

    async def _all(self) -> list[Workflow]:
        async with self._reading:
            if self._known is not None:
                return self._known
            self._stale = False
            found = [w for w in await self._workflows.all() if any(t.enabled for t in w.triggers)]
            if not self._stale:  # none was changed meanwhile
                self._known = found
            return found

    # ------------------------------------------------------------------ schedules
    async def due(self, since: datetime, until: datetime) -> None:
        """Start those with a run after ``since``, up to ``until``."""
        for w in await self._all():
            for t in w.triggers:
                if not isinstance(t, ScheduleTrigger) or not t.enabled:
                    continue
                if next_run(t.cron, self._zone(), since) > until:
                    continue
                if self._jobs.runs_workflow(w.id):
                    log.warning("workflow.still_running", workflow=w.id)
                else:
                    await self._start(w, f"Schedule {t.cron}")
                break  # once, also if two of its schedules are due

    async def _run(self) -> None:
        last = datetime.now(UTC)
        while True:
            minute = datetime.now(UTC).replace(second=0, microsecond=0) + MINUTE
            await asyncio.sleep(max(0.05, (minute - datetime.now(UTC)).total_seconds()))
            now = datetime.now(UTC)
            try:
                await self.due(last, now)
            except Exception as exc:  # noqa: BLE001 - try again in a minute
                log.error("workflows.schedule_failed", error=repr(exc))
            last = now

    # ------------------------------------------------------------------ events
    async def _on_event(self, event: Event) -> None:
        labels = self._workflows.events()
        if event.type not in labels:  # such as the steps of a job, which are many
            return
        set_actor(ACTOR)  # each handler has a context of its own: it was not the user in this one
        for w in await self._all():
            for t in w.triggers:
                if not isinstance(t, EventTrigger) or not t.enabled or t.event != event.type:
                    continue
                if w.id in workflow_chain.get() or not self._about(t, event):
                    continue
                key, now = (w.id, event.type, event.host_id or ""), time.monotonic()
                if now - self._last.get(key, -float(AGAIN)) < AGAIN:
                    log.info("workflow.not_again_yet", workflow=w.id, event_type=event.type)
                    continue
                self._last = {k: at for k, at in self._last.items() if now - at < AGAIN}
                self._last[key] = now
                given = {t.host_variable: event.host_id} if t.host_variable else {}
                await self._start(w, f"Event: {labels[event.type]}", given)
                break

    def _about(self, trigger: EventTrigger, event: Event) -> bool:
        """Whether the event is about a host that the trigger is for."""
        if not trigger.hosts:
            return bool(event.host_id) or not trigger.host_variable
        host = self._host(event.host_id) if event.host_id else None
        return host is not None and trigger.hosts.fits(host, self._plugins_for(host))

    async def _start(
        self, workflow: Workflow, trigger: str, given: dict[str, str | None] | None = None
    ) -> None:
        try:
            await self._jobs.run_workflow(workflow, ACTOR, given, trigger)
        except Exception as exc:  # noqa: BLE001 - the others go on
            log.error("workflow.not_started", workflow=workflow.id, error=repr(exc))

    async def start(self) -> None:
        self._workflows.on_change = self._changed
        self._bus.subscribe("", self._on_event)
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._bus.unsubscribe("", self._on_event)
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
