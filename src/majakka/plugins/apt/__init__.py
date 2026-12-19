"""APT patch provider (Debian/Ubuntu and derivatives, incl. Proxmox VE hosts) over SSH.

Reference implementation of the PatchProvider capability. Uses only the
distribution's own tooling: ``apt-get`` and ``apt list --upgradable``.

Requires the SSH user to have passwordless sudo for apt-get (see docs/plugins.md).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from majakka.core.models import (
    PatchOptions,
    PatchResult,
    PendingUpdate,
    Target,
    UpdateSeverity,
)
from majakka.core.plugins import (
    Chart,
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
        name="APT (Debian/Ubuntu)",
        version="0.1.2",
        description="Check and apply package updates with apt over SSH.",
        tier=PluginTier.MODULAR,
        uses_targets=True,
        suggested_tag="apt",
        panels=[
            PanelSpec(
                id="pending",
                title="Pending apt updates",
                description="Updates found by the latest check of each target.",
                min_width=320,
                width=6,
                height=6,
                refresh_seconds=30,
            )
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        # Latest check per target name. In memory only: the jobs keep the history.
        self._checked: dict[str, tuple[datetime, list[PendingUpdate]]] = {}

    async def supports(self, target: Target) -> bool:
        family = str(target.facts.get("os_family", "")).lower()
        if family:
            return family in {"debian", "ubuntu", "proxmox"}
        # Not known until fact-gathering lands (see roadmap): the user chose this target.
        return target.connection.transport == "ssh"

    async def check(self, target: Target) -> list[PendingUpdate]:
        async with await self.ctx.transports.open(target) as t:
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
        self._checked[target.name] = (datetime.now(UTC), updates)
        return updates

    async def panel(self, panel_id: str) -> PanelContent:
        if not self._checked:
            return PanelContent(
                blocks=[Text(text="No checks since Majakka started. Run one from Targets.")]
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
                    title="Pending updates by target",
                    labels=names,
                    series=[
                        Series(name="Security", values=security),
                        Series(name="Other", values=other),
                    ],
                    stacked=True,
                ),
                Table(
                    columns=["Target", "Updates", "Security", "Checked"],
                    rows=[
                        [n, t, s, self._checked[n][0]]
                        for n, t, s in zip(names, total, security, strict=True)
                    ],
                ),
            ]
        )

    async def apply(self, target: Target, options: PatchOptions) -> PatchResult:
        if options.packages:
            bad = [p for p in options.packages if not _SAFE_PKG.match(p)]
            if bad:
                return PatchResult(
                    target_id=target.id, success=False, error=f"invalid package names: {bad}"
                )
            cmd = f"{_ENV} apt-get install -y --only-upgrade {' '.join(options.packages)}"
        else:
            cmd = f"{_ENV} apt-get -y -o Dpkg::Options::=--force-confold dist-upgrade"
        if options.dry_run:
            cmd += " --simulate"
        # TODO: security_only via unattended-upgrade or a security-only sources list.

        async with await self.ctx.transports.open(target) as t:
            res = await t.run(cmd, sudo=True, timeout=3600)
            reboot = (await t.run("test -f /var/run/reboot-required")).ok
            rebooted = False
            if reboot and options.allow_reboot and not options.dry_run and res.ok:
                await t.run("shutdown -r +1 'majakka: patch reboot'", sudo=True)
                rebooted = True
        if not options.dry_run:
            self._checked.pop(target.name, None)  # out of date now: check again
        return PatchResult(
            target_id=target.id,
            success=res.ok,
            reboot_required=reboot,
            rebooted=rebooted,
            output=res.stdout[-20000:],
            error=None if res.ok else res.stderr.strip()[-4000:],
        )


PLUGIN = AptPlugin
