"""Job engine: runs operations on hosts with bounded concurrency, records the
results, writes the activity log, and emits events.

A job is one operation on a set of hosts (check for updates, apply them), a run of a
workflow (actions of plugins, in order), or one action that a plugin started itself.

Initial implementation runs jobs in-process with asyncio. The interface is
kept narrow so a separate worker container / queue can replace it later.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from functools import partial
from typing import Any

from sqlalchemy import select

from majakka.core import variable_lists
from majakka.core.db import Database, JobRecord
from majakka.core.events import EventBus
from majakka.core.host_use import HostUse
from majakka.core.impact import ImpactService, Known
from majakka.core.inventory import InventoryService
from majakka.core.logbook import ActivityLog, current_actor, set_actor
from majakka.core.maintenance import Maintenance
from majakka.core.models import Event, Host, PatchOptions
from majakka.core.os_types import check
from majakka.core.plugins.actions import ActionSpec
from majakka.core.plugins.base import Plugin
from majakka.core.plugins.capabilities import (
    BackupProvider,
    Capability,
    PatchProvider,
    RebootProvider,
    UpdateBackups,
)
from majakka.core.plugins.linked import Impact
from majakka.core.plugins.manager import PluginManager
from majakka.core.plugins.panels import ActionResult
from majakka.core.reboot import RebootError
from majakka.core.workflow_spec import (
    AnyStep,
    BackupChoice,
    BackupStep,
    CheckCondition,
    IfStep,
    Placed,
    Scope,
    StepSpec,
    Value,
    Workflow,
    as_text,
    calls,
    describe,
    run_values,
    walk,
)
from majakka.log import get_logger

log = get_logger(__name__)

NO_PROVIDER = (
    "No patch plugin is set to use this host and supports it. Choose one under Plugins on the "
    "host, or give the host the plugin's tag."
)
WORKFLOW_RUN = "workflow.run"  # JobRecord.kind of workflows
PLUGIN_RUN = "plugin.run"  # JobRecord.kind of actions that plugins started
BACKUP_TIMEOUT = 1800  # seconds for one backup before updates
REBOOT_TIMEOUT = 1800  # seconds for a plugin to restart one of its linked items
MAX_OUTPUT = 20_000  # characters kept per action and host
INTERRUPTED = "Majakka restarted while it ran"
Outcome = dict[str, Any]
# What the user chose in the question of a button that installs updates, for the jobs that the
# plugin then starts: see BackupChoice.
backup_choice: ContextVar[BackupChoice] = ContextVar("backup_choice", default="")
# The ids of the workflows that this runs in, or that led to it: what happens in a job is not to
# start the same workflow again, see workflow_triggers.py.
workflow_chain: ContextVar[tuple[str, ...]] = ContextVar("workflow_chain", default=())


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)
_FINISHED = {
    JobStatus.SUCCEEDED: "finished",
    JobStatus.PARTIAL: "worked on only some hosts",
    JobStatus.FAILED: "failed",
}


class JobKind(StrEnum):
    PATCH_CHECK = "patch.check"
    PATCH_APPLY = "patch.apply"
    HOST_REBOOT = "host.reboot"


JOB_KINDS = {
    JobKind.PATCH_CHECK: "Check for updates",
    JobKind.PATCH_APPLY: "Apply updates",
    JobKind.HOST_REBOOT: "Reboot host",
}


@dataclass
class Changes:
    """What a job may have changed, also if it failed: see refresh_after.py. Not what only reads or
    simulates."""

    hosts: set[str] = field(default_factory=set)  # ids
    plugins: set[str] = field(default_factory=set)  # those with an action that was about no host
    # The hosts that the job restarted, and those that ran on them, with a time before that.
    restarted: dict[str, datetime] = field(default_factory=dict)

    def restart(self, host: Host, at: datetime, affected: Impact | None) -> None:
        also = [i.host for i in affected.items if i.host] if affected else []
        self.restarted |= dict.fromkeys([host.id, *also], at)


def job_plugin(job: JobRecord) -> str | None:
    """The id of the plugin that started the job, or None for Majakka itself."""
    if job.kind == PLUGIN_RUN and (steps := job.params.get("steps")):
        return str(steps[0].get("plugin")) or None
    return None


def _plugins_of(job: JobRecord) -> list[str]:
    """The plugins whose actions the job ran, or "core" for one of Majakka itself."""
    found: list[str] = []

    def add(part: Any) -> None:
        if isinstance(part, dict):
            if part.get("plugin"):
                found.append(str(part["plugin"]))
            for inner in (part.get("condition"), *(part.get("conditions") or [])):
                add(inner)

    for step in job.params.get("steps") or []:
        add(step)
    return list(dict.fromkeys(found)) or ["core"]


def job_title(job: JobRecord) -> str:
    if job.kind == WORKFLOW_RUN:
        return f"Workflow: {job.params['workflow']['name']}"
    if job.kind == PLUGIN_RUN:
        return str(job.params["title"])
    return JOB_KINDS[JobKind(job.kind)] if job.kind in JOB_KINDS else job.kind


class JobEngine:
    def __init__(
        self,
        db: Database,
        events: EventBus,
        inventory: InventoryService,
        plugins: PluginManager,
        host_use: HostUse,
        activity: ActivityLog,
        maintenance: Maintenance,
        impact: ImpactService,
        reboot: Callable[[Host], Awaitable[None]],
        max_concurrency: int = 5,
    ) -> None:
        self._db = db
        self._events = events
        self._inventory = inventory
        self._plugins = plugins
        self._host_use = host_use
        self._activity = activity
        self._maintenance = maintenance
        self._impact = impact
        self._reboot = reboot
        self._sem = asyncio.Semaphore(max_concurrency)
        self._tasks: set[asyncio.Task[None]] = set()
        self._working: Counter[str] = Counter()  # plugin id -> running actions
        # Job id -> the hosts that were backed up for it: once is enough for all of its steps.
        self._backed_up: dict[str, set[str]] = {}
        self._changes: dict[str, Changes] = {}  # by job id, while it runs
        self._workflows: Counter[str] = Counter()  # workflow id -> its runs now
        # Called when busy() or working() may have changed.
        self.on_busy_change: Callable[[], None] = lambda: None
        # With the id of a plugin whose actions have all ended.
        self.on_work_done: Callable[[str], None] = lambda _: None
        # After a job that may have changed something, with its title.
        self.on_changed: Callable[[str, Changes], None] = lambda *_: None

    def _changed(self, job_id: str) -> Changes:
        return self._changes.setdefault(job_id, Changes())

    async def submit(
        self, kind: JobKind, host_ids: list[str], params: dict[str, Any], actor: str
    ) -> str:
        job_id = await self._create(kind, {"hosts": host_ids, **params}, actor)
        await self._activity.record(
            "job.start", subject=kind, job=job_id, actor=actor, detail={"hosts": host_ids, **params}
        )
        self._start(self._run(job_id, kind, host_ids, params), actor)
        return job_id

    async def run_workflow(
        self,
        workflow: Workflow,
        actor: str,
        given: Mapping[str, Any] | None = None,
        trigger: str = "",
    ) -> str:
        """Run the workflow as it is now: later changes to it have no effect. ``given``: what was
        entered for the variables that it asks for. ``trigger``: what started it, if not a user.
        Raises WorkflowError if a variable has no value that fits."""
        filled = await variable_lists.filled(self._plugins, workflow.variables)
        workflow = workflow.model_copy(update={"variables": filled})
        values = run_values(workflow, given or {}, self._inventory.get)
        scope = Scope({v.name: v for v in workflow.variables}, values, self._inventory.get)
        placed = walk(workflow.steps)
        chosen = [h for w in placed for call in calls(w.step) for h in call.hosts]
        chosen += [h for w in placed if isinstance(w.step, BackupStep) for h in w.step.hosts]
        params: dict[str, Any] = {
            "workflow": {"id": workflow.id, "name": workflow.name},
            "hosts": sorted(scope.hosts(chosen)),
            # Side by side with the results, so without the steps in each other.
            "steps": [w.step.model_dump(exclude={"then", "otherwise"}) for w in placed],
        }
        if values:
            params["variables"] = {
                v.title: self._shown(scope, v.name, values) for v in workflow.variables
            }
        if trigger:
            params["trigger"] = trigger
        job_id = await self._create(WORKFLOW_RUN, params, actor)
        detail: dict[str, Any] = {"steps": len(placed), "hosts": params["hosts"]}
        if trigger:
            detail["trigger"] = trigger
        await self._activity.record(
            WORKFLOW_RUN, subject=workflow.name, job=job_id, actor=actor, detail=detail
        )
        chain = workflow_chain.set((*workflow_chain.get(), workflow.id))
        try:
            self._start(self._run_workflow(job_id, workflow, scope), actor)
        finally:
            workflow_chain.reset(chain)
        return job_id

    def runs_workflow(self, workflow_id: str) -> bool:
        """A run of the workflow is queued or running now."""
        return self._workflows[workflow_id] > 0

    async def _run_workflow(self, job_id: str, workflow: Workflow, scope: Scope) -> None:
        self._workflows[workflow.id] += 1
        try:
            await self._run_steps(job_id, WORKFLOW_RUN, workflow.steps, scope)
        finally:
            self._workflows[workflow.id] -= 1

    @staticmethod
    def _shown(scope: Scope, name: str, values: Mapping[str, Value]) -> str:
        return as_text(scope.get(name) if values.get(name) is not None else None)

    async def start_action(
        self,
        plugin_id: str,
        action: str,
        hosts: Iterable[Host] = (),
        inputs: dict[str, Any] | None = None,
        *,
        trigger: str = "",
    ) -> str:
        """For ``ctx.start_job()``: a plugin runs one of its own actions. Its mistakes
        are ValueErrors, and so are inputs that do not fit the action's fields. ``trigger``: what
        started it, if not a user."""
        plugin = self._plugins.plugins[plugin_id].instance
        m = plugin.manifest
        spec = m.action(action)
        if spec is None:
            raise ValueError(f"{action!r} is not in the plugin's actions")
        if type(plugin).run_action is Plugin.run_action:
            raise ValueError("the plugin does not implement run_action()")
        host_ids = list(dict.fromkeys(h.id for h in hosts))
        if spec.uses_hosts != bool(host_ids):
            raise ValueError("choose a host" if spec.uses_hosts else "this action uses no hosts")
        usable = {h.id for h in self._host_use.hosts_for(plugin_id)}
        if not_its := sorted(set(host_ids) - usable):
            raise ValueError(f"the plugin is not set to use these hosts: {', '.join(not_its)}")
        checked = check(spec.inputs, spec.name, inputs or {}, [])
        if checked.errors:
            raise ValueError(" ".join(checked.errors))
        step = StepSpec(
            plugin=plugin_id,
            action=action,
            hosts=host_ids,
            inputs=checked.settings,
            backup=backup_choice.get() if spec.patches else "",
        )
        actor = current_actor()
        params: dict[str, Any] = {
            "title": spec.name,
            "hosts": host_ids,
            "steps": [step.model_dump()],
        }
        if trigger:
            params["trigger"] = trigger
        job_id = await self._create(PLUGIN_RUN, params, actor)
        await self._activity.record(
            "job.start",
            subject=self._label(step),
            job=job_id,
            actor=actor,
            detail={"hosts": host_ids, **checked.settings},
        )
        self._start(self._run_steps(job_id, PLUGIN_RUN, [step]), actor)
        return job_id

    def is_working(self, plugin_id: str) -> bool:
        """An action of the plugin is running in a job now."""
        return self._working[plugin_id] > 0

    def working(self) -> list[str]:
        """The ids of the plugins with an action running in a job now, sorted."""
        return sorted(p for p, n in self._working.items() if n > 0)

    @contextlib.contextmanager
    def _work(self, plugin_id: str) -> Iterator[None]:
        self._working[plugin_id] += 1
        self.on_busy_change()
        try:
            yield
        finally:
            self._working[plugin_id] -= 1
            self.on_busy_change()
            if not self._working[plugin_id]:
                self.on_work_done(plugin_id)

    async def _create(self, kind: str, params: dict[str, Any], actor: str) -> str:
        job_id = str(uuid.uuid4())
        async with self._db.session() as s:
            s.add(
                JobRecord(
                    id=job_id,
                    kind=kind,
                    status=JobStatus.QUEUED,
                    requested_by=actor,
                    params=params,
                )
            )
            await s.commit()
        return job_id

    async def fail_interrupted(self) -> int:
        """At start: no job is running yet, so those that say so were cut off when Majakka
        stopped. Mark them failed, and their unfinished steps too. Returns how many."""
        now = datetime.now(UTC)
        async with self._db.session() as s:
            query = select(JobRecord).where(JobRecord.status.in_(ACTIVE))
            jobs = (await s.execute(query)).scalars().all()
            for job in jobs:
                job.status = JobStatus.FAILED
                job.error = INTERRUPTED
                job.finished_at = now
                if steps := (job.results or {}).get("steps"):
                    job.results = {**job.results, "steps": [_cut_off(st) for st in steps]}
            await s.commit()
        if jobs:
            log.warning("jobs.interrupted", jobs=len(jobs))
        return len(jobs)

    async def active_on(self, host_id: str) -> list[tuple[str, str]]:
        """The id and title of each job that is queued or running now and has this host."""
        async with self._db.session() as s:
            query = select(JobRecord).where(JobRecord.status.in_(ACTIVE))
            jobs = (await s.execute(query)).scalars().all()
        return [(j.id, job_title(j)) for j in jobs if host_id in j.params.get("hosts", [])]

    def busy(self) -> int:
        """How many jobs are queued or running now."""
        return len(self._tasks)

    def _start(self, run: Coroutine[Any, Any, None], actor: str) -> None:
        # The log entries of the job, and its plugins, name the user that the job itself does.
        context = copy_context()
        context.run(set_actor, actor)
        task = asyncio.create_task(run, context=context)
        self._tasks.add(task)
        task.add_done_callback(self._ended)
        self.on_busy_change()

    def _ended(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        self.on_busy_change()

    # ------------------------------------------------------------------ backups
    def backs_up(self) -> bool | None:
        """Whether hosts are backed up before updates if the user does not choose otherwise, or None
        if no plugin with hosts can."""
        found = [
            isinstance(plugin := loaded.instance, UpdateBackups)
            and plugin.backs_up_before_updates()
            for plugin_id, loaded in self._plugins.plugins.items()
            if (isinstance(loaded.instance, BackupProvider) or _own_backup(loaded.instance))
            and self._host_use.hosts_for(plugin_id)
        ]
        return any(found) if found else None

    async def _backup_ways(self, host: Host) -> list[_BackupWay]:
        """Every plugin that can back up the host: from outside, such as with a snapshot of the
        virtual machine that it is, and on the host itself."""
        ways = []
        for place, known in await self._impact.places_of(host):
            plugin = self._plugins.get(known.plugin_id)
            if isinstance(plugin, BackupProvider):
                run = partial(plugin.back_up, place, known.item.id)
                ways.append(_BackupWay(plugin, "backup", place, BACKUP_TIMEOUT, run))
        for plugin_id in self._host_use.plugins_for(host):
            plugin = self._plugins.get(plugin_id)
            spec = _own_backup(plugin)
            if plugin is None or spec is None:
                continue
            inputs = check(spec.inputs, spec.name, {}, []).settings
            run = partial(plugin.run_action, spec.short_name, host, inputs)
            ways.append(_BackupWay(plugin, spec.short_name, host, spec.timeout_seconds, run))
        return ways

    async def _make_backup(self, job_id: str, host: Host, way: _BackupWay) -> str:
        """Returns what the plugin says about it. Raises _BackupFailed."""
        manifest = way.plugin.manifest
        self._changed(job_id).hosts.add(way.place.id)
        try:
            with self._work(manifest.id):
                async with asyncio.timeout(way.timeout):
                    result = await way.run()
            ok, message = result.ok, result.message
        except TimeoutError:
            ok, message = False, "It took too long."
        except Exception as exc:  # noqa: BLE001 - a reason not to install anything
            ok, message = False, repr(exc)
        await self._activity.record(
            manifest.log_name(way.action),
            way.place,
            job=job_id,
            success=ok,
            detail={"of": host.name, "result": message[:300]},
        )
        if not ok:
            raise _BackupFailed(manifest.long_name, message)
        return message

    async def _back_up(self, job_id: str, host: Host, choice: BackupChoice) -> str:
        """Before updates: a backup by each plugin that makes them of this host. Returns what to say
        about it. Raises _NotPossible if one failed: then nothing is to be installed."""
        done = self._backed_up.setdefault(job_id, set())
        if host.id in done or choice == "no" or (not choice and not self.backs_up()):
            return ""
        notes: list[str] = []
        for way in await self._backup_ways(host):
            if not choice and not (
                isinstance(way.plugin, UpdateBackups) and way.plugin.backs_up_before_updates()
            ):
                continue
            try:
                notes.append(await self._make_backup(job_id, host, way))
            except _BackupFailed as exc:
                raise _NotPossible(
                    f"Nothing was installed, as {exc.plugin} could not make a backup "
                    f"first: {exc.message}"
                ) from exc
        if notes:
            done.add(host.id)
        elif choice == "yes":
            return f"No backup was made: no plugin can back up {host.name}, or what it runs on."
        return " ".join(notes)

    async def _backup_step(self, job_id: str, host_id: str) -> Outcome:
        """A step that only makes backups: by all plugins that can, also if one of them fails.
        Never raises."""
        host = self._inventory.get(host_id)
        notes: list[str] = []
        failed: list[str] = []
        async with self._sem:
            try:
                if host is None:
                    raise _NotPossible("The host no longer exists.")
                if refusal := self._maintenance.refusal(host):
                    raise _NotPossible(refusal)
                ways = await self._backup_ways(host)
                if not ways:
                    raise _NotPossible(f"No plugin can back up {host.name}, or what it runs on.")
                for way in ways:
                    try:
                        said = await self._make_backup(job_id, host, way)
                        notes.append(f"{way.plugin.manifest.long_name}: {said}")
                    except _BackupFailed as exc:
                        failed.append(f"{exc.plugin} could not make a backup: {exc.message}")
                if not failed:  # updates in later steps do not need another one
                    self._backed_up.setdefault(job_id, set()).add(host.id)
            except _NotPossible as exc:
                failed.append(str(exc))
            except Exception as exc:  # noqa: BLE001
                failed.append(repr(exc))
        return {"ok": not failed, "message": " ".join([*failed, *notes]), "output": ""}

    # ------------------------------------------------------------------ updates
    async def _provider_for(self, host: Host) -> PatchProvider | None:
        chosen = self._host_use.plugins_for(host)
        for p in self._plugins.with_capability(Capability.PATCHING):
            chosen_here = p.manifest.id in chosen
            assert isinstance(p, PatchProvider)
            if chosen_here and await p.supports(host):
                return p
        return None

    # ------------------------------------------------------------------ restarts
    async def reboots_via(self, host: Host) -> dict[str, tuple[Host, Known]]:
        """The plugins that can restart the host from outside, by id, each with the host that it
        runs on and the item that it is there, such as a virtual machine on a hypervisor."""
        return {
            known.plugin_id: (place, known)
            for place, known in await self._impact.places_of(host)
            if known.item.running and isinstance(self._plugins.get(known.plugin_id), RebootProvider)
        }

    async def _reboot_via(self, job_id: str, plugin_id: str, host: Host) -> str:
        """Returns what the plugin says about it. Raises _NotPossible."""
        place, known = (await self.reboots_via(host)).get(plugin_id, (None, None))
        plugin = self._plugins.get(plugin_id)
        if place is None or known is None or not isinstance(plugin, RebootProvider):
            raise _NotPossible(f"The plugin cannot reboot {host.name}, or it does not run now.")
        if refusal := self._maintenance.refusal(place):
            raise _NotPossible(refusal)
        self._changed(job_id).hosts.add(place.id)
        try:
            with self._work(plugin_id):
                async with asyncio.timeout(REBOOT_TIMEOUT):
                    result = await plugin.reboot_item(place, known.item.id)
        except TimeoutError as exc:
            raise _NotPossible("It took too long.") from exc
        if not result.ok:
            raise _NotPossible(result.message)
        return result.message

    async def _reboot_host(self, job_id: str, host: Host, params: dict[str, Any]) -> Outcome:
        """``params["plugin"]``: whose page it was asked for on, if any. ``params["via"]``: the
        plugin that is to do it, in place of Majakka itself."""
        if set(params) - {"plugin", "via"}:  # such as dry_run: it cannot be simulated
            raise _NotPossible("A reboot has no such options.")
        plugin = params.get("plugin")
        if plugin and not await self._impact.knows(plugin, host):
            raise _NotPossible("The plugin is not set to use this host.")
        if refusal := self._maintenance.reboot_refusal(host):
            raise _NotPossible(refusal)
        # Before: afterwards, plugins may have read that it is all stopped.
        affected = await self._impact.of(host)
        asked = datetime.now(UTC)
        outcome: Outcome
        if via := params.get("via"):
            outcome = {"ok": True, "rebooted": await self._reboot_via(job_id, via, host)}
        else:
            try:
                await self._reboot(host)
            except RebootError as exc:
                raise _NotPossible(str(exc)) from exc
            outcome = {"ok": True, "rebooting": True}
        self._changed(job_id).restart(host, asked, affected)
        if affected:
            outcome["stopped"] = affected.lines()
        return outcome

    # ------------------------------------------------------------------ one host
    async def _one(self, job_id: str, kind: JobKind, host: Host, params: dict[str, Any]) -> Outcome:
        label: str = kind  # until the plugin is known
        detail = dict(params)
        async with self._sem:
            try:
                reboots = kind is JobKind.HOST_REBOOT
                provider = None if reboots else await self._provider_for(host)
                reads = kind is JobKind.PATCH_CHECK or params.get("dry_run") is True
                if reboots:
                    outcome: Outcome = await self._reboot_host(job_id, host, params)
                elif not reads and (refusal := self._maintenance.refusal(host)):
                    outcome = {"ok": False, "error": refusal}
                elif provider is None:
                    outcome = {"ok": False, "error": NO_PROVIDER}
                else:
                    assert hasattr(provider, "manifest")
                    label = provider.manifest.log_name(kind.split(".")[1])
                    if kind is JobKind.PATCH_CHECK:
                        with self._work(provider.manifest.id):
                            updates = await provider.check(host)
                        detail["updates"] = len(updates)
                        outcome = {"ok": True, "pending": [u.model_dump() for u in updates]}
                    else:
                        options = PatchOptions(**params)
                        # Also for a plugin that does not ask ctx.may_reboot() itself.
                        held = options.allow_reboot and not self._maintenance.may_reboot(host)
                        if held:
                            options = options.model_copy(update={"allow_reboot": False})
                        # Before: afterwards, plugins may have read that it is all stopped.
                        affected = await self._impact.of(host) if options.allow_reboot else None
                        choice = params.get("backup", "")
                        if choice not in ("", "yes", "no"):
                            raise _NotPossible('backup must be "yes" or "no".')
                        backup = (
                            "" if options.dry_run else await self._back_up(job_id, host, choice)
                        )
                        asked = datetime.now(UTC)
                        if not options.dry_run:
                            self._changed(job_id).hosts.add(host.id)
                        with self._work(provider.manifest.id):
                            result = await provider.apply(host, options)
                        if result.rebooted:
                            self._changed(job_id).restart(host, asked, affected)
                        if held and result.reboot_required:
                            result = result.model_copy(update={"reboot_held": True})
                        outcome = {
                            "ok": result.success,
                            "result": result.model_dump(),
                            "plugin": provider.manifest.id,
                        }
                        if backup:
                            outcome["backup"] = backup
                        if result.rebooted and affected:
                            outcome["stopped"] = affected.lines()
                        if result.error:
                            detail["reason"] = result.error[:300]
            except _NotPossible as exc:
                outcome = {"ok": False, "error": str(exc)}
            except Exception as exc:  # noqa: BLE001
                outcome = {"ok": False, "error": repr(exc)}
        if "error" in outcome:
            detail["reason"] = outcome["error"][:300]
        await self._activity.record(label, host, job=job_id, success=outcome["ok"], detail=detail)
        return outcome

    async def _run(
        self, job_id: str, kind: JobKind, host_ids: list[str], params: dict[str, Any]
    ) -> None:
        await self._update(job_id, status=JobStatus.RUNNING, started_at=datetime.now(UTC))
        await self._publish("job.started", job_id, kind)
        hosts = self._inventory.select(ids=host_ids)
        outcomes = await asyncio.gather(*(self._one(job_id, kind, h, params) for h in hosts))
        results = {h.id: o for h, o in zip(hosts, outcomes, strict=True)}
        for missing in set(host_ids) - set(results):
            results[missing] = {"ok": False, "error": "host not in inventory"}
        await self._finish(job_id, kind, _status([r["ok"] for r in results.values()]), results)

    # ------------------------------------------------------------------ workflows
    async def _run_steps(
        self, job_id: str, kind: str, steps: Sequence[AnyStep], scope: Scope | None = None
    ) -> None:
        """One step after the other. After one that failed anywhere, the rest is skipped, unless
        the step says to go on. ``scope``: for the references in a workflow. Without it, nothing
        in the inputs is one."""
        placed = walk(steps)
        done: list[dict[str, Any]] = [
            {
                "action": self._label(w.step),
                "name": self._name(w.step),
                "status": "queued",
                "hosts": {},
                **({"depth": w.depth, "branch": w.branch} if w.depth else {}),
            }
            for w in placed
        ]
        await self._update(
            job_id, status=JobStatus.RUNNING, started_at=datetime.now(UTC), results={"steps": done}
        )
        await self._publish("job.started", job_id, kind)
        run = _Run(job_id, kind, {id(w.step): w for w in placed}, done, scope)
        await self._run_list(run, steps)
        for number, step in enumerate(done):
            if step["status"] == "queued":
                done[number] = {**step, "status": "skipped"}
        if not run.failed:
            overall = JobStatus.SUCCEEDED
        else:
            overall = JobStatus.PARTIAL if run.worked else JobStatus.FAILED
        await self._finish(job_id, kind, overall, {"steps": done})

    async def _run_list(self, run: _Run, steps: Sequence[AnyStep]) -> None:
        for step in steps:
            if run.stopped:
                return
            number = run.placed[id(step)].number
            run.done[number - 1] = {**run.done[number - 1], "status": "running"}
            await self._update(run.job_id, results={"steps": run.done})
            await self._publish(
                "job.step",
                run.job_id,
                run.kind,
                step=number,
                steps=len(run.done),
                name=self._name(step),
            )
            if isinstance(step, IfStep):
                branch, found = await self._decide(run, step)
                outcomes = [found["outcome"]]
            else:
                branch = ()
                found = await self._run_one(run, step)
                outcomes = list(found["hosts"].values()) if "hosts" in found else [found["outcome"]]
            status = _status([o["ok"] for o in outcomes])
            run.done[number - 1] = {**run.done[number - 1], **found, "status": status}
            if run.scope:
                run.scope.steps[step.id] = {
                    "status": status,
                    "message": "\n".join(o["message"] for o in outcomes),
                    "output": "\n".join(o["output"] for o in outcomes if o["output"]),
                }
            if status is not JobStatus.SUCCEEDED:
                run.failed = True
                run.stopped = step.on_failure == "stop"
            if status is not JobStatus.FAILED and not isinstance(step, IfStep):
                run.worked = True
            await self._run_list(run, branch)

    async def _run_one(self, run: _Run, step: StepSpec | BackupStep) -> dict[str, Any]:
        """What came of a step: with "hosts", or "outcome" if it ran on none."""
        hosts = run.scope.hosts(step.hosts) if run.scope else step.hosts
        if step.hosts and not hosts:
            message = "No hosts were chosen for this step."
            return {"outcome": {"ok": False, "message": message, "output": ""}}
        if isinstance(step, BackupStep):
            outcomes = await asyncio.gather(*(self._backup_step(run.job_id, h) for h in hosts))
            return {"hosts": dict(zip(hosts, outcomes, strict=True))}
        # For the page of the job: as they are used, except for what is about each host.
        shown = {"inputs": _filled(run.scope, self._spec(step), step)} if run.scope else {}
        if not hosts:
            return {**shown, "outcome": await self._act(run, step, None)}
        outcomes = await asyncio.gather(*(self._act(run, step, h) for h in hosts))
        return {**shown, "hosts": dict(zip(hosts, outcomes, strict=True))}

    async def _decide(self, run: _Run, step: IfStep) -> tuple[Sequence[AnyStep], dict[str, Any]]:
        """The branch to go on with, and what to say about it."""
        scope = run.scope
        assert scope is not None  # only workflows have conditions
        numbers = {w.step.id: w.number for w in run.placed.values()}
        said: list[str] = []

        def words(c: CheckCondition) -> str:
            call = c.as_step()
            spec = self._spec(call)
            values = _filled(scope, spec, call).values()
            shown = [as_text(v) for v in values if v is not None and not isinstance(v, bool)]
            about = " ".join(", ".join(filter(None, shown)).split())
            about = f"{about[:100]}..." if len(about) > 100 else about
            name = spec.answers if spec and spec.answers else f"{c.plugin}.{c.action}"
            return f"{name} ({about})" if about else name

        async def check(c: CheckCondition) -> bool:
            call = c.as_step()
            spec = self._spec(call)
            if spec is None or not spec.answers:
                raise ValueError(f"No enabled plugin can check {c.plugin}.{c.action}.")
            if spec.fails_with:
                call.inputs = {**call.inputs, spec.fails_with: False}
            hosts = scope.hosts(call.hosts)
            if call.hosts and not hosts:
                raise ValueError("No hosts were chosen for this condition.")
            places: list[str | None] = [*hosts] or [None]
            outcomes = await asyncio.gather(*(self._act(run, call, h) for h in places))
            for host_id, o in zip(places, outcomes, strict=True):
                host = self._inventory.get(host_id) if host_id else None
                line = f"{host.name}: {o['message']}" if host else str(o["message"])
                if o.get("answer") is None:  # not the same as no
                    raise ValueError(f"Could not find out if {words(c)}. {line}")
                said.append(line)
            return all(o["answer"] for o in outcomes)

        try:
            holds = await scope.holds(step.condition, check)
        except ValueError as exc:
            outcome = {"ok": False, "message": str(exc), "output": "\n".join(said)}
            return (), {"outcome": outcome}
        message = f"{'Yes' if holds else 'No'}: {describe(step.condition, numbers, words)}"
        outcome = {"ok": True, "message": message, "output": "\n".join(said)}
        return step.then if holds else step.otherwise, {"outcome": outcome}

    def _spec(self, step: StepSpec) -> ActionSpec | None:
        plugin = self._plugins.get(step.plugin)
        return plugin.manifest.action(step.action) if plugin else None

    def _label(self, step: AnyStep) -> str:
        if not isinstance(step, StepSpec):
            return ""
        plugin = self._plugins.get(step.plugin)
        if plugin is None:
            return f"{step.plugin}.{step.action}"
        return plugin.manifest.log_name(step.action)

    def _name(self, step: AnyStep) -> str:
        if isinstance(step, IfStep):
            return "If"
        if isinstance(step, BackupStep):
            return "Back up hosts"
        spec = self._spec(step)
        return spec.name if spec else step.action

    async def _act(self, run: _Run, step: StepSpec, host_id: str | None) -> Outcome:
        """Run a step on one host, or without one. Never raises."""
        job_id, kind = run.job_id, run.kind
        host = self._inventory.get(host_id) if host_id else None
        async with self._sem:
            try:
                if run.scope and (spec := self._spec(step)):
                    try:
                        inputs = run.scope.inputs(spec.inputs, step.inputs, host)
                    except ValueError as exc:
                        raise _NotPossible(str(exc)) from exc
                    step = step.model_copy(update={"inputs": inputs})
                affected = await self._affected(step, host)
                asked = datetime.now(UTC)
                result, backup = await self._run_action(job_id, kind, step, host_id, host)
                outcome: Outcome = {
                    "ok": result.ok,
                    "message": result.message,
                    "output": result.output[-MAX_OUTPUT:],
                }
                if result.answer is not None:
                    outcome["answer"] = result.answer
                if backup:
                    outcome["backup"] = backup
                if result.restarted and host:
                    self._changed(job_id).restart(host, asked, affected)
                if result.restarted and affected:
                    outcome["stopped"] = affected.lines()
            except TimeoutError:
                outcome = {"ok": False, "message": "It took too long.", "output": ""}
            except _NotPossible as exc:
                outcome = {"ok": False, "message": str(exc), "output": ""}
            except Exception as exc:  # noqa: BLE001
                outcome = {"ok": False, "message": repr(exc), "output": ""}
        detail = {**step.inputs, "result": outcome["message"][:300]}
        await self._activity.record(
            self._label(step),
            host,
            subject=host_id,
            job=job_id,
            success=outcome["ok"],
            detail=detail,
        )
        return outcome

    async def _affected(self, step: StepSpec, host: Host | None) -> Impact | None:
        """What stops if the step restarts the host: asked before, as plugins may read the host
        while it restarts. None if it may not."""
        spec = self._spec(step)
        if host is None or spec is None or not spec.may_restart(step.inputs):
            return None
        return await self._impact.of(host)

    async def _run_action(
        self, job_id: str, kind: str, step: StepSpec, host_id: str | None, host: Host | None
    ) -> tuple[ActionResult, str]:
        """And what to say about the backup before it, if there was one."""
        # Everything may have changed since the workflow was saved or the job started.
        plugin = self._plugins.get(step.plugin)
        spec = plugin.manifest.action(step.action) if plugin else None
        if plugin is None or spec is None or (kind == WORKFLOW_RUN and not spec.workflow):
            raise _NotPossible(f"No enabled plugin offers {step.plugin}.{step.action}.")
        if spec.uses_hosts != (host_id is not None):
            raise _NotPossible("Choose the hosts of this step again.")
        if host_id is not None:
            if host is None:
                raise _NotPossible("The host no longer exists.")
            if step.plugin not in self._host_use.plugins_for(host):
                raise _NotPossible(
                    f"The plugin {plugin.manifest.short_name} is not set to use this host."
                )
        checked = check(spec.inputs, spec.name, step.inputs, [])
        if checked.errors:
            raise _NotPossible(" ".join(checked.errors))
        refresh = plugin.manifest.refresh
        reads = spec.only_reads(checked.settings) or (
            refresh is not None and refresh.action == spec.short_name
        )
        if host is not None and not reads and (refusal := self._maintenance.refusal(host)):
            raise _NotPossible(refusal)
        patches = host is not None and spec.patches and not reads
        backup = await self._back_up(job_id, host, step.backup) if patches and host else ""
        if not reads and host is not None:
            self._changed(job_id).hosts.add(host.id)
        elif not reads:
            self._changed(job_id).plugins.add(step.plugin)
        with self._work(step.plugin):
            async with asyncio.timeout(spec.timeout_seconds):
                result: Any = await plugin.run_action(spec.short_name, host, checked.settings)
        if not isinstance(result, ActionResult):
            raise TypeError(f"returned {type(result).__name__}, not ActionResult")
        return result, backup

    # ------------------------------------------------------------------ records
    async def _finish(
        self, job_id: str, kind: str, status: JobStatus, results: dict[str, Any]
    ) -> None:
        self._backed_up.pop(job_id, None)
        await self._update(job_id, status=status, results=results, finished_at=datetime.now(UTC))
        async with self._db.session() as s:
            rec = await s.get(JobRecord, job_id)
        title = job_title(rec) if rec else kind
        said = _FINISHED.get(status, str(status))
        await self._events.publish(
            Event(
                type=f"job.{status}",
                source="core",
                data={
                    "job_id": job_id,
                    "kind": kind,
                    # For notifications, see notifications.py.
                    "title": f"Job {said}: {title}",
                    "body": f"Started by {rec.requested_by or 'Majakka'}." if rec else "",
                    "link": f"/jobs/{job_id}",
                    # Whose actions it ran, so that users can choose plugins.
                    "plugins": _plugins_of(rec) if rec else ["core"],
                    "by": (rec.requested_by if rec else None) or "system",
                },
            )
        )
        log.info("job.finished", job=job_id, kind=kind, status=status)
        if changes := self._changes.pop(job_id, None):
            self.on_changed(title, changes)

    async def _publish(self, event_type: str, job_id: str, kind: str, **data: Any) -> None:
        """How a job goes on, for live updates. No one is notified of these."""
        data = {"job_id": job_id, "kind": kind, **data}
        await self._events.publish(Event(type=event_type, source="core", data=data))

    async def _update(self, job_id: str, **fields: Any) -> None:
        async with self._db.session() as s:
            rec = await s.get(JobRecord, job_id)
            if rec is None:
                return
            for k, v in fields.items():
                setattr(rec, k, v)
            await s.commit()


class _NotPossible(Exception):
    """A step cannot run. The message is for the user."""


class _BackupFailed(Exception):
    def __init__(self, plugin: str, message: str) -> None:
        super().__init__(message)
        self.plugin = plugin  # its long name
        self.message = message


@dataclass(frozen=True)
class _BackupWay:
    """One plugin that can back up a host."""

    plugin: Plugin
    action: str  # its short name, for the log
    place: Host  # where it does that: the host itself, or the one that it runs on
    timeout: int
    run: Callable[[], Awaitable[ActionResult]]


@dataclass
class _Run:
    """The steps of a job while they run."""

    job_id: str
    kind: str
    placed: Mapping[int, Placed]  # by the identity of the step
    done: list[dict[str, Any]]  # the results, in the order of the numbers
    scope: Scope | None = None
    stopped: bool = field(default=False)
    failed: bool = field(default=False)
    worked: bool = field(default=False)  # a step did something, on one host at least


def _own_backup(plugin: Plugin | None) -> ActionSpec | None:
    """The action with which the plugin backs up its own hosts."""
    return next((a for a in plugin.manifest.actions if a.backs_up), None) if plugin else None


def _filled(scope: Scope | None, spec: ActionSpec | None, step: StepSpec) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name, raw in step.inputs.items():
        try:
            assert scope is not None and spec is not None
            found |= scope.inputs(spec.inputs, {name: raw})
        except (AssertionError, ValueError):  # such as {{this_host.name}}
            found[name] = raw
    return found


def _cut_off(step: dict[str, Any]) -> dict[str, Any]:
    """A step of a job that Majakka stopped: the running one failed, later ones never ran."""
    if step.get("status") == JobStatus.RUNNING:
        return {**step, "status": JobStatus.FAILED}
    if step.get("status") == JobStatus.QUEUED:
        return {**step, "status": "skipped"}
    return step


def _status(oks: list[bool]) -> JobStatus:
    if all(oks):
        return JobStatus.SUCCEEDED
    return JobStatus.PARTIAL if any(oks) else JobStatus.FAILED
