"""APT patch provider (Debian/Ubuntu and derivatives, incl. Proxmox VE hosts) over SSH.

Reference implementation of the PatchProvider capability. Uses only the
distribution's own tooling: ``apt-get`` and ``apt list --upgradable``.

Requires the SSH user to have passwordless sudo for apt-get (see docs/plugins.md).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from majakka.core.models import (
    Host,
    PatchOptions,
    PatchResult,
    PendingUpdate,
    UpdateSeverity,
)
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Chart,
    FieldType,
    InputField,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    Series,
    Stat,
    Stats,
    Table,
    Text,
)

_UPGRADABLE = re.compile(
    r"^(?P<pkg>[^/\s]+)/(?P<suite>\S+)\s+(?P<new>\S+)\s+\S+\s+\[upgradable from: (?P<old>[^\]]+)\]"
)
_SAFE_PKG = re.compile(r"^[a-z0-9][a-z0-9+.\-]+$")
_ENV = "DEBIAN_FRONTEND=noninteractive"


class AptPlugin(Plugin):
    manifest = PluginManifest(
        id="apt",
        short_name="apt",
        long_name="APT (Debian/Ubuntu)",
        version="0.1.3",
        description="Check and apply package updates with apt over SSH.",
        tier=PluginTier.MODULAR,
        uses_hosts=True,
        default_tag="apt",
        sidebar=True,
        actions=[
            ActionSpec(
                short_name="check",
                name="Check for apt updates",
                description="Refresh the package lists and count the pending updates.",
                uses_hosts=True,
                workflow=True,
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="apply",
                name="Install apt updates",
                description="Install all pending updates, or only some packages.",
                uses_hosts=True,
                workflow=True,
                timeout_seconds=7200,
                inputs=[
                    InputField(
                        name="packages",
                        label="Only these packages",
                        placeholder="openssl, curl",
                        help="Separated by commas. Leave empty for all.",
                    ),
                    InputField(
                        name="dry_run",
                        label="Only simulate",
                        type=FieldType.BOOL,
                        default=False,
                    ),
                    InputField(
                        name="allow_reboot",
                        label="Restart the host if an update needs it",
                        type=FieldType.BOOL,
                        default=False,
                    ),
                ],
            ),
        ],
        panels=[
            PanelSpec(
                id="pending",
                title="Pending apt updates",
                description="Updates found by the latest check of each host.",
                min_width=320,
                width=6,
                height=6,
                refresh_seconds=30,
            )
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        # Latest check per host name. In memory only: the jobs keep the history.
        self._checked: dict[str, tuple[datetime, list[PendingUpdate]]] = {}

    async def supports(self, host: Host) -> bool:
        family = str(host.facts.get("os_family", "")).lower()
        if family:
            return family in {"debian", "ubuntu", "proxmox"}
        # Not known until fact-gathering lands (see roadmap): the user chose this host.
        return host.connection.transport == "ssh"

    async def check(self, host: Host) -> list[PendingUpdate]:
        async with await self.ctx.transports.open(host) as t:
            refresh = await t.run(f"{_ENV} apt-get update -qq", sudo=True, timeout=600)
            if not refresh.ok:
                raise RuntimeError(f"apt-get update failed: {refresh.stderr.strip()[:500]}")
            res = await t.run("apt list --upgradable 2>/dev/null")
        updates = []
        for line in res.stdout.splitlines():
            m = _UPGRADABLE.match(line)
            if not m:
                continue
            updates.append(
                PendingUpdate(
                    package=m["pkg"],
                    current_version=m["old"],
                    available_version=m["new"],
                    severity=(
                        UpdateSeverity.SECURITY
                        if "security" in m["suite"]
                        else UpdateSeverity.UNKNOWN
                    ),
                    metadata={"suite": m["suite"]},
                )
            )
        self._checked[host.name] = (datetime.now(UTC), updates)
        return updates

    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # both actions use hosts
        if action == "check":
            updates = await self.check(host)
            security = sum(u.severity is UpdateSeverity.SECURITY for u in updates)
            return ActionResult(
                message=f"{len(updates)} update(s) available, {security} for security.",
                output="\n".join(
                    f"{u.package} {u.current_version} -> {u.available_version}" for u in updates
                ),
            )
        packages = [p.strip() for p in str(inputs.get("packages", "")).split(",") if p.strip()]
        result = await self.apply(
            host,
            PatchOptions(
                dry_run=inputs.get("dry_run", False),
                allow_reboot=inputs.get("allow_reboot", False),
                packages=packages or None,
            ),
        )
        if not result.success:
            return ActionResult(
                ok=False, message=result.error or "apt-get failed.", output=result.output
            )
        message = "Simulated only." if inputs.get("dry_run") else "Updates installed."
        if result.reboot_required:
            message += " Restarting." if result.rebooted else " A restart is required."
        return ActionResult(message=message, output=result.output)

    async def panel(self, panel_id: str) -> PanelContent:
        if not self._checked:
            return PanelContent(
                blocks=[Text(text="No checks since Majakka started. Run one from Hosts.")]
            )
        names = sorted(self._checked)
        total = [len(self._checked[n][1]) for n in names]
        security = [
            sum(u.severity is UpdateSeverity.SECURITY for u in self._checked[n][1]) for n in names
        ]
        other = [t - s for t, s in zip(total, security, strict=True)]
        return PanelContent(
            blocks=[
                Stats(
                    items=[
                        Stat(label="Pending updates", value=sum(total)),
                        Stat(label="Security updates", value=sum(security)),
                    ]
                ),
                Chart(
                    kind="bar",
                    title="Pending updates by host",
                    labels=names,
                    series=[
                        Series(name="Security", values=security),
                        Series(name="Other", values=other),
                    ],
                    stacked=True,
                ),
                Table(
                    columns=["Host", "Updates", "Security", "Checked"],
                    rows=[
                        [n, t, s, self._checked[n][0]]
                        for n, t, s in zip(names, total, security, strict=True)
                    ],
                ),
            ]
        )

    async def apply(self, host: Host, options: PatchOptions) -> PatchResult:
        if options.packages:
            bad = [p for p in options.packages if not _SAFE_PKG.match(p)]
            if bad:
                return PatchResult(
                    host_id=host.id, success=False, error=f"invalid package names: {bad}"
                )
            cmd = f"{_ENV} apt-get install -y --only-upgrade {' '.join(options.packages)}"
        else:
            cmd = f"{_ENV} apt-get -y -o Dpkg::Options::=--force-confold dist-upgrade"
        if options.dry_run:
            cmd += " --simulate"
        # TODO: security_only via unattended-upgrade or a security-only sources list.

        async with await self.ctx.transports.open(host) as t:
            res = await t.run(cmd, sudo=True, timeout=3600)
            reboot = (await t.run("test -f /var/run/reboot-required")).ok
            rebooted = False
            if reboot and options.allow_reboot and not options.dry_run and res.ok:
                await t.run("shutdown -r +1 'majakka: patch reboot'", sudo=True)
                rebooted = True
        if not options.dry_run:
            self._checked.pop(host.name, None)  # out of date now: check again
        return PatchResult(
            host_id=host.id,
            success=res.ok,
            reboot_required=reboot,
            rebooted=rebooted,
            output=res.stdout[-20000:],
            error=None if res.ok else res.stderr.strip()[-4000:],
        )


PLUGIN = AptPlugin
