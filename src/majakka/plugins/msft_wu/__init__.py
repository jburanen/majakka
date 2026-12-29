"""Windows Update: the pending and installed updates of Windows hosts, over WinRM.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. Like apt, it
is a PatchProvider. See state.py for how a host is read and how updates are installed, and
pages.py for what the panels show. What was read is kept in the plugin's cache.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from majakka.core.models import Host, PatchOptions, PatchResult, PendingUpdate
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
    Text,
)

from . import pages
from .cves import PREFIX, Cves
from .state import (
    KEY,
    READ,
    RESTART,
    SECURITY_CLASS,
    START,
    TASK,
    WATCH,
    HostState,
    Outcome,
    WuError,
    criteria,
    parse,
    run,
    title,
    update_ids,
    work_command,
)

MODES = {"all": "All", "security": "Only security updates"}
POLL = 15.0  # seconds between looks at the task that installs
STRIKES = 4  # looks in a row that find no task and no outcome, or no connection
INSTALL_TIMEOUT = 4 * 3600  # as long as the task may run
MAX_IDS = 200


def _switch(name: str, label: str) -> InputField:
    return InputField(name=name, label=label, type=FieldType.BOOL, default=False)


def _action(short_name: str, name: str, description: str, *inputs: InputField) -> ActionSpec:
    return ActionSpec(
        short_name=short_name,
        name=name,
        description=description,
        uses_hosts=True,
        workflow=True,
        inputs=list(inputs),
        reads_only=not inputs,  # those that change something ask how
        simulates_with="dry_run" if inputs else "",
        patches=short_name == "apply",
        restarts_with="allow_reboot" if short_name == "apply" else "",
        timeout_seconds=INSTALL_TIMEOUT + 900 if inputs else 1200,
    )


def _panel(
    id: str, title: str, description: str, height: float, *actions: str, **more: Any
) -> PanelSpec:
    return PanelSpec(
        id=id,
        title=title,
        description=description,
        min_width=480,
        height=height,
        refresh_seconds=15,
        actions=list(actions),
        dashboard=False,  # to work with, not to look at
        **{"width": 12, **more},
    )


_RING_WIDTH, _BESIDE = 2.3333, 9.6667  # of 12 columns: a ring, and By Host beside the rings
# What the rings filter the tables by. Each panel: the id, and the name in its view.
_RING_OF = {"types": "severity", "classes": "type", "hosts": "on", "systems": "os"}
RINGS = list(_RING_OF.values())
TABLES = [*RINGS, pages.LEVELS]  # the tables follow the columns Critical and Important too


def _overview(id: str, title: str, description: str, **more: Any) -> PanelSpec:
    """For all hosts, or for a group of them: users can add these more than once."""
    tags = InputField(
        name="tags",
        label="Only hosts with one of these tags",
        placeholder="critical",
        help="Separated by commas. Leave empty for all hosts of this plugin.",
        max_length=200,
    )
    size: dict[str, Any] = {"min_width": 260, "width": 2.5, "height": 2.5} | more
    return PanelSpec(
        id=id,
        title=title,
        description=description,
        refresh_seconds=30,
        settings=[tags],
        multiple=True,
        **size,
    )


def _tags(text: str) -> set[str]:
    return {t.strip().casefold() for t in text.split(",")} - {""}


class MsftWuPlugin(Plugin):
    manifest = PluginManifest(
        id="msft_wu",
        short_name="msft-wu",
        long_name="Windows Update",
        # A window in perspective with two round arrows, like the icon of Windows Update.
        icon='<path d="M3.5 6.5L20.5 3.5v17L3.5 17.5z"/><path d="M9 12a3.5 3.5 0 0 1 6.5-1.8'
        'M15.8 7.9l-.3 2.3-2.3-.4M16 12a3.5 3.5 0 0 1-6.5 1.8M9.2 16.1l.3-2.3 2.3.4"/>',
        version="0.1.11",
        author="Majakka contributors",
        capabilities=[Capability.PATCHING],
        homepage="https://learn.microsoft.com/en-us/windows/win32/wua_sdk/portal-client",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/msft_wu",
        description="Find and install the updates of Windows servers and desktops with Windows "
        "Update, over WinRM.",
        tier=PluginTier.CORE,
        api_version="9.4",
        uses_hosts=True,
        default_tag="msft-wu",
        refresh=RefreshSpec(action="list"),  # asks no server: that is up to the user
        sidebar=True,
        enriches=[p for p in DataPoint if p is not DataPoint.BACKUPS],
        group_help={
            "Drivers": "Updates for the hardware of a host, next to those of Windows.",
            "CVE scores": "How serious the security holes are that updates close.",
        },
        settings=[
            InputField(
                name="drivers",
                category="Updates",
                group="Drivers",
                label="Include drivers",
                type=FieldType.BOOL,
                default=False,
                help="Windows Update also offers drivers for the hardware of a host. Most "
                "servers get theirs from the maker of the hardware.",
            ),
            InputField(
                name="cves",
                category="Updates",
                group="CVE scores",
                label="Look up the scores of the CVEs that updates resolve",
                type=FieldType.BOOL,
                default=True,
                help="Windows Update says which CVEs an update resolves. Majakka asks cve.org and "
                "nvd.nist.gov for their scores, and only sends them the numbers of the CVEs.",
            ),
        ],
        actions=[
            _action(
                "check",
                "Check for Windows updates",
                "Ask Windows Update or WSUS for new updates, and read the installed ones.",
            ),
            _action(
                "list",
                "Read the state of Windows updates",
                "Read the updates that Windows found the last time it looked, without asking "
                "Windows Update or WSUS again.",
            ),
            _action(
                "apply",
                "Install Windows updates",
                "Download and install all pending updates, or only some.",
                InputField(
                    name="mode",
                    label="Which updates",
                    type=FieldType.SELECT,
                    choices=MODES,
                    default="all",
                ),
                InputField(
                    name="packages",
                    label="Only these updates",
                    placeholder="KB5034441",
                    help="KB articles or ids of updates, separated by commas. Leave empty for all.",
                    max_length=20_000,
                ),
                _switch("dry_run", "Only list what would be installed"),
                _switch("allow_reboot", "Restart the host if an update needs it"),
            ),
        ],
        # At first: the rings Security and Updates by Type one above the other on the left, By
        # Host beside them, and By Update below, down to the bottom of the window. The rings by
        # host and by OS are there to add.
        panels=[
            _overview(
                "types",
                "Security",
                "A ring of the security updates, by how severe Microsoft rates them.",
                width=_RING_WIDTH,
                shares=RINGS,
                kind="ring",
            ),
            _overview(
                "pending",
                "By Host",
                "A table of the hosts and their updates. The rings on the same page filter it.",
                min_width=480,
                width=_BESIDE,
                height=5,
                shares=TABLES,
                actions=["check"],
                kind="table",
            ),
            _overview(
                "classes",
                "Updates by Type",
                "A ring of all pending updates, by their classification in Windows Update.",
                width=_RING_WIDTH,
                shares=RINGS,
                kind="ring",
            ),
            _overview(
                "hosts",
                "Updates by Host",
                "A ring of all pending updates, by the host that needs them.",
                shares=RINGS,
                usual=False,
                kind="ring",
            ),
            _overview(
                "systems",
                "Updates by OS",
                "A ring of all pending updates, by operating system and version.",
                width=3,
                shares=RINGS,
                usual=False,
                kind="ring",
            ),
            _panel(
                "updates",
                "By Update",
                "Every update of every host, to install one by one or together. The rings on the "
                "same page filter it.",
                6.5,
                "apply",
                fit="window",
                shares=TABLES,
                kind="table",
            ),
            _panel(
                "host",
                "Windows Updates",
                "The pending and installed updates of one host.",
                14,
                *("check", "apply"),
                per_host=True,
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, HostState] = {}  # by host id; a copy of the cache
        self._locks: dict[str, asyncio.Lock] = {}  # by host id: one at a time
        self._working: dict[str, str] = {}  # host id -> what is going on
        self._cves = Cves(ctx, self._with_cves, self._all_updates)

    async def setup(self) -> None:
        await self._cves.load()
        for host_id in await self.ctx.cache.keys():
            if host_id.startswith(PREFIX):
                continue
            entry = await self.ctx.cache.get(host_id)
            if entry is None:
                continue
            try:
                self._states[host_id] = HostState.model_validate(entry.value)
            except ValueError:  # from another version of this plugin
                await self.ctx.cache.delete(host_id)

    async def teardown(self) -> None:
        await self._cves.close()

    def _with_cves(self) -> bool:
        return self.ctx.settings().get("cves") is not False

    def _all_updates(self) -> list[PendingUpdate]:
        return [u for s in self._states.values() for u in s.updates]

    def _scores(self) -> Cves | None:
        return self._cves if self._with_cves() else None

    # ------------------------------------------------------------------ hosts
    async def supports(self, host: Host) -> bool:
        return host.os_type == "windows" and host.connection.transport == "winrm"

    async def _hosts(self) -> list[Host]:
        found = [h for h in self.ctx.hosts() if await self.supports(h)]
        return sorted(found, key=lambda h: h.name.lower())

    def _state(self, host: Host) -> HostState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

    def _criteria(self) -> str:
        return criteria(self.ctx.settings().get("drivers") is True)

    @asynccontextmanager
    async def _busy(self, host: Host, doing: str) -> AsyncIterator[None]:
        """For something that must not run twice at once on a host."""
        async with self._locks.setdefault(host.id, asyncio.Lock()):
            self._working[host.id] = doing
            try:
                yield
            finally:
                del self._working[host.id]

    async def _read(self, host: Host, *, online: bool = False) -> HostState:
        async with await self.ctx.transports.open(host) as t:
            answers = await run(
                t, READ, 900 if online else 300, online=online, criteria=self._criteria()
            )
        old, now = self._state(host), datetime.now(UTC)
        checked_at = now if online else old.checked_at if old else None
        state = parse(answers, host.connection.address, now, checked_at)
        self._states[host.id] = state
        try:
            await self.ctx.cache.set(host.id, state.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("msft-wu.not_cached", host=host.id, error=str(exc))
        await self.ctx.enrich(host, pages.data_points(state))
        self._cves.score_all()
        return state

    async def _read_after(self, host: Host) -> HostState | None:
        """After a change. The result of the change counts, also if this fails."""
        try:
            return await self._read(host)
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("msft-wu.read_failed", host=host.id, error=repr(exc))
            self._states.pop(host.id, None)  # out of date now
            await self.ctx.cache.delete(host.id)
            return None

    # ------------------------------------------------------------------ updates
    async def check(self, host: Host) -> list[PendingUpdate]:
        async with self._busy(host, "checking for updates"):
            return (await self._read(host, online=True)).updates

    async def apply(self, host: Host, options: PatchOptions) -> PatchResult:
        return await self._install(host, options, "security" if options.security_only else "all")

    async def _install(self, host: Host, options: PatchOptions, mode: str) -> PatchResult:
        try:
            wanted = set(update_ids(" ".join(options.packages or [])))
            if options.packages is not None and not wanted:
                raise ValueError("No updates given.")
            if len(wanted) > MAX_IDS:
                raise ValueError(f"Choose at most {MAX_IDS} updates at once.")
        except ValueError as exc:
            return PatchResult(host_id=host.id, success=False, error=str(exc))
        async with self._busy(host, "installing updates"):
            before = await self._read(host)
            pool = before.security if mode == "security" else before.updates
            chosen = [u for u in pool if not wanted or wanted & _names(u)]
            if not chosen:
                return PatchResult(
                    host_id=host.id,
                    success=True,
                    reboot_required=before.reboot_required,
                    output="There are no such updates on this host.",
                )
            if options.dry_run:
                lines = [f"{title(u)} ({u.package})" for u in chosen]
                return PatchResult(host_id=host.id, success=True, output="\n".join(lines))
            outcome = await self._run_task(host, chosen, mode)
            after = await self._read_after(host)
            reboot = outcome.reboot or bool(after and after.reboot_required)
            rebooted = False
            wanted_reboot = reboot and options.allow_reboot and outcome.ok
            held = wanted_reboot and not self.ctx.may_reboot(host)
            if wanted_reboot and not held:
                try:
                    async with await self.ctx.transports.open(host) as t:
                        await run(t, RESTART, 60)
                    rebooted = True
                except Exception as exc:  # noqa: BLE001 - the updates are installed all the same
                    self.ctx.logger.warning("msft-wu.restart_failed", host=host.id, error=repr(exc))
        done = {str(u.get("id")) for u in outcome.updates if u.get("code") in (2, 3)}
        return PatchResult(
            host_id=host.id,
            success=outcome.ok,
            applied=[u for u in chosen if u.metadata.get("id") in done],
            reboot_required=reboot,
            rebooted=rebooted,
            reboot_held=held,
            output="\n".join(outcome.lines()),
            error=None if outcome.ok else outcome.error or "Not every update was installed.",
        )

    async def _run_task(self, host: Host, chosen: list[PendingUpdate], mode: str) -> Outcome:
        """Start the task that installs, and wait until it is done."""
        number = secrets.token_hex(8)
        encoded = work_command(
            run=number,
            key=KEY,
            criteria=self._criteria(),
            mode=mode,
            ids=[str(u.metadata.get("id", "")) for u in chosen],
            security=SECURITY_CLASS,
        )
        async with await self.ctx.transports.open(host) as t:
            await run(t, START, 120, task=TASK, key=KEY, encoded=encoded)
        strikes = 0
        async with asyncio.timeout(INSTALL_TIMEOUT):
            while True:
                await asyncio.sleep(POLL)
                try:
                    async with await self.ctx.transports.open(host) as t:
                        found = (await run(t, WATCH, 60, task=TASK, key=KEY, run=number))[0]
                except Exception as exc:  # noqa: BLE001 - such as a host that restarts by itself
                    self.ctx.logger.info("msft-wu.watch_failed", host=host.id, error=repr(exc))
                    found = {}
                state = found.get("state") or {}
                if state.get("run") == number:
                    step = str(state.get("step", ""))
                    if step in ("done", "failed"):
                        return Outcome.model_validate(state)
                    count = f", {state['count']}" if state.get("count") else ""
                    self._working[host.id] = f"installing updates: {step}{count}"
                if found and (found.get("running") or state.get("run") == number):
                    strikes = 0
                    continue
                strikes += 1
                if strikes >= STRIKES:
                    raise WuError("The task that installs the updates stopped without a result.")

    # ------------------------------------------------------------------ jobs and workflows
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # all actions use hosts
        if not await self.supports(host):
            return ActionResult(ok=False, message="This is not a Windows host with WinRM.")
        try:
            if action == "check":
                return await self._run_check(host)
            if action == "list":
                return await self._run_list(host)
            return await self._run_apply(host, inputs)
        except WuError as exc:
            return ActionResult(ok=False, message=str(exc))

    async def _run_check(self, host: Host) -> ActionResult:
        async with self._busy(host, "checking for updates"):
            state = await self._read(host, online=True)
        return ActionResult(
            message=f"{len(state.updates)} update(s) available, "
            f"{len(state.security)} for security.",
            output="\n".join(f"{title(u)} ({u.package})" for u in state.updates),
        )

    async def _run_list(self, host: Host) -> ActionResult:
        async with self._busy(host, "reading updates"):
            state = await self._read(host)
        installed, total = len(state.hotfixes), len(state.updates)
        return ActionResult(message=f"{installed} update(s) installed, {total} available.")

    async def _run_apply(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        try:
            packages = update_ids(inputs.get("packages", "")) or None
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        options = PatchOptions(
            packages=packages,
            dry_run=bool(inputs.get("dry_run")),
            allow_reboot=bool(inputs.get("allow_reboot")),
        )
        result = await self._install(host, options, inputs.get("mode", "all"))
        if not result.success:
            return ActionResult(
                ok=False, message=result.error or "Installing failed.", output=result.output
            )
        if options.dry_run:
            return ActionResult(message="Only listed: see the output.", output=result.output)
        message = f"{len(result.applied)} update(s) installed." if result.applied else result.output
        if result.reboot_required:
            message += " Restarting." if result.rebooted else " A restart is required."
            if result.reboot_held:
                message += " It was not done: outside the maintenance window of the host."
        return ActionResult(message=message, output=result.output, restarted=result.rebooted)

    # ------------------------------------------------------------------ panels
    def _in_progress(self, hosts: Iterable[Host]) -> list[Text]:
        now = [f"{h.name} ({self._working[h.id]})" for h in hosts if h.id in self._working]
        return [Text(text=f"In progress: {', '.join(now)}.")] if now else []

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        hosts = await self._hosts()
        names = pages.labels(hosts)
        if panel_id == "host":
            host = next((h for h in hosts if h.id == view.get("host")), None)
            if host is None:
                return pages.no_hosts()
            working = self._in_progress([host])
            kind = view.get("kind", "")
            return pages.host_updates(host, self._state(host), kind, working, self._scores())
        tags = _tags(view.get("tags", ""))
        if tags:
            hosts = [h for h in hosts if tags & _tags(",".join(h.tags))]
        if not hosts:
            return pages.no_hosts(", ".join(sorted(tags)))
        known = [(h, self._state(h)) for h in hosts]
        if panel_id == "pending":
            busy = {h.id: self._working[h.id] for h in hosts if h.id in self._working}
            stops = {
                h.id: (await self.ctx.impact(h)).summary
                for h, s in known
                if s and s.reboot_required
            }
            return pages.overview(known, view, busy, names, stops)
        if panel_id in _RING_OF:
            return pages.ring(known, _RING_OF[panel_id])
        return pages.updates(known, view, self._in_progress(hosts), self._scores())

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        hosts = await self._hosts()
        at = params.get("host", pages.ALL)
        if at != pages.ALL:
            hosts = [h for h in hosts if h.id == at]
        if not hosts:
            return ActionResult(
                ok=False,
                message="No such host. Choose this plugin on a host, or add its tag.",
            )
        if panel_id == "host" and at == pages.ALL:
            return ActionResult(ok=False, message="This works on one host at a time.")
        spec = self.manifest.action(action)
        assert spec is not None  # core only passes on what a panel declares
        given = dict(params)
        if panel_id == "updates" and "selected" in given:
            return await self._apply_selected(hosts, given)
        if "selected" in given:
            given["packages"] = ", ".join(given["selected"].splitlines())
        inputs = _inputs(spec, given)
        try:
            if "packages" in given and not update_ids(given["packages"]):
                raise ValueError("Choose at least one update.")  # and not all of them
            job = await self.ctx.start_job(action, hosts, inputs)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        where = hosts[0].name if len(hosts) == 1 else f"{len(hosts)} hosts"
        return ActionResult(message=f"{spec.name}: started on {where}.", job_id=job)

    async def _apply_selected(self, hosts: list[Host], given: dict[str, str]) -> ActionResult:
        """Updates chosen for each host by itself. Hosts with the same choice share a job."""
        spec = self.manifest.action("apply")
        assert spec is not None
        names = pages.labels(hosts)
        chosen: dict[str, list[str]] = {}  # host id -> updates
        try:
            for key in filter(None, given["selected"].splitlines()):
                update, _, label = key.partition(pages.ON)
                if label not in names:
                    raise ValueError(f"No such host: {label[:100]}. Reload the page.")
                chosen.setdefault(names[label].id, []).extend(update_ids(update))
            groups: dict[tuple[str, ...], list[Host]] = {}
            for h in hosts:
                if found := chosen.get(h.id):
                    groups.setdefault(tuple(sorted(set(found))), []).append(h)
            if not groups:
                raise ValueError("Choose at least one update.")
            jobs = [
                await self.ctx.start_job(
                    "apply", group, _inputs(spec, {**given, "packages": ", ".join(found)})
                )
                for found, group in groups.items()
            ]
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        count = sum(map(len, groups.values()))
        where = next(iter(groups.values()))[0].name if count == 1 else f"{count} hosts"
        if len(jobs) == 1:
            return ActionResult(message=f"{spec.name}: started on {where}.", job_id=jobs[0])
        return ActionResult(message=f"{spec.name}: started {len(jobs)} jobs on {where}.")


def _names(update: PendingUpdate) -> set[str]:
    """What a user may call an update: its KB articles, and its id."""
    return {update.package, str(update.metadata.get("id", "")), *update.metadata.get("kb", [])}


def _inputs(spec: ActionSpec, given: dict[str, str]) -> dict[str, Any]:
    """The values for an action, from the text that a panel sends."""
    return {
        f.name: given[f.name] == "true" if f.type is FieldType.BOOL else given[f.name]
        for f in spec.inputs
        if f.name in given
    }


PLUGIN = MsftWuPlugin
