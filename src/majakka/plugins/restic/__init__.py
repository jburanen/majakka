"""Backups with restic on Linux hosts, over SSH: their snapshots and schedules, and making one now.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. It runs the restic
of the host. The password of a repository stays there, in a file that Majakka only names: see
state.py for the commands. What was read is kept in the plugin's cache.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any

from pydantic import ValidationError

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    DataPoint,
    DrawerContent,
    DrawerSpec,
    FieldType,
    InputField,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    RefreshSpec,
    WidgetLink,
    WidgetSpec,
    WidgetValue,
)

from . import pages
from .live import ACCOUNT, ROOT
from .retention import MAX_REASON, Accepted, Outcome, check, issues
from .state import (
    INCOMPLETE,
    READ_COMMAND,
    HostSettings,
    HostState,
    Runs,
    Schedule,
    Usage,
    backup_command,
    check_line,
    check_settings,
    clean,
    edit_command,
    forget_command,
    needs_sudo,
    parse,
    parse_size,
    parse_snapshots,
    run_command,
    service_command,
    snapshot_ids,
    snapshots_command,
    stats_command,
    usage_command,
)
from .state import output as printed

# The umbrella that the gopher of restic holds.
_ICON = '<path d="M12 2.5V4M2.5 13a9.5 9 0 0 1 19 0zM12 13v6a2.5 2.5 0 0 1-5 0"/>'
_BACKUP_TIMEOUT = 12 * 3600
_FORGET_TIMEOUT = 6 * 3600
_MAX_OUTPUT = 20_000
_KEEP_ACCEPTED = timedelta(days=1100)
_MEASURE_SECONDS = 600  # for what is in the repository, each time
_MAX_STATS = 8  # sizes to ask for in one go


class ResticPlugin(Plugin):
    manifest = PluginManifest(
        id="restic",
        short_name="restic",
        long_name="Restic",
        icon=_ICON,
        version="0.2.3",
        author="Majakka contributors",
        capabilities=[Capability.BACKUP],
        homepage="https://restic.net",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/restic",
        description="Shows the restic backups of Linux hosts: their snapshots, when they run, and "
        "which last worked or failed. Makes a backup now, and removes snapshots.",
        tier=PluginTier.CORE,
        api_version="9.7",
        uses_hosts=True,
        default_tag="restic",
        sidebar=True,
        # On its own: the repository may be far away, or billed by the request.
        refresh=RefreshSpec(action="list", schedule="25 * * * *"),
        enriches=[DataPoint.BACKUPS],
        settings=[
            InputField(
                name="backup_before_updates",
                group="Updates",
                label="Make a backup before installing updates",
                type=FieldType.BOOL,
                default=False,
                help="On hosts that use this plugin. You can choose otherwise for each job and "
                "each step of a workflow. If it fails, the updates are not installed.",
            )
        ],
        actions=[
            ActionSpec(
                short_name="list",
                name="Read the restic backups",
                description="Read the snapshots and schedules of restic, and how the last backups "
                "went.",
                uses_hosts=True,
                workflow=True,
                reads_only=True,
                timeout_seconds=1800,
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
                short_name="run",
                name="Run what is scheduled",
                description="Run lines of the crontabs that use restic, or the services of its "
                "timers, now.",
                uses_hosts=True,
                inputs=[InputField(name="lines", label="Lines", required=True, max_length=20_000)],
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
            ActionSpec(
                short_name="accept",
                name="Accept issues",
                description="Accept missing or old snapshots as they are.",
            ),
            ActionSpec(
                short_name="withdraw",
                name="Stop accepting issues",
                description="Report missing or old snapshots again.",
            ),
            ActionSpec(
                short_name="edit_line",
                name="Change a crontab line",
                description="Change when a line of a crontab runs restic, and its command.",
            ),
            ActionSpec(
                short_name="remove_line",
                name="Remove a crontab line",
                description="Remove a line that runs restic from a crontab.",
            ),
        ],
        drawers=[
            DrawerSpec(
                id="line",
                title="Crontab line",
                actions=["edit_line", "remove_line"],
                admin_only=True,
            ),
            DrawerSpec(
                id="setup",
                title="Backup setup",
                actions=["setup"],
                admin_only=True,
                host_settings=True,
            ),
        ],
        widgets=[
            WidgetSpec(
                id="failed",
                title="Failed backups",
                description="Hosts whose last restic backup failed.",
                usual=True,
            ),
            WidgetSpec(
                id="docs",
                title="Restic docs",
                description="The documentation for the version of restic on this host.",
                usual=True,
                host_link=True,
            ),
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
                id="host_sizes",
                title="Backup size by host",
                description="How much the snapshots of each host take in the repository.",
                min_width=240,
                width=4,
                height=4,
                refresh_seconds=60,
                kind="ring",
            ),
            PanelSpec(
                id="schedule",
                title="Schedule",
                description="When backups of one host run, and how the last ones went.",
                width=9,
                height=4,
                fit="height",
                refresh_seconds=60,
                actions=["list", "run"],
                per_host=True,
                kind="table",
            ),
            PanelSpec(
                id="setup",
                title="Setup",
                description="How the backups of one host are scheduled and where they go, with the "
                "settings.",
                min_width=240,
                width=3,
                height=4,
                fit="height",
                per_host=True,
                admin_only=True,
                kind="text",
            ),
            PanelSpec(
                id="retention",
                title="Issue resolution",
                description="Whether one host has the snapshots that its schedule and the rules of "
                "restic forget say: gaps, and old ones that were not removed.",
                width=12,
                height=3,
                fit="height",
                refresh_seconds=60,
                actions=["accept", "withdraw"],
                per_host=True,
                kind="table",
            ),
            PanelSpec(
                id="snapshots",
                title="Snapshots",
                description="The snapshots in the repository of one host.",
                width=8,
                height=8,
                fit="window",
                refresh_seconds=60,
                actions=["forget"],
                per_host=True,
                kind="table",
            ),
            PanelSpec(
                id="sizes",
                title="Backup size by path",
                description="How much the snapshots of each path of a host take in the repository.",
                min_width=240,
                width=4,
                height=4,
                per_host=True,
                kind="ring",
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
        if not chosen.how and state and state.runnable(backups=True):
            how = "schedule"
        if not chosen.env and state:
            # First those of the service that makes the backups, then in the order they were found.
            usable = [s.id for s in state.sources if s.usable]
            source = f"unit {unit}" if f"unit {unit}" in usable else next(iter(usable), "")
            source = state.shell or source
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
        chosen = self._settings.get(host.id) or HostSettings()
        if env := self._used(host).env:
            state.problem = await self._list_snapshots(t, state, env, 300)
        else:
            state.problem = pages.no_variables(state)
        if state.problem and not chosen.env:
            # As a person would: just run it, as the account and then as root.
            for shell in (ACCOUNT, ROOT):
                if not await self._list_snapshots(t, state, shell, 90):
                    state.shell, state.problem = shell, ""
                    break
        if state.problem and old:
            state.snapshots, state.total, state.usage = old.snapshots, old.total, old.usage
            state.checks, state.notes = old.checks, old.notes
        elif not state.problem:
            state.checks, state.notes = check(state)
            env = self._used(host).env
            await self._measure(t, state, old, env)
            await self._measure_usage(t, state, old, env)

    async def _measure(self, t: Any, state: HostState, old: HostState | None, env: str) -> None:
        """Older versions of restic do not keep the size of a snapshot. Ask for that of the newest
        one of each path, once: a snapshot does not change."""
        known = {s.id: s.size for s in (old.snapshots if old else None) or []}
        for s in state.snapshots or []:
            s.size = known.get(s.id) if s.size is None else s.size
        missing = [found[0] for found in state.newest().values() if found[0].size is None]
        for s in missing[:_MAX_STATS]:
            try:
                result = await t.run(stats_command(env, s.id), sudo=needs_sudo(env), timeout=120)
            except TimeoutError:
                return  # the others would take as long
            if result.ok:
                s.size = parse_size(printed(result.stdout))

    async def _measure_usage(
        self, t: Any, state: HostState, old: HostState | None, env: str
    ) -> None:
        """What is in the repository. restic goes through all snapshots for it, so only when they
        changed, and not for too long. What was not measured again keeps its last size."""
        wanted = state.to_measure()
        known = old.usage if old else {}
        state.usage = {name: known[name] for name in wanted if name in known}
        until = monotonic() + _MEASURE_SECONDS
        for name, (paths, of) in wanted.items():
            if name in known and known[name].of == of:
                continue
            if (left := until - monotonic()) < 1:
                return
            try:
                command = usage_command(env, state.hostname, paths)
                result = await t.run(command, sudo=needs_sudo(env), timeout=left)
            except TimeoutError:
                return
            size = parse_size(printed(result.stdout)) if result.ok else None
            if size is not None:
                state.usage[name] = Usage(size=size, of=of)

    async def _list_snapshots(self, t: Any, state: HostState, env: str, timeout: float) -> str:
        """Why it did not work, or an empty text."""
        try:
            result = await t.run(snapshots_command(env), sudo=needs_sudo(env), timeout=timeout)
            if not result.ok:
                raise ValueError(_reason(result))
            state.snapshots, state.total = parse_snapshots(printed(result.stdout))
        except TimeoutError:
            return "The repository did not answer in time."
        except ValueError as exc:
            return f"Cannot read the repository: {exc}"
        return ""

    async def _read_after(self, t: Any, host: Host) -> None:
        """After a change. The result of the change counts, also if this fails."""
        try:
            await self._read(t, host)
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("restic.read_failed", host=host.id, error=repr(exc))

    # ------------------------------------------------------------------ actions
    def backs_up_before_updates(self) -> bool:
        return self.ctx.settings().get("backup_before_updates") is True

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
        if action == "run":
            return await self._run(host, str(inputs.get("lines", "")).split(","))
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
        state = self._state(host)
        if used.how == "schedule" and state:
            return await self._run(host, [s.run for s in state.runnable(backups=True)])
        async with self._connect(host, "making a backup") as t:
            service = used.how == "service"
            command = service_command(used.unit) if service else backup_command(used)
            sudo = service or needs_sudo(used.env)
            try:
                result = await t.run(command, sudo=sudo, timeout=_BACKUP_TIMEOUT)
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

    async def _run(self, host: Host, lines: list[str]) -> ActionResult:
        """One after the other. If a backup fails, nothing is removed or checked after it."""
        state = self._state(host)
        known = {s.run: s for s in (state.schedules if state else []) if s.run}
        if not lines or not set(lines) <= known.keys():
            return ActionResult(ok=False, message="The schedule has changed. Refresh it first.")
        chosen = sorted((known[x] for x in dict.fromkeys(lines)), key=lambda s: not s.backs_up)
        outputs: list[str] = []
        failed: list[str] = []
        backups_failed, skipped = "", 0
        went: dict[str, Outcome] = {}
        async with self._connect(host, "running what is scheduled") as t:
            for s in chosen:
                if backups_failed and not s.backs_up:
                    skipped += 1
                    continue
                name = s.command or s.unit
                try:
                    result = await t.run(run_command(s), sudo=True, timeout=_BACKUP_TIMEOUT)
                except Exception as exc:
                    if s.backs_up:
                        await self._note(host, f"The connection failed ({type(exc).__name__}).")
                    raise
                outputs.append(f"# {name}\n{_output(result)}".strip())
                error = "" if result.ok else _reason(result)[:500]
                went[s.key] = Outcome(at=datetime.now(UTC), error=error)
                if not result.ok:
                    failed.append(f"{name[:200]}: {_reason(result)}")
                    if s.backs_up:
                        backups_failed = "; ".join(failed)
            await self._note_lines(host, went)
            if any(s.backs_up for s in chosen):
                await self._note(host, error=backups_failed)
            await self._read_after(t, host)
        output = "\n\n".join(outputs)[-_MAX_OUTPUT:]
        if failed:
            text = f"{len(failed)} of {len(chosen)} failed: {'; '.join(failed)}"
            if skipped:
                text += f" {skipped} that would come after the backups did not run."
            return ActionResult(ok=False, message=text, output=output)
        what = "1 line" if len(chosen) == 1 else f"{len(chosen)} lines"
        return ActionResult(message=f"Ran {what} of the schedule.", output=output)

    async def _note_lines(self, host: Host, went: dict[str, Outcome]) -> None:
        """Remember how these lines of the schedule went, and forget those that are gone."""
        state, old = self._state(host), self._runs_of(host)
        now = {s.key for s in (state.schedules if state else [])}
        lines = {key: o for key, o in (old.lines | went).items() if key in now}
        self._runs[host.id] = runs = old.model_copy(update={"lines": lines})
        await self.ctx.store.set(f"runs:{host.id}", runs.model_dump(mode="json"))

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
                forget_command(env, ids, prune), sudo=needs_sudo(env), timeout=_FORGET_TIMEOUT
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

    async def host_link(self, widget_id: str, host_id: str) -> WidgetLink:
        host = next((h for h in self._hosts() if h.id == host_id), None)
        state = self._state(host) if host else None
        return pages.docs(state.version if state else "")

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        if panel_id == "hosts":
            hosts = self._hosts()
            if not hosts:
                return pages.no_hosts()
            rows = [(h, self._state(h), self._runs_of(h), self._blocked(h)) for h in hosts]
            working = {h.id: self._working[h.id] for h in hosts if h.id in self._working}
            return pages.overview(rows, working)
        if panel_id == "host_sizes":
            return pages.host_sizes([(h, self._state(h)) for h in self._hosts()])
        host = self._host(view.get("host"))
        if host is None:
            return pages.message("This plugin is for hosts that use SSH.")
        state = self._state(host)
        if panel_id == "schedule":
            doing = self._working.get(host.id, "")
            return pages.schedules(host, state, self._runs_of(host), doing)
        if panel_id == "retention":
            return pages.retention(host, state, self._runs_of(host))
        if panel_id == "sizes":
            return pages.sizes(state)
        if panel_id == "setup":
            return pages.setup(host, state, self._settings.get(host.id), self._used(host))
        return pages.snapshots(host, state, view.get("others") == "true")

    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        if (host := self._host(view.get("host"))) is None:
            raise ValueError("This plugin is for hosts that use SSH.")
        state = self._state(host)
        if drawer_id == "setup":
            return pages.edit_setup(host, state, self._settings.get(host.id), self._used(host))
        found = self._line(host, view)
        if state is None or found is None:
            raise ValueError("This line is no longer there. Refresh the schedule.")
        return pages.line(host, state, found)

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        if (host := self._host(params.get("host"))) is None:
            return ActionResult(ok=False, message="No such host. Reload the page.")
        if action == "setup":
            return await self._save(host, params)
        return await self._edit_line(host, params, remove=action == "remove_line")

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
        if action == "list":
            job = await self.ctx.start_job("list", [host])
            return ActionResult(message=f"Reading the backups of {host.name}…", job_id=job)
        if action == "backup":
            if blocked := self._blocked(host):
                return ActionResult(ok=False, message=f"{blocked}.")
            job = await self.ctx.start_job("backup", [host])
            return ActionResult(message=f"Backing up {host.name}…", job_id=job)
        if action in ("accept", "withdraw"):
            return await self._accept(host, params, action == "accept")
        if action == "run":
            if doing := self._working.get(host.id):
                return ActionResult(ok=False, message=f"Wait: {doing}.")
            state, line = self._state(host), params.get("line", "")
            lines = [line] if line else [s.run for s in state.runnable()] if state else []
            known = {s.run for s in state.schedules if s.run} if state else set()
            if not lines or not set(lines) <= known:
                return ActionResult(ok=False, message="The schedule has changed. Reload the page.")
            job = await self.ctx.start_job("run", [host], {"lines": ",".join(lines)})
            return ActionResult(message=f"Running it on {host.name}…", job_id=job)
        if action == "forget":
            try:
                ids = snapshot_ids(params.get("selected", ""))
                inputs = {"ids": ",".join(ids), "prune": params.get("prune") == "true"}
                job = await self.ctx.start_job("forget", [host], inputs)
            except ValueError as exc:
                return ActionResult(ok=False, message=str(exc))
            return ActionResult(message=f"Removing {len(ids)} snapshots…", job_id=job)
        raise ValueError(f"Unknown action: {action}")

    async def _accept(self, host: Host, params: dict[str, str], accepted: bool) -> ActionResult:
        """Core puts them in the exception log, and tells who wants to know."""
        state, runs = self._state(host), self._runs_of(host)
        there = {i.id: i for _, own in issues(state, runs.accepted) for i in own} if state else {}
        # The keys of rows start with a number, and those of folders without an issue are one.
        given = [x.partition("-") for x in params.get("selected", "").splitlines()]
        ids = [rest if first.isdecimal() else f"{first}-{rest}" for first, _, rest in given]
        ids = [i for i in ids if i]
        if any(i not in there for i in ids):
            return ActionResult(ok=False, message="The issues have changed. Reload the page.")
        chosen = [there[i] for i in ids if (there[i].accepted is None) == accepted]
        if not chosen:
            what = "is not accepted yet" if accepted else "was accepted"
            return ActionResult(ok=False, message=f"Select an issue that {what}.")
        reason = " ".join(params.get("reason", "").split())
        if len(reason) > MAX_REASON:
            return ActionResult(ok=False, message=f"A reason has up to {MAX_REASON} characters.")
        now = datetime.now(UTC)
        # Those of long ago are about snapshots that no rule looks at any more.
        kept = {k: a for k, a in runs.accepted.items() if a.at > now - _KEEP_ACCEPTED}
        for issue in chosen:
            for key in issue.keys:
                if accepted:
                    kept[key] = Accepted(at=now, reason=reason)
                else:
                    kept.pop(key, None)
        self._runs[host.id] = runs = runs.model_copy(update={"accepted": kept})
        await self.ctx.store.set(f"runs:{host.id}", runs.model_dump(mode="json"))
        texts = [f"{', '.join(i.paths)}: {i.text}" for i in chosen]
        await self.ctx.record_exception(host, texts, accepted=accepted, reason=reason)
        number = "the issue" if len(chosen) == 1 else f"{len(chosen)} issues"
        said = f"Accepted {number}." if accepted else f"{number.capitalize()} will count again."
        return ActionResult(message=said)

    def _line(self, host: Host, given: dict[str, str]) -> Schedule | None:
        """The crontab line that a page or button is about, if it can be changed."""
        state = self._state(host)
        lines = [s for s in (state.schedules if state else []) if s.editable]
        return next((s for s in lines if s.run == given.get("line")), None)

    async def _edit_line(self, host: Host, params: dict[str, str], remove: bool) -> ActionResult:
        """Not a job: the database keeps the inputs of those, and someone may enter a password in
        a command. The log only says what kind of change it was."""
        found = self._line(host, params)
        if found is None or params.get("was") != found.command:
            return ActionResult(ok=False, message="The schedule has changed. Refresh it first.")
        when, command = found.when, ""
        if not remove:
            try:
                when, command = check_line(
                    params.get("when", ""), params.get("command", ""), found.when
                )
            except ValueError as exc:
                return ActionResult(ok=False, message=str(exc))
            if not command and "***" not in found.command:
                return ActionResult(ok=False, message="Enter the command.")
            if when == found.when and command in ("", found.command):
                return ActionResult(message="Nothing was changed.", changed=False)
            command = "" if command == found.command else command
        if doing := self._working.get(host.id):
            return ActionResult(ok=False, message=f"Wait: {doing}.")
        async with self._connect(host, "changing the crontab") as t:
            order = edit_command(found, when, command, remove)
            result = await t.run(order, sudo=True, timeout=25)
        changed = "removed" if remove else "schedule and command" if command else "schedule"
        await self.ctx.record(
            "remove_line" if remove else "edit_line",
            host,
            success=result.ok,
            by_user=True,
            file=found.source,
            changed=changed,
        )
        if not result.ok:
            text = f"The crontab was not changed: {_reason(result)}"
            return ActionResult(ok=False, message=text, persistent=True)
        job = await self.ctx.start_job("list", [host])
        text = "Removed the line." if remove else "Changed the line."
        return ActionResult(message=text, job_id=job)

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
    parts = [printed(result.stdout).strip(), result.stderr.strip()]
    return clean("\n".join(p for p in parts if p))[-_MAX_OUTPUT:]


def _reason(result: Any) -> str:
    """The last line that says something, for a message."""
    lines = [x.strip() for x in result.stderr.splitlines() if x.strip()]
    return clean(lines[-1])[:300] if lines else f"exit status {result.exit_status}."
