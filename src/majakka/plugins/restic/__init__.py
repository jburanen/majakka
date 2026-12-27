"""Backups with restic on Linux hosts, over SSH: their snapshots and schedules, and making one now.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. It runs the restic
of the host. The password of a repository stays there, in a file that Majakka only names: see
state.py for the commands. What was read is kept in the plugin's cache.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    DataPoint,
    FieldType,
    InputField,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    RefreshSpec,
    WidgetSpec,
    WidgetValue,
)

from . import pages
from .state import (
    INCOMPLETE,
    READ_COMMAND,
    HostSettings,
    HostState,
    Runs,
    backup_command,
    check_settings,
    clean,
    forget_command,
    parse,
    parse_snapshots,
    service_command,
    snapshot_ids,
    snapshots_command,
)

# The gopher of restic, simplified: its face, ears and striped cap.
_ICON = (
    '<g stroke-width="1.4"><path d="M7.3 6.3C4.7 7.8 3.5 10.3 3.5 13.5c0 5 3.3 8 8.5 8'
    "s8.5-3 8.5-8c0-3.2-1.2-5.7-3.8-7.2M7.3 6.5C7.3.8 16.7.8 16.7 6.5zM12 2.3v4"
    'M4.5 9.2C1.3 8.5 2 4.3 5.9 6.1M19.5 9.2C22.7 8.5 22 4.3 18.1 6.1"/>'
    '<circle cx="8.4" cy="12.3" r="3"/><circle cx="15.6" cy="12.3" r="3"/>'
    '<path d="M11.2 17h1.6"/></g>'
    '<g fill="currentColor" stroke="none"><circle cx="9.3" cy="12.3" r="1.2"/>'
    '<circle cx="14.7" cy="12.3" r="1.2"/></g>'
)
_BACKUP_TIMEOUT = 12 * 3600
_FORGET_TIMEOUT = 6 * 3600
_MAX_OUTPUT = 20_000


class ResticPlugin(Plugin):
    manifest = PluginManifest(
        id="restic",
        short_name="restic",
        long_name="Restic",
        icon=_ICON,
        version="0.1.1",
        author="Majakka contributors",
        capabilities=[Capability.BACKUP],
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/restic",
        description="Shows the restic backups of Linux hosts: their snapshots, when they run, and "
        "which last worked or failed. Makes a backup now, and removes snapshots.",
        tier=PluginTier.CORE,
        api_version="8.7",
        uses_hosts=True,
        default_tag="restic",
        sidebar=True,
        # On its own: the repository may be far away, or billed by the request.
        refresh=RefreshSpec(action="list", schedule="25 * * * *"),
        enriches=[DataPoint.BACKUPS],
        actions=[
            ActionSpec(
                short_name="list",
                name="Read the restic backups",
                description="Read the snapshots and schedules of restic, and how the last backups "
                "went.",
                uses_hosts=True,
                workflow=True,
                reads_only=True,
                timeout_seconds=600,
            ),
            ActionSpec(
                short_name="backup",
                name="Back up with restic",
                description="Make a backup of the host now, as chosen on its page, and wait until "
                "it is done.",
                uses_hosts=True,
                workflow=True,
                backs_up=True,
                timeout_seconds=_BACKUP_TIMEOUT,
            ),
            ActionSpec(
                short_name="forget",
                name="Forget restic snapshots",
                description="Remove snapshots from the repository.",
                uses_hosts=True,
                inputs=[
                    InputField(name="ids", label="Snapshots", required=True, max_length=20_000),
                    InputField(name="prune", label="Free the space too", type=FieldType.BOOL),
                ],
                timeout_seconds=_FORGET_TIMEOUT,
            ),
            ActionSpec(
                short_name="setup",
                name="Choose how a host is backed up",
                description="Save where restic gets its variables, and what a backup from "
                "Majakka does.",
            ),
        ],
        widgets=[
            WidgetSpec(
                id="failed",
                title="Failed backups",
                description="Hosts whose last restic backup failed.",
                usual=True,
            )
        ],
        panels=[
            PanelSpec(
                id="hosts",
                title="Backups",
                description="The hosts with their last successful and failed backup, and when the "
                "next one runs.",
                min_width=480,
                width=12,
                height=5,
                fit="height",
                refresh_seconds=60,
                actions=["list", "backup"],
                kind="table",
            ),
            PanelSpec(
                id="schedule",
                title="Schedule",
                description="When backups of one host run, and how the last ones went.",
                width=7,
                height=4,
                fit="height",
                refresh_seconds=60,
                actions=["list", "backup"],
                per_host=True,
                kind="table",
            ),
            PanelSpec(
                id="setup",
                title="Settings",
                description="The repository of one host, and how Majakka makes a backup.",
                width=5,
                height=4,
                fit="height",
                actions=["setup"],
                per_host=True,
                admin_only=True,
                kind="form",
            ),
            PanelSpec(
                id="snapshots",
                title="Snapshots",
                description="The snapshots in the repository of one host.",
                width=12,
                height=8,
                fit="window",
                actions=["forget"],
                per_host=True,
                kind="table",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, HostState] = {}  # by host id; a copy of the cache
        self._settings: dict[str, HostSettings] = {}  # by host id; a copy of the store
        self._runs: dict[str, Runs] = {}  # the same
        self._locks: dict[str, asyncio.Lock] = {}  # by host id: one at a time
        self._working: dict[str, str] = {}  # host id -> what is going on

    async def setup(self) -> None:
        for key in await self.ctx.cache.keys():
            entry = await self.ctx.cache.get(key)
            try:
                if entry:
                    self._states[key] = HostState.model_validate(entry.value)
            except ValidationError:  # from another version of this plugin
                await self.ctx.cache.delete(key)
        for key in await self.ctx.store.keys():
            kind, _, host_id = key.partition(":")
            entry = await self.ctx.store.get(key)
            try:
                if entry and kind == "settings":
                    self._settings[host_id] = HostSettings.model_validate(entry.value)
                elif entry and kind == "runs":
                    self._runs[host_id] = Runs.model_validate(entry.value)
            except ValidationError as exc:
                self.ctx.logger.warning("restic.not_loaded", key=key, errors=exc.error_count())

    # ------------------------------------------------------------------ hosts
    def _hosts(self) -> list[Host]:
        found = [h for h in self.ctx.hosts() if h.connection.transport == "ssh"]
        return sorted(found, key=lambda h: h.name.lower())

    def _host(self, host_id: str | None) -> Host | None:
        return next((h for h in self._hosts() if h.id == host_id), None)

    def _state(self, host: Host) -> HostState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

    def _runs_of(self, host: Host) -> Runs:
        return self._runs.get(host.id) or Runs()

    def _used(self, host: Host) -> HostSettings:
        """The settings of the host, with what was found there for those that are empty."""
        chosen = self._settings.get(host.id) or HostSettings()
        state = self._state(host)
        units = state.units if state else []
        source, how, unit = chosen.source, chosen.how, chosen.unit
        if not how and len(units) == 1:
            how, unit = "service", units[0].name
        if not chosen.env and state:
            # First those of the service that makes the backups, then in the order they were found.
            usable = [s.id for s in state.sources if s.usable]
            source = f"unit {unit}" if f"unit {unit}" in usable else next(iter(usable), "")
        return chosen.model_copy(update={"source": source, "how": how, "unit": unit})

    def _blocked(self, host: Host) -> str:
        """Why a backup cannot be started now, or an empty text."""
        if doing := self._working.get(host.id):
            return f"Wait: {doing}"
        if not self._used(host).how:
            return "Choose on the page of the host how to make a backup"
        return ""

    @asynccontextmanager
    async def _connect(self, host: Host, doing: str) -> AsyncIterator[Any]:
        """A connection for something that must not run twice at once on a host."""
        async with self._locks.setdefault(host.id, asyncio.Lock()):
            self._working[host.id] = doing
            try:
                async with await self.ctx.transports.open(host) as t:
                    yield t
            finally:
                del self._working[host.id]

    # ------------------------------------------------------------------ reading
    async def _read(self, t: Any, host: Host) -> HostState:
        result = await t.run(READ_COMMAND, sudo=True, timeout=120)
        try:
            state = parse(result.stdout, host.connection.address, datetime.now(UTC))
        except ValueError as exc:
            raise RuntimeError(result.stderr.strip()[-500:] or str(exc)) from exc
        old = self._state(host)
        self._states[host.id] = state  # _used() takes what was found from it
        await self._read_snapshots(t, host, state, old)
        try:
            await self.ctx.cache.set(host.id, state.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("restic.not_cached", host=host.id, error=str(exc))
        await self.ctx.enrich(host, {DataPoint.BACKUPS: len(state.active)})
        return state

    async def _read_snapshots(
        self, t: Any, host: Host, state: HostState, old: HostState | None
    ) -> None:
        """The schedules count, also if the repository cannot be read: the state then says why, and
        keeps the snapshots from before."""
        if not state.version:
            state.problem = "restic is not installed on this host."
            return
        env = self._used(host).env
        if not env:
            state.problem = pages.no_variables(state)
            return
        try:
            result = await t.run(snapshots_command(env), sudo=True, timeout=300)
            if not result.ok:
                raise ValueError(_reason(result))
            state.snapshots, state.total = parse_snapshots(result.stdout)
        except TimeoutError:
            state.problem = "The repository did not answer in time."
        except ValueError as exc:
            state.problem = f"Cannot read the repository: {exc}"
        if state.problem and old:
            state.snapshots, state.total = old.snapshots, old.total

    async def _read_after(self, t: Any, host: Host) -> None:
        """After a change. The result of the change counts, also if this fails."""
        try:
            await self._read(t, host)
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("restic.read_failed", host=host.id, error=repr(exc))

    # ------------------------------------------------------------------ actions
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # all of these use hosts
        if host.connection.transport != "ssh":
            return ActionResult(ok=False, message="This plugin is for hosts that use SSH.")
        if action == "list":
            return await self._list(host)
        if action == "backup":
            return await self._backup(host)
        if action == "forget":
            return await self._forget(host, inputs)
        raise ValueError(f"Unknown action: {action}")

    async def _list(self, host: Host) -> ActionResult:
        async with self._connect(host, "reading the backups") as t:
            state = await self._read(t, host)
        found = f"{len(state.active)} active schedules"
        if state.snapshots is not None and not state.problem:
            found += f", {len(state.own())} snapshots of this host"
        return ActionResult(message=f"{found}. {state.problem}".strip())

    async def _backup(self, host: Host) -> ActionResult:
        used = self._used(host)
        if not used.how:
            return ActionResult(
                ok=False, message="Choose on the page of the host in Restic how to make a backup."
            )
        async with self._connect(host, "making a backup") as t:
            command = service_command(used.unit) if used.how == "service" else backup_command(used)
            try:
                result = await t.run(command, sudo=True, timeout=_BACKUP_TIMEOUT)
            except Exception as exc:
                await self._note(host, error=f"The connection failed ({type(exc).__name__}).")
                raise
            if result.ok:
                await self._note(host)
            else:
                await self._note(host, error=_reason(result))
            await self._read_after(t, host)
        output = _output(result)
        if result.ok:
            return ActionResult(message=f"Backed up {host.name}.", output=output)
        if used.how == "paths" and result.exit_status == INCOMPLETE:
            text = "The snapshot is incomplete: some files could not be read. See the output."
        else:
            text = f"The backup failed: {_reason(result)}"
        return ActionResult(ok=False, message=text, output=output)

    async def _note(self, host: Host, error: str = "") -> None:
        """Remember how a backup from Majakka went."""
        now = datetime.now(UTC)
        old = self._runs_of(host)
        runs = (
            old.model_copy(update={"failed_at": now, "error": error[:500]})
            if error
            else old.model_copy(update={"ok_at": now})
        )
        self._runs[host.id] = runs
        await self.ctx.store.set(f"runs:{host.id}", runs.model_dump(mode="json"))

    async def _forget(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        try:
            ids = snapshot_ids(str(inputs.get("ids", "")))
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        state, env = self._state(host), self._used(host).env
        known = {s.id for s in (state.snapshots if state else None) or []}
        if not env or not set(ids) <= known:
            return ActionResult(ok=False, message="Some snapshots are gone. Reload the page.")
        prune = inputs.get("prune") is True
        async with self._connect(host, "removing snapshots") as t:
            result = await t.run(
                forget_command(env, ids, prune), sudo=True, timeout=_FORGET_TIMEOUT
            )
            await self._read_after(t, host)
        if not result.ok:
            return ActionResult(
                ok=False,
                message=f"Could not remove the snapshots: {_reason(result)}",
                output=_output(result),
            )
        return ActionResult(message=f"Removed {len(ids)} snapshots.", output=_output(result))

    # ------------------------------------------------------------------ pages
    async def widget_value(self, widget_id: str) -> WidgetValue:
        failed = [
            h
            for h in self._hosts()
            if pages.status(self._state(h), self._runs_of(h))[0] is HealthStatus.CRITICAL
        ]
        return WidgetValue(value=len(failed), href="/plugins/restic")

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        if panel_id == "hosts":
            hosts = self._hosts()
            if not hosts:
                return pages.no_hosts()
            rows = [(h, self._state(h), self._runs_of(h), self._blocked(h)) for h in hosts]
            working = {h.id: self._working[h.id] for h in hosts if h.id in self._working}
            return pages.overview(rows, working)
        host = self._host(view.get("host"))
        if host is None:
            return pages.message("This plugin is for hosts that use SSH.")
        state = self._state(host)
        if panel_id == "schedule":
            doing = self._working.get(host.id, "")
            return pages.schedules(host, state, self._runs_of(host), self._blocked(host), doing)
        if panel_id == "setup":
            chosen = self._settings.get(host.id) or HostSettings()
            return pages.setup(host, state, chosen, self._used(host))
        return pages.snapshots(host, state, view.get("others") == "true")

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        if action == "list" and not params.get("host"):
            if not (hosts := self._hosts()):
                return ActionResult(ok=False, message="There are no hosts to read.")
            job = await self.ctx.start_job("list", hosts)
            return ActionResult(message="Reading the backups…", job_id=job)
        host = self._host(params.get("host"))
        if host is None:
            return ActionResult(ok=False, message="No such host. Reload the page.")
        if action == "setup":
            return await self._save(host, params)
        if action == "list":
            job = await self.ctx.start_job("list", [host])
            return ActionResult(message=f"Reading the backups of {host.name}…", job_id=job)
        if action == "backup":
            if blocked := self._blocked(host):
                return ActionResult(ok=False, message=f"{blocked}.")
            job = await self.ctx.start_job("backup", [host])
            return ActionResult(message=f"Backing up {host.name}…", job_id=job)
        if action == "forget":
            try:
                ids = snapshot_ids(params.get("selected", ""))
                inputs = {"ids": ",".join(ids), "prune": params.get("prune") == "true"}
                job = await self.ctx.start_job("forget", [host], inputs)
            except ValueError as exc:
                return ActionResult(ok=False, message=str(exc))
            return ActionResult(message=f"Removing {len(ids)} snapshots…", job_id=job)
        raise ValueError(f"Unknown action: {action}")

    async def _save(self, host: Host, params: dict[str, str]) -> ActionResult:
        try:
            settings = check_settings(params)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        self._settings[host.id] = settings
        await self.ctx.store.set(f"settings:{host.id}", settings.model_dump())
        job = await self.ctx.start_job("list", [host])
        return ActionResult(message="Saved. Reading the backups…", job_id=job)


PLUGIN = ResticPlugin


def _output(result: Any) -> str:
    parts = [result.stdout.strip(), result.stderr.strip()]
    return clean("\n".join(p for p in parts if p))[-_MAX_OUTPUT:]


def _reason(result: Any) -> str:
    """The last line that says something, for a message."""
    lines = [x.strip() for x in result.stderr.splitlines() if x.strip()]
    return clean(lines[-1])[:300] if lines else f"exit status {result.exit_status}."
