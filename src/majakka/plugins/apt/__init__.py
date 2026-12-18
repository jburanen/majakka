"""APT patch provider (Debian/Ubuntu and derivatives, incl. Proxmox VE hosts) over SSH.

Reference implementation of the PatchProvider capability. Uses only the
distribution's own tooling: ``apt-get`` and ``apt list --upgradable``.

Requires the SSH user to have passwordless sudo for apt-get (see docs/plugins.md).
"""

from __future__ import annotations

import re

from majakka.core.models import (
    PatchOptions,
    PatchResult,
    PendingUpdate,
    Target,
    UpdateSeverity,
)
from majakka.core.plugins import Plugin, PluginManifest, PluginTier

_UPGRADABLE = re.compile(
    r"^(?P<pkg>[^/\s]+)/(?P<suite>\S+)\s+(?P<new>\S+)\s+\S+\s+\[upgradable from: (?P<old>[^\]]+)\]"
)
_SAFE_PKG = re.compile(r"^[a-z0-9][a-z0-9+.\-]+$")
_ENV = "DEBIAN_FRONTEND=noninteractive"


class AptPlugin(Plugin):
    manifest = PluginManifest(
        id="apt",
        name="APT (Debian/Ubuntu)",
        version="0.1.0",
        description="Check and apply package updates with apt over SSH.",
        tier=PluginTier.MODULAR,
    )

    async def supports(self, target: Target) -> bool:
        family = str(target.facts.get("os_family", "")).lower()
        if family:
            return family in {"debian", "ubuntu", "proxmox"}
        # Fall back to explicit tag until fact-gathering lands (see roadmap).
        return "apt" in target.tags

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
        return updates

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
        return PatchResult(
            target_id=target.id,
            success=res.ok,
            reboot_required=reboot,
            rebooted=rebooted,
            output=res.stdout[-20000:],
            error=None if res.ok else res.stderr.strip()[-4000:],
        )


PLUGIN = AptPlugin
