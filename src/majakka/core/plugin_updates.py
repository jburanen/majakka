"""Newer versions of the plugins that were imported from GitHub.

Once a day, unless it is switched off in the general settings, and when an administrator asks,
Majakka looks at where each of them came from: the last commit of its branch, or the latest release
if it was a tag. It only reads and checks what is there, without running any of it. An update is
always installed by an administrator, with the two steps of ``core/plugin_import.py``."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from majakka.core.github import GitHubError
from majakka.core.plugin_import import (
    Origin,
    PluginImport,
    claimed_version,
    open_package,
    other_plugin,
)
from majakka.core.plugin_package import PackageError
from majakka.core.plugins.manager import PluginManager
from majakka.log import get_logger

log = get_logger(__name__)

MAX_AGE = timedelta(hours=24)
RETRY = timedelta(hours=1)  # after a failure
CHECK_SECONDS = 600  # how often to look whether something is due


@dataclass(frozen=True)
class Update:
    version: str
    problem: str = ""  # why it cannot be imported, such as a newer plugin API


@dataclass(frozen=True)
class Found:
    """What a check found for one plugin."""

    name: str
    old: str
    update: Update | None = None
    note: str = ""  # for the user, if there is more to say than that it is up to date
    failed: bool = False


@dataclass(frozen=True)
class _Seen:
    origin: Origin  # of the version that was here then
    commit: str
    found: Found


def is_newer(new: str, old: str) -> bool:
    """Versions that are more than numbers cannot be compared: any other one is then newer."""

    def numbers(version: str) -> list[int] | None:
        text = version.strip().removeprefix("v")
        if not re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,9})*", text):
            return None
        parts = [int(n) for n in text.split(".")]
        while parts and parts[-1] == 0:
            parts.pop()
        return parts

    a, b = numbers(new), numbers(old)
    return new != old if a is None or b is None else a > b


class PluginUpdates:
    def __init__(
        self, imports: PluginImport, plugins: PluginManager, enabled: Callable[[], bool]
    ) -> None:
        """``enabled``: whether to look by itself."""
        self._imports = imports
        self._plugins = plugins
        self._enabled = enabled
        self._seen: dict[str, _Seen] = {}
        self._due: dict[str, datetime] = {}
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    def update(self, plugin_id: str) -> Update | None:
        """As of the last check. Gone as soon as another version was imported."""
        seen = self._seen.get(plugin_id)
        if seen is None or seen.origin != self._imports.origin(plugin_id):
            return None
        return seen.found.update

    def followed(self) -> list[str]:
        """The plugins that came from GitHub."""
        return sorted(
            i
            for i in self._plugins.found
            if (o := self._imports.origin(i)) is not None and o.commit
        )

    async def check(self, *, only_due: bool = False) -> list[Found]:
        """Never raises for a plugin that cannot be checked: what is known of it stays."""
        async with self._lock:
            now = datetime.now(UTC)
            ids = [i for i in self.followed() if not only_due or self._due.get(i, now) <= now]
            found = await asyncio.gather(*(self._look(i) for i in ids))
            for plugin_id, one in zip(ids, found, strict=True):
                self._due[plugin_id] = now + (RETRY if one.failed else MAX_AGE)
            return list(found)

    async def _look(self, plugin_id: str) -> Found:
        m = self._plugins.found[plugin_id].manifest
        origin = self._imports.origin(plugin_id)
        assert origin is not None  # see followed()
        try:
            newest = await self._imports.newest(plugin_id)
            if newest is None:
                return Found(m.long_name, m.version, note=f"it stays at {origin.ref[:40]}")
            seen = self._seen.get(plugin_id)
            if seen and seen.origin == origin and seen.commit == newest.commit:
                return seen.found
            if newest.commit == origin.commit:
                found = Found(m.long_name, m.version)
            else:
                data, there = await self._imports.fetch(plugin_id, newest)
                found = await asyncio.to_thread(
                    _compare, plugin_id, m.long_name, m.version, data, there
                )
        except (GitHubError, KeyError) as exc:  # KeyError: it was removed meanwhile
            log.warning("plugin.update_not_checked", plugin=plugin_id, error=str(exc))
            return Found(m.long_name, m.version, note=str(exc), failed=True)
        self._seen[plugin_id] = _Seen(origin, newest.commit, found)
        return found

    async def _run(self) -> None:
        while True:
            try:
                if self._enabled():
                    await self.check(only_due=True)
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.error("plugin.updates_failed", error=repr(exc))
            await asyncio.sleep(CHECK_SECONDS)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


def _compare(plugin_id: str, name: str, old: str, data: bytes, origin: Origin) -> Found:
    problem = ""
    try:
        m = open_package(data, origin).manifest
        version = m.version
        if m.id != plugin_id:
            return Found(name, old, note=other_plugin(m.id, plugin_id).text)
    except PackageError as exc:
        first = exc.problems[0]
        problem = f"{first.text} {first.fix}".strip()
        version = claimed_version(data, origin)
        if not version:
            return Found(name, old, note=f"what is in its repository cannot be imported. {problem}")
    if is_newer(version, old):
        return Found(name, old, Update(version, problem))
    if version == old:
        return Found(name, old, note=f"there are newer commits, but the version is still {old}")
    return Found(name, old)
