"""Previews of "apt-get upgrade" and "apt-get full-upgrade" on one host, to confirm before they run.

A button in By Host starts a simulation in the background, and goes to a page that shows what would
be upgraded, newly installed, removed and kept back. Nothing changes until the user confirms.
"""

from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from majakka.core.models import Host

from .install import Change, parse_plan
from .state import removals

MODES = {"upgrade": "apt upgrade", "full": "apt full-upgrade"}
# What apt-get runs for each, as in the action apply.
COMMANDS = {"full": "dist-upgrade", "upgrade": "upgrade --with-new-pkgs"}
MAX_PREVIEWS = 50  # kept in memory
_KEPT = re.compile(r"^The following packages have been kept back:\n((?: .*\n?)+)", re.MULTILINE)

Step = Literal["simulating", "ready", "failed", "started"]
# Runs apt-get with --simulate on a host: its output, and whether it worked.
Simulate = Callable[[Host, str], Awaitable[tuple[bool, str, str]]]


@dataclass(eq=False)
class Preview:
    host: Host
    mode: str  # one of MODES
    step: Step = "simulating"
    changes: tuple[Change, ...] = ()
    removed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)  # kept back: upgrade would need more
    problem: str = ""
    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    job: str = ""

    @property
    def upgraded(self) -> list[Change]:
        return [c for c in self.changes if c.old]

    @property
    def new(self) -> list[Change]:
        return [c for c in self.changes if not c.old]

    @property
    def nothing(self) -> bool:
        return not self.changes and not self.removed


def kept_back(output: str) -> list[str]:
    """The packages that ``apt-get upgrade`` says it keeps back."""
    found = _KEPT.search(output)
    return sorted(found[1].split()) if found else []


def _reason(stdout: str, stderr: str) -> str:
    errors = [x.strip() for x in stderr.splitlines() if x.startswith("E:")]
    return (
        "\n".join(errors)[:2000] or stderr.strip()[-500:] or stdout.strip()[-500:] or "apt failed."
    )


class Previews:
    """The previews that users look at, by host and mode."""

    def __init__(self, simulate: Simulate, logger: Any) -> None:
        self._simulate = simulate
        self._logger = logger
        self._all: OrderedDict[tuple[str, str], Preview] = OrderedDict()
        self._tasks: set[asyncio.Task[None]] = set()

    def get(self, host_id: str, mode: str) -> Preview | None:
        return self._all.get((host_id, mode))

    def start(self, host: Host, mode: str) -> Preview:
        """A new simulation, also if there was one before: the host may have changed."""
        if mode not in MODES:
            raise ValueError("There is no such kind of upgrade.")
        key = (host.id, mode)
        old = self._all.get(key)
        if old and old.step == "simulating":
            return old
        preview = self._all[key] = Preview(host, mode)
        self._all.move_to_end(key)
        while len(self._all) > MAX_PREVIEWS:
            self._all.popitem(last=False)
        task = asyncio.create_task(self._run(preview))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return preview

    async def _run(self, preview: Preview) -> None:
        try:
            ok, stdout, stderr = await self._simulate(preview.host, COMMANDS[preview.mode])
        except Exception as exc:  # noqa: BLE001 - shown on the page
            self._logger.warning("apt.preview_failed", host=preview.host.id, error=repr(exc))
            preview.step, preview.problem = "failed", str(exc)[:500] or type(exc).__name__
            return
        if not ok:
            preview.step, preview.problem = "failed", _reason(stdout, stderr)
            return
        preview.changes = parse_plan(stdout)
        preview.removed = removals(stdout)
        preview.kept = kept_back(stdout) if preview.mode == "upgrade" else []
        preview.step = "ready"

    def close(self) -> None:
        for task in self._tasks:
            task.cancel()
