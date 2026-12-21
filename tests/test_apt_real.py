"""The apt plugin with the real apt of this machine. Skipped unless MAJAKKA_TEST_APT=1.

Installs and removes packages here, as root: only run it in a throwaway container, with
``scripts/deploy-dev.sh apt``.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from majakka.core.models import Connection, Host, PatchOptions
from majakka.core.plugins import PluginContext
from majakka.core.transport.base import CommandResult
from majakka.log import get_logger
from majakka.plugins.apt import AptPlugin
from majakka.plugins.apt.cves import Change, look_command, parse_look

pytestmark = pytest.mark.skipif(
    os.environ.get("MAJAKKA_TEST_APT") != "1", reason="only in a throwaway container"
)
UBUNTU = "\nID=ubuntu\n" in (
    Path("/etc/os-release").read_text() if Path("/etc/os-release").exists() else ""
)
HOST = Host(id="here", name="here", connection=Connection(address="localhost"))


class Here:
    async def open(self, host: Host) -> Here:
        return self

    async def __aenter__(self) -> Here:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        process = await asyncio.create_subprocess_shell(
            command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(process.communicate(), timeout)
        return CommandResult(process.returncode or 0, out.decode(), err.decode())


async def test_everything() -> None:
    nothing: Any = None
    ctx = PluginContext("apt", {}, nothing, nothing, Here(), get_logger("test"))  # type: ignore[arg-type]
    plugin = AptPlugin(ctx)

    async def do(action: str, **inputs: Any) -> Any:
        result = await plugin.run_action(action, HOST, inputs)
        print(action, inputs, result.message, result.output[-600:], sep="\n  ")
        return result

    assert (await do("check")).ok
    state = plugin._state(HOST)
    assert state is not None and state.versions()["dpkg"] and state.checked_at
    assert any(p.auto for p in state.packages) and not all(p.auto for p in state.packages)

    assert state.pro == "off"

    async def search(query: str) -> Any:
        new = plugin._installer.start([HOST], query)
        for task in list(plugin._installer._tasks):
            await task
        (group,) = new.groups
        return new, group

    _, group = await search("[")  # not a valid expression
    assert group.step == "failed"
    assert (await search("no-such-package-at-all"))[1].step == "nothing"
    found, group = await search("jq json, dpkg")
    assert group.step == "choose" and group.offers["here"]["dpkg"].installed
    offer = group.offers["here"]["jq"]
    assert offer.candidate and not offer.installed
    plugin._installer.choose(found, str(group.id), ["jq", "dpkg"])
    for task in list(plugin._installer._tasks):
        await task
    (group,) = found.groups
    plan = {c.name: c.new for c in group.plan.changes}
    assert group.step == "ready" and plan["jq"] == offer.candidate and "libjq1" in plan

    assert (await do("install", packages="jq", dry_run=True)).ok
    assert "jq" not in plugin._states["here"].versions()
    assert "Unknown" in (await do("install", packages="jq, libjq.")).message
    assert (await do("install", packages="jq")).ok
    versions = plugin._states["here"].versions()
    assert versions["jq"] == offer.candidate and "libjq1" in versions

    # jq needs libjq1: stops, unless dependents may go too.
    refused = await do("remove", packages="libjq1")
    assert not refused.ok and "jq" in refused.message
    assert "jq" in plugin._states["here"].versions()
    assert (
        "Other packages that would go: jq"
        in (await do("remove", packages="libjq1", dry_run=True)).message
    )
    assert (await do("remove", packages="jq", purge=True)).ok
    assert "libjq1" in plugin._states["here"].unneeded
    assert (await do("autoremove")).ok
    assert "libjq1" not in plugin._states["here"].versions()
    assert not (await do("remove", packages="dpkg", dependents=True)).ok  # essential

    for mode in ("security", "upgrade", "full"):
        assert (await do("apply", mode=mode, dry_run=True)).ok
    pending = [u.package for u in plugin._states["here"].updates]
    if pending:
        auto = {p.name for p in plugin._states["here"].packages if p.auto}
        result = await plugin.apply(HOST, PatchOptions(packages=pending[:1]))
        assert result.success and pending[0] in [u.package for u in result.applied]
        # Updating a dependency must not turn it into one that was asked for.
        now = {p.name for p in plugin._states["here"].packages if p.auto}
        assert (pending[0] in auto) == (pending[0] in now)
    if UBUNTU:  # as if the host were attached
        token = "/var/lib/ubuntu-advantage/machine-token.json"
        await Here().run(f"mkdir -p /var/lib/ubuntu-advantage && touch {token}")
        assert (await do("list")).ok and plugin._states["here"].pro == "on"
    assert (await do("apply", mode="full")).ok
    assert plugin._states["here"].updates == []


async def test_changelogs() -> None:
    """Those of the distribution itself, from before what is installed."""
    changes = [
        Change("openssl", "3.0.0-1", version, "openssl")
        for version in (await _installed("openssl"), "0-no-such")
    ]
    result = await Here().run(look_command(changes), timeout=200)
    found = parse_look(result.stdout, changes, datetime.now(UTC))
    assert found[changes[0].key].cves and found[changes[1].key].cves is None, result


async def _installed(package: str) -> str:
    """The version that apt offers."""
    return (
        (await Here().run(f"apt-cache policy {package}")).stdout.split("Candidate: ")[1].split()[0]
    )
