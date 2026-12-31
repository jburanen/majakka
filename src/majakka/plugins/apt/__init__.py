"""Packages on Debian, Ubuntu and derivatives (also Proxmox VE) with apt, over SSH.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. It is
also the reference implementation of the PatchProvider capability.

It only runs the distribution's own tools, see state.py for how it reads a host. Changes
need sudo. What was read is kept in the plugin's cache.
"""

from __future__ import annotations

import asyncio
import shlex
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from majakka.core.models import Host, PatchOptions, PatchResult, PendingUpdate
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    DataPoint,
    FieldType,
    InputField,
    PageSpec,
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
from .install import Installation, Installer, parse_plan
from .state import (
    LOCALE,
    MAX_CHANGELOGS,
    READ_COMMAND,
    HostState,
    changelog_command,
    package_names,
    parse,
    parse_changelogs,
    quoted,
    removals,
    summary,
)
from .upgrade import MODES as UPGRADES
from .upgrade import Previews, reason

# Waits for another apt that is busy. Keeps configuration files that were changed, as
# nobody is there to answer dpkg's question.
_APT = (
    f"{LOCALE} DEBIAN_FRONTEND=noninteractive apt-get -y -o DPkg::Lock::Timeout=300 "
    "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"
)
_CHANGE_TIMEOUT = 3600
_MAX_OUTPUT = 20_000
_ASK_TIMEOUT = 25  # to simulate a removal while the user waits: core stops after 30
MODES = {
    "full": "All, also if packages must be removed (full-upgrade)",
    "upgrade": "All that need no removals (upgrade)",
    "security": "Only security updates",
}


def _packages(label: str, *, required: bool, help: str) -> InputField:
    return InputField(
        name="packages",
        label=label,
        placeholder="openssl, curl",
        required=required,
        help=help,
        max_length=20_000,
    )


def _switch(name: str, label: str) -> InputField:
    return InputField(name=name, label=label, type=FieldType.BOOL, default=False)


_DRY_RUN = _switch("dry_run", "Only simulate")
_PURGE = _switch("purge", "Also remove configuration files (purge)")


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
        timeout_seconds=7200 if inputs else 1200,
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


_TABLE_WIDTH = 10.5  # as wide as the four rings above
# What the rings filter the tables by. Each panel: the id, and the name in its view.
_RING_OF = {"types": "severity", "sizes": "size", "hosts": "on", "systems": "os"}
RINGS = list(_RING_OF.values())
HOST_RINGS = ["size", pages.FIXES]  # the same, on the page of a host
TABLES = [*RINGS, pages.CVES]  # the tables follow the CVE columns of the hosts too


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


def _host_ring(id: str, title: str, description: str) -> PanelSpec:
    """On the page of a host. A click filters the packages there."""
    return PanelSpec(
        id=id,
        title=title,
        description=description,
        min_width=260,
        width=3,
        height=2.5,
        refresh_seconds=30,
        shares=HOST_RINGS,
        per_host=True,
        kind="ring",
    )


def _tags(text: str) -> set[str]:
    return {t.strip().casefold() for t in text.split(",")} - {""}


class AptPlugin(Plugin):
    manifest = PluginManifest(
        id="apt",
        short_name="apt",
        long_name="Apt Packages",
        icon='<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9"/>',
        version="0.3.35",
        author="Majakka contributors",
        capabilities=[Capability.PATCHING],
        homepage="https://wiki.debian.org/Apt",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/apt",
        description="Find, install, update and remove packages with apt over SSH.",
        tier=PluginTier.CORE,
        api_version="9.11",
        uses_hosts=True,
        default_tag="apt",
        refresh=RefreshSpec(action="list"),  # no apt-get update: that is up to the user
        sidebar=True,
        enriches=[p for p in DataPoint if p is not DataPoint.BACKUPS],
        group_help={"CVE scores": "How serious the security holes are that updates close."},
        settings=[
            InputField(
                name="cves",
                category="Updates",
                group="CVE scores",
                label="Look up the CVEs that updates resolve",
                type=FieldType.BOOL,
                default=True,
                help="Hosts get the changelogs of their updates from their distribution. Majakka "
                "asks cve.org and nvd.nist.gov for the scores, and only sends them the numbers of "
                "the CVEs.",
            )
        ],
        actions=[
            _action(
                "check",
                "Check for apt updates",
                "Refresh the package lists, and read the pending updates and installed packages.",
            ),
            _action(
                "list",
                "Read the state of apt packages",
                "Read the installed packages and pending updates, without refreshing the lists.",
            ),
            _action(
                "apply",
                "Install apt updates",
                "Install all pending updates, or only some.",
                InputField(
                    name="mode",
                    label="Which updates",
                    type=FieldType.SELECT,
                    choices=MODES,
                    default="full",
                ),
                _packages(
                    "Only these packages",
                    required=False,
                    help="Separated by commas. Leave empty for all.",
                ),
                _DRY_RUN,
                _switch("allow_reboot", "Restart the host if an update needs it"),
            ),
            _action(
                "install",
                "Install apt packages",
                "Install packages, and the packages that they need.",
                _packages("Packages", required=True, help="Separated by commas."),
                _switch("allow_removals", "Remove packages that are in conflict with them"),
                _DRY_RUN,
            ),
            _action(
                "remove",
                "Remove apt packages",
                "Remove packages. Stops if other packages need them, unless you allow it.",
                _packages("Packages", required=True, help="Separated by commas."),
                _switch("dependents", "Also remove the packages that need them"),
                _PURGE,
                _DRY_RUN,
            ),
            _action(
                "autoremove",
                "Remove unneeded apt packages",
                "Remove packages that were installed for others, and that nothing needs any more.",
                _PURGE,
                _DRY_RUN,
            ),
            ActionSpec(
                short_name="search",
                name="Search for apt packages",
                uses_hosts=True,
                reads_only=True,
            ),
            ActionSpec(
                short_name="plan",
                name="See what apt would install",
                uses_hosts=True,
                reads_only=True,
            ),
            ActionSpec(short_name="cancel", name="Cancel before anything is installed"),
            ActionSpec(
                short_name="preview",
                name="See what an apt upgrade would do",
                uses_hosts=True,
                reads_only=True,
            ),
        ],
        pages=[
            PageSpec(id="install", title="Install packages"),
            PageSpec(id="upgrade", title="Upgrade", about="host"),
        ],
        panels=[
            _overview(
                "types",
                "Security",
                "A ring of the updates that are labeled as security or resolve a CVE, by the CVSS "
                "score of the worst one.",
                shares=RINGS,
                kind="ring",
            ),
            _overview(
                "sizes",
                "Updates by Type",
                "A ring of all pending updates, by how much the version changes.",
                shares=RINGS,
                kind="ring",
            ),
            _overview(
                "hosts",
                "Updates by Host",
                "A ring of all pending updates, by the host that needs them.",
                shares=RINGS,
                kind="ring",
            ),
            _overview(
                "systems",
                "Updates by OS",
                "A ring of all pending updates, by operating system and version.",
                width=3,
                shares=RINGS,
                kind="ring",
            ),
            _overview(
                "pending",
                "By Host",
                "A table of the hosts and their updates. Select hosts to install packages on "
                "them. The rings on the same page filter it.",
                min_width=480,
                width=_TABLE_WIDTH,
                height=2.5,
                fit="height",  # on the page: tall enough for its rows, without a scroll bar
                shares=TABLES,
                actions=["check", "search", "preview"],
                kind="table",
            ),
            _panel(
                "updates",
                "By Package",
                "Every update of every host, to install one by one or together. The rings on the "
                "same page filter it.",
                6.5,
                *("apply", "autoremove"),
                width=_TABLE_WIDTH,
                shares=TABLES,
                kind="table",
            ),
            _panel(
                "install",
                "Packages to install",
                "What was found on the chosen hosts, and what would be installed.",
                14,
                *("search", "plan", "install", "cancel"),
                page="install",
            ),
            _panel(
                "upgrade",
                "What would change",
                "What apt upgrade or full-upgrade would do on one host, to confirm or cancel.",
                10,
                *("preview", "apply", "cancel"),
                page="upgrade",
            ),
            _host_ring(
                "host_types",
                "Updates by Type",
                "A ring of the pending updates of one host, by how much the version changes.",
            ),
            _host_ring(
                "host_fixable",
                "Fixable by Severity",
                "A ring of the CVEs that the pending updates of one host resolve, by CVSS score.",
            ),
            _panel(
                "host",
                "Packages",
                "The packages on one host, and their updates.",
                14,
                *("check", "apply", "remove"),
                per_host=True,
                shares=HOST_RINGS,
                kind="table",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, HostState] = {}  # by host id; a copy of the cache
        self._locks: dict[str, asyncio.Lock] = {}  # by host id: one at a time
        self._working: dict[str, str] = {}  # host id -> what is going on
        self._installer = Installer(lambda host: self.ctx.transports.open(host), ctx.logger)
        self._previews = Previews(self._simulate, ctx.logger)
        self._cves = Cves(ctx, self._with_cves, self._enrich_all)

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
        self._installer.close()
        self._previews.close()
        await self._cves.close()

    # ------------------------------------------------------------------ hosts
    async def supports(self, host: Host) -> bool:
        family = str(host.facts.get("os_family", "")).lower()
        if family:
            return family in {"debian", "ubuntu", "proxmox"}
        # Not known until fact-gathering lands (see roadmap): the user chose this host.
        return host.connection.transport == "ssh"

    def _with_cves(self) -> bool:
        return self.ctx.settings().get("cves") is not False

    async def _hosts(self) -> list[Host]:
        found = [h for h in self.ctx.hosts() if await self.supports(h)]
        return sorted(found, key=lambda h: h.name.lower())

    def _state(self, host: Host) -> HostState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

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

    async def _read(self, t: Any, host: Host, *, checked: bool = False) -> HostState:
        result = await t.run(READ_COMMAND, timeout=300)
        if not result.ok:
            raise RuntimeError(f"Cannot read the packages: {result.stderr.strip()[:500]}")
        old, now = self._state(host), datetime.now(UTC)
        checked_at = now if checked else old.checked_at if old else None
        state = parse(result.stdout, host.connection.address, now, checked_at)
        await self._changelogs(t, state, old)
        self._states[host.id] = state
        try:
            await self.ctx.cache.set(host.id, state.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("apt.not_cached", host=host.id, error=str(exc))
        self._cves.look(host, self._states.values)
        await self._enrich(host, state)
        return state

    async def _changelogs(self, t: Any, state: HostState, old: HostState | None) -> None:
        """Where the changelog of each update is: from before if it is the same update, or else
        from apt. Without them, the versions are not links."""
        known = {
            (u.package, u.available_version): u.metadata["changelog"]
            for u in (old.updates if old else [])
            if u.metadata.get("changelog")
        }
        missing = []
        for u in state.updates:
            if found := known.get((u.package, u.available_version)):
                u.metadata["changelog"] = found
            else:
                missing.append(u)
        if not missing:
            return
        try:
            names = [u.package for u in missing[:MAX_CHANGELOGS]]
            result = await t.run(changelog_command(names), timeout=120)
            found = parse_changelogs(result.stdout)
        except Exception as exc:  # noqa: BLE001 - only links are missing
            self.ctx.logger.info("apt.changelogs_unknown", error=repr(exc))
            return
        for u in missing:
            if address := found.get(u.package):
                u.metadata["changelog"] = address

    async def _simulate(
        self, host: Host, command: str, doing: str = "simulating an upgrade"
    ) -> tuple[bool, str, str]:
        """For a preview of an upgrade, or the question before a removal."""
        async with self._connect(host, doing) as t:
            res = await self._apt(t, command, dry_run=True)
        return res.ok, res.stdout, res.stderr

    async def _enrich(self, host: Host, state: HostState) -> None:
        cves = self._cves if self._with_cves() else None
        await self.ctx.enrich(host, pages.data_points(state, cves))

    async def _enrich_all(self) -> None:
        """After more is known about CVEs."""
        for host in await self._hosts():
            if state := self._state(host):
                await self._enrich(host, state)

    async def _read_after(self, t: Any, host: Host) -> HostState | None:
        """After a change. The result of the change counts, also if this fails."""
        try:
            return await self._read(t, host)
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("apt.read_failed", host=host.id, error=repr(exc))
            self._states.pop(host.id, None)  # out of date now
            await self.ctx.cache.delete(host.id)
            return None

    # ------------------------------------------------------------------ updates
    async def _check(self, host: Host) -> tuple[HostState, str]:
        async with self._connect(host, "checking for updates") as t:
            refresh = await t.run(f"{_APT} update -qq", sudo=True, timeout=600)
            if not refresh.ok:
                raise RuntimeError(f"apt-get update failed: {refresh.stderr.strip()[:500]}")
            # A source that does not answer is only a warning to apt.
            return await self._read(t, host, checked=True), refresh.stderr.strip()

    async def check(self, host: Host) -> list[PendingUpdate]:
        return (await self._check(host))[0].updates

    async def apply(self, host: Host, options: PatchOptions) -> PatchResult:
        return await self._upgrade(host, options, "security" if options.security_only else "full")

    async def _upgrade(self, host: Host, options: PatchOptions, mode: str) -> PatchResult:
        try:
            wanted = package_names(" ".join(options.packages or []))
            if options.packages is not None and not wanted:
                raise ValueError("No packages given.")
        except ValueError as exc:
            return PatchResult(host_id=host.id, success=False, error=str(exc))
        if mode == "upgrade" and not wanted and pages.is_proxmox(host):
            mode = "full"  # never "apt upgrade" on Proxmox VE
        async with self._connect(host, "installing updates") as t:
            before = await self._read(t, host)
            if wanted or mode == "security":
                updates = before.security if mode == "security" else before.updates
                names = [u.package for u in updates if not wanted or u.package in wanted]
                if not names:
                    return PatchResult(
                        host_id=host.id,
                        success=True,
                        reboot_required=before.reboot_required,
                        output="There are no such updates on this host.",
                    )
                command = f"install --only-upgrade --no-remove -- {quoted(names)}"
            else:
                # Like "apt upgrade": without --with-new-pkgs, kernels are kept back.
                command = "dist-upgrade" if mode == "full" else "upgrade --with-new-pkgs"
            res = await self._apt(t, command, options.dry_run)
            after = before if options.dry_run else await self._read_after(t, host)
            reboot = after is not None and after.reboot_required
            rebooted = False
            wanted_reboot = reboot and options.allow_reboot and not options.dry_run and res.ok
            held = wanted_reboot and not self.ctx.may_reboot(host)
            if wanted_reboot and not held:
                restart = await t.run("shutdown -r +1 'majakka: patch reboot'", sudo=True)
                rebooted = restart.ok
        old, new = before.versions(), after.versions() if after else {}
        return PatchResult(
            host_id=host.id,
            success=res.ok,
            applied=[u for u in before.updates if new and new.get(u.package) != old.get(u.package)],
            reboot_required=reboot,
            rebooted=rebooted,
            reboot_held=held,
            output=res.stdout[-_MAX_OUTPUT:],
            error=None if res.ok else res.stderr.strip()[-4000:] or "apt-get failed.",
        )

    # ------------------------------------------------------------------ packages
    @staticmethod
    async def _apt(t: Any, command: str, dry_run: bool) -> Any:
        simulate = "--simulate " if dry_run else ""
        return await t.run(f"{_APT} {simulate}{command}", sudo=True, timeout=_CHANGE_TIMEOUT)

    async def _change(self, t: Any, host: Host, command: str, dry_run: bool) -> ActionResult:
        res = await self._apt(t, command, dry_run)
        if not dry_run:
            await self._read_after(t, host)
        output = _output(res)
        if not res.ok:
            return ActionResult(ok=False, message="apt-get failed. See the output.", output=output)
        done = summary(res.stdout) or "Done."
        return ActionResult(message=f"Only simulated: {done}" if dry_run else done, output=output)

    async def _install(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        names = package_names(inputs["packages"])
        bare = {n: n.partition(":")[0] for n in names}  # without an architecture
        async with self._connect(host, "installing packages") as t:
            # apt takes a name that it does not know for a pattern, and installs what matches.
            exact = " ".join(f"-e {shlex.quote(b)}" for b in bare.values())
            found = await t.run(f"{LOCALE} apt-cache pkgnames | grep -Fx {exact}")
            known = set(found.stdout.split())
            if unknown := [n for n in names if bare[n] not in known]:
                return ActionResult(
                    ok=False,
                    message=f"Unknown packages: {', '.join(unknown)}. Check the names, or check "
                    "for updates to refresh the package lists.",
                )
            keep = "" if inputs.get("allow_removals") else "--no-remove "
            command = f"install {keep}-- {quoted(names)}"
            return await self._change(t, host, command, bool(inputs.get("dry_run")))

    async def _remove(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        names = package_names(inputs["packages"])
        command = _removal(names, bool(inputs.get("purge")))
        async with self._connect(host, "removing packages") as t:
            installed = (await self._read(t, host)).versions()
            if missing := [n for n in names if n not in installed]:
                return ActionResult(ok=False, message=f"Not installed: {', '.join(missing)}.")
            plan = await self._apt(t, command, dry_run=True)
            others = [n for n in removals(plan.stdout) if n not in names]
            if not plan.ok:
                problem = "apt-get refuses to remove this. See the output."
                return ActionResult(ok=False, message=problem, output=_output(plan))
            if inputs.get("dry_run"):
                also = f" Other packages that would go: {', '.join(others)}." if others else ""
                message = f"Only simulated: {summary(plan.stdout)}{also}"
                return ActionResult(message=message, output=_output(plan))
            if others and not inputs.get("dependents"):
                return ActionResult(
                    ok=False,
                    message="Nothing was removed, because these packages would go too: "
                    f"{', '.join(others)}. Remove with dependents if you want that.",
                    output=_output(plan),
                )
            return await self._change(t, host, command, dry_run=False)

    async def _ask_removal(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        """Simulates a removal on the page of a host, and asks whether to do what came out."""

        def refuse(message: str) -> ActionResult:
            return ActionResult(ok=False, message=message, changed=False)

        if doing := self._working.get(host.id):
            return refuse(f"{host.name} is busy ({doing}). Try again when that is done.")
        names, purge = package_names(inputs["packages"]), bool(inputs.get("purge"))
        try:
            async with asyncio.timeout(_ASK_TIMEOUT):
                ok, stdout, stderr = await self._simulate(
                    host, _removal(names, purge), "simulating a removal"
                )
        except TimeoutError:
            return refuse(f"{host.name} took too long to simulate this. Nothing was removed.")
        if not ok:
            return refuse(f"apt-get refuses to remove this: {reason(stdout, stderr)}")
        gone = removals(stdout)
        if missing := [n for n in names if n not in gone]:
            return refuse(f"Not installed: {', '.join(missing)}. Check for updates to reload.")
        others = [n for n in gone if n not in names]
        if others and not inputs.get("dependents"):
            return refuse(
                "Nothing was removed, because these packages would go too: "
                f"{', '.join(others)}. Remove with dependents if you want that."
            )
        plan = parse_plan(stdout)
        question = pages.removal(host, self._state(host), names, others, plan, purge)
        return ActionResult(message="", ask=question)

    async def _autoremove(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        command = f"{'--purge ' if inputs.get('purge') else ''}autoremove"
        async with self._connect(host, "removing unneeded packages") as t:
            return await self._change(t, host, command, bool(inputs.get("dry_run")))

    # ------------------------------------------------------------------ jobs and workflows
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # all actions use hosts
        if not await self.supports(host):
            return ActionResult(ok=False, message="This host does not use apt over SSH.")
        run = {
            "check": self._run_check,
            "list": self._run_list,
            "apply": self._run_apply,
            "install": self._install,
            "remove": self._remove,
            "autoremove": self._autoremove,
        }[action]
        return await run(host, inputs)

    async def _run_check(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        state, warnings = await self._check(host)
        lines = [f"{u.package} {u.current_version} -> {u.available_version}" for u in state.updates]
        total, security = len(state.updates), len(state.security)
        return ActionResult(
            message=f"{total} update(s) available, {security} for security.",
            output="\n".join([*lines, warnings]).strip(),
        )

    async def _run_list(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        async with self._connect(host, "reading packages") as t:
            state = await self._read(t, host)
        installed, total = len(state.packages), len(state.updates)
        message = f"{installed} package(s) installed, {total} update(s) available."
        return ActionResult(message=message)

    async def _run_apply(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        options = PatchOptions(
            packages=package_names(inputs.get("packages", "")) or None,
            dry_run=bool(inputs.get("dry_run")),
            allow_reboot=bool(inputs.get("allow_reboot")),
        )
        result = await self._upgrade(host, options, inputs.get("mode", "full"))
        if not result.success:
            return ActionResult(
                ok=False, message=result.error or "apt-get failed.", output=result.output
            )
        message = summary(result.output) or result.output or "Done."
        if options.dry_run:
            message = f"Only simulated: {message}"
        elif result.reboot_required:
            message += " Restarting." if result.rebooted else " A restart is required."
            if result.reboot_held:
                message += " It was not done: outside the maintenance window of the host."
        return ActionResult(message=message, output=result.output, restarted=result.rebooted)

    # ------------------------------------------------------------------ panels
    def _in_progress(self, hosts: Iterable[Host]) -> list[Text]:
        now = [f"{h.name} ({self._working[h.id]})" for h in hosts if h.id in self._working]
        return [Text(text=f"In progress: {', '.join(now)}.")] if now else []

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        if panel_id == "install":
            found = self._installer.get(view.get("id", ""))
            return pages.installation(found) if found else pages.gone()
        if panel_id == "upgrade":
            preview = self._previews.get(view.get("host", ""), view.get("mode", ""))
            if preview is None:
                return pages.upgrade_gone()
            return pages.upgrade_preview(preview, self._in_progress([preview.host]))
        cves = self._cves if self._with_cves() else None
        hosts = await self._hosts()
        names = pages.labels(hosts)
        if panel_id in ("host", "host_types", "host_fixable"):
            host = next((h for h in hosts if h.id == view.get("host")), None)
            if host is None:
                return pages.no_hosts()
            state = self._state(host)
            if panel_id == "host_types":
                return pages.ring([(host, state)], "size", cves)
            if panel_id == "host_fixable":
                return pages.fixable(state, cves)
            return pages.packages(host, state, view, self._in_progress([host]), cves)
        tags = _tags(view.get("tags", ""))
        if tags:
            hosts = [h for h in hosts if tags & _tags(",".join(h.tags))]
        if not hosts:
            return pages.no_hosts(", ".join(sorted(tags)))
        if panel_id == "pending" or panel_id in _RING_OF:
            states = [(h, self._state(h)) for h in hosts]
            if panel_id == "pending":
                busy = {h.id: self._working[h.id] for h in hosts if h.id in self._working}
                stops = {
                    h.id: (await self.ctx.impact(h)).summary
                    for h, s in states
                    if s and s.reboot_required
                }
                return pages.overview(states, view, busy, names, cves, stops)
            return pages.ring(states, _RING_OF[panel_id], cves)
        known = [(h, self._state(h)) for h in hosts]
        return pages.updates(known, view, self._in_progress(hosts), cves)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        if panel_id == "install":
            return await self._continue(action, params)
        hosts = await self._hosts()
        if action == "preview" or panel_id == "upgrade":
            return await self._upgrade_step(hosts, action, params)
        if action == "search":
            return self._find(hosts, params)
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
            if "packages" in given and not package_names(given["packages"]):
                raise ValueError("Choose at least one package.")  # and not all of them
            if action == "remove" and given.get("confirmed") != "true":
                return await self._ask_removal(hosts[0], inputs)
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
        chosen: dict[str, list[str]] = {}  # host id -> packages
        try:
            for key in filter(None, given["selected"].splitlines()):
                package, _, label = key.partition(pages.ON)
                if label not in names:
                    raise ValueError(f"No such host: {label[:100]}. Reload the page.")
                chosen.setdefault(names[label].id, []).extend(package_names(package))
            groups: dict[tuple[str, ...], list[Host]] = {}
            for h in hosts:
                if packages := chosen.get(h.id):
                    groups.setdefault(tuple(sorted(set(packages))), []).append(h)
            if not groups:
                raise ValueError("Choose at least one package.")
            jobs = [
                await self.ctx.start_job(
                    "apply", group, _inputs(spec, {**given, "packages": ", ".join(packages)})
                )
                for packages, group in groups.items()
            ]
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        count = sum(map(len, groups.values()))
        where = next(iter(groups.values()))[0].name if count == 1 else f"{count} hosts"
        if len(jobs) == 1:
            return ActionResult(message=f"{spec.name}: started on {where}.", job_id=jobs[0])
        return ActionResult(message=f"{spec.name}: started {len(jobs)} jobs on {where}.")

    # ------------------------------------------------------------------ upgrades, see upgrade.py
    async def _upgrade_step(
        self, hosts: list[Host], action: str, params: dict[str, str]
    ) -> ActionResult:
        """A preview in By Host, and the buttons on its page."""
        host = next((h for h in hosts if h.id == params.get("host")), None)
        mode = params.get("mode", "")
        if host is None or mode not in UPGRADES:
            return ActionResult(ok=False, message="No such host or upgrade. Reload the page.")
        page = f"/plugins/apt/pages/upgrade?{urlencode({'host': host.id, 'mode': mode})}"
        if mode == "upgrade" and pages.is_proxmox(host):
            return ActionResult(ok=False, message="Proxmox VE hosts always use full-upgrade.")
        if action == "preview":
            self._previews.start(host, mode)
            return ActionResult(message="", href=page)
        if action == "cancel":
            return ActionResult(
                message="Cancelled. Nothing has changed.", changed=False, href="/plugins/apt"
            )
        preview = self._previews.get(host.id, mode)
        if preview is None or preview.step != "ready" or preview.nothing:
            return ActionResult(ok=False, message="Simulate it again first.")
        preview.step = "started"  # at once: a second press must not start it again
        try:
            job = await self.ctx.start_job("apply", [host], {"mode": mode})
        except BaseException:
            preview.step = "ready"
            raise
        preview.job = job
        name = f"{UPGRADES[mode]} on {host.name}"
        return ActionResult(message=f"{name}: started.", job_id=job, href=f"/jobs/{job}")

    # ------------------------------------------------------------------ installing, see install.py
    def _find(self, hosts: list[Host], params: dict[str, str]) -> ActionResult:
        """Search on the hosts selected in By Host, and go to the page for the rest."""
        names = pages.labels(hosts)
        selected = list(dict.fromkeys(filter(None, params.get("selected", "").splitlines())))
        if not selected:
            return ActionResult(ok=False, message="Choose at least one host.")
        if unknown := [n for n in selected if n not in names]:
            problem = f"No such host: {unknown[0][:100]}. Reload the page."
            return ActionResult(ok=False, message=problem)
        try:
            new = self._installer.start([names[n] for n in selected], params.get("query", ""))
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        return ActionResult(message="", href=f"/plugins/apt/pages/install?id={new.id}")

    async def _continue(self, action: str, params: dict[str, str]) -> ActionResult:
        """A button on the page for installing. Each is about one group of hosts."""
        found = self._installer.get(params.get("id", ""))
        if found is None:
            return ActionResult(ok=False, message="This installation is gone. Start again.")
        group = params.get("group", "")
        try:
            if action == "search":
                self._installer.search_again(found, group, params.get(f"query{group}", ""))
                return ActionResult(message="Searching.")
            if action == "plan":
                names = list(filter(None, params.get("selected", "").splitlines()))
                self._installer.choose(found, group, names)
                return ActionResult(message="Finding out what is needed.")
            if action == "cancel":
                self._installer.cancel(found, group)
                return ActionResult(message="Cancelled.", changed=False, href=self._after(found))
            return await self._install_group(found, group)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

    async def _install_group(self, found: Installation, id: str) -> ActionResult:
        group = found.group(id, "ready")
        if not group.plan.changes:
            raise ValueError("There is nothing to install here.")
        group.step = "started"  # at once: a second press must not start it again
        try:
            inputs = {"packages": ", ".join(group.packages)}
            group.job = await self.ctx.start_job("install", group.hosts, inputs)
        except BaseException:
            group.step = "ready"
            raise
        where = group.hosts[0].name if len(group.hosts) == 1 else f"{len(group.hosts)} hosts"
        message = f"Install apt packages: started on {where}."
        return ActionResult(message=message, job_id=group.job, href=self._after(found))

    @staticmethod
    def _after(found: Installation) -> str | None:
        """Where to go once nothing is left to decide: to what was started."""
        if found.open:
            return None
        jobs = [g.job for g in found.groups]
        return f"/jobs/{jobs[0]}" if len(jobs) == 1 else "/jobs" if jobs else "/plugins/apt"


def _inputs(spec: ActionSpec, given: dict[str, str]) -> dict[str, Any]:
    """The values for an action, from the text that a panel sends."""
    return {
        f.name: given[f.name] == "true" if f.type is FieldType.BOOL else given[f.name]
        for f in spec.inputs
        if f.name in given
    }


def _removal(names: list[str], purge: bool) -> str:
    return f"{'purge' if purge else 'remove'} -- {quoted(names)}"


def _output(result: Any) -> str:
    return f"{result.stdout}\n{result.stderr}".strip()[-_MAX_OUTPUT:]


PLUGIN = AptPlugin
