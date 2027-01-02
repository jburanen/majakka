"""Importing plugins in the web UI, from a file or from GitHub, and removing them.

An import has two steps. First the package is read and checked without running any of it, see
``core/plugin_package.py``, and the administrator sees what the plugin says that it does. Majakka
keeps the package in memory meanwhile, so that what is installed is what was shown. Only when it is
confirmed, its files are written to the data directory and its code runs. A plugin then has the
same access as Majakka itself. If it does not load, everything is as it was before.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from majakka.core import plugin_cache
from majakka.core.db import Database
from majakka.core.github import GitHub, GitHubError, Newest, parse_link
from majakka.core.inventory import InventoryService
from majakka.core.jobs import JobEngine
from majakka.core.logbook import AuditLog
from majakka.core.plugin_options import PluginOptions
from majakka.core.plugin_package import (
    MANIFEST,
    MAX_ARCHIVE,
    Archive,
    PackageError,
    PluginPackage,
    Problem,
    check_package,
    find_package,
    read_archive,
    same_manifest,
)
from majakka.core.plugin_switch import PluginSwitch
from majakka.core.plugins import PluginManifest
from majakka.core.plugins.manager import PluginManager, clash_problems
from majakka.log import get_logger

log = get_logger(__name__)

IMPORT_DIR = "plugins"  # in the data directory
SETTING = "plugins_imported"  # plugin id -> Origin
MAX_AGE = 1800.0  # seconds to look at a plugin before it has to be sent again
MAX_WAITING = 5  # packages in memory


@dataclass(frozen=True)
class Origin:
    """Where a plugin came from."""

    source: str  # the name of the file, or the address of the repository
    commit: str = ""
    ref: str = ""  # the branch or tag that was asked for
    folder: str = ""  # in the repository


@dataclass(frozen=True)
class Pending:
    token: str
    package: PluginPackage
    origin: Origin
    user: str  # only who sent it can confirm it
    until: float  # by the monotonic clock
    update: bool = False  # from where the one that is here came from


def _source(repository: str) -> str:
    return f"https://github.com/{repository}"


def _write(folder: Path, files: Mapping[str, bytes]) -> None:
    folder.mkdir(parents=True)
    for name, data in files.items():
        path = folder.joinpath(*PurePosixPath(name).parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _delete(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)


class PluginImport:
    def __init__(
        self,
        directory: Path,
        db: Database,
        audit: AuditLog,
        plugins: PluginManager,
        switch: PluginSwitch,
        options: PluginOptions,
        inventory: InventoryService,
        jobs: JobEngine,
        github: GitHub | None = None,
    ) -> None:
        self._dir = directory
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._switch = switch
        self._options = options
        self._inventory = inventory
        self._jobs = jobs
        self.github = github or GitHub()
        self._pending: dict[str, Pending] = {}
        self._origins: dict[str, Origin] = {}

    # ------------------------------------------------------------------ on the disk
    # While an import is not finished, there is a file ".importing-<id>", and the version from
    # before is in ".before-<id>". Names with a dot are never loaded.
    def _marker(self, plugin_id: str) -> Path:
        return self._dir / f".importing-{plugin_id}"

    def _before(self, plugin_id: str) -> Path:
        return self._dir / f".before-{plugin_id}"

    def _put_back(self, plugin_id: str) -> None:
        _delete(self._dir / plugin_id)
        if self._before(plugin_id).is_dir():
            self._before(plugin_id).replace(self._dir / plugin_id)
        self._marker(plugin_id).unlink(missing_ok=True)

    def _recover(self) -> None:
        if not self._dir.is_dir():
            return
        for marker in list(self._dir.glob(".importing-*")):
            plugin_id = marker.name.removeprefix(".importing-")
            self._put_back(plugin_id)
            log.warning("plugin.import_undone", plugin=plugin_id, reason="it was interrupted")
        for left in [*self._dir.glob(".new-*"), *self._dir.glob(".before-*")]:
            _delete(left)

    async def load(self) -> None:
        """Before the plugins load. An import during which Majakka stopped, maybe because of the
        plugin, is undone."""
        await asyncio.to_thread(self._recover)
        saved = await self._db.get_setting(SETTING, {})
        self._origins = {i: Origin(**o) for i, o in saved.items()}

    async def _save_origins(self) -> None:
        await self._db.set_setting(SETTING, {i: asdict(o) for i, o in self._origins.items()})

    def origin(self, plugin_id: str) -> Origin | None:
        return self._origins.get(plugin_id) if self._plugins.is_imported(plugin_id) else None

    # ------------------------------------------------------------------ the first step
    async def from_file(self, name: str, data: bytes, user: str) -> Pending:
        """Raises PackageError."""
        name = "".join(c for c in name if c.isprintable())[:200] or "a file"
        return await self._read(data, Origin(name), user)

    async def from_github(self, link: str, user: str) -> Pending:
        """Raises PackageError, or GitHubError."""
        parsed = parse_link(link)
        found = await self.github.download(parsed, MAX_ARCHIVE)
        origin = Origin(_source(parsed.name), found.commit, found.ref, found.folder)
        return await self._read(found.data, origin, user)

    async def newest(self, plugin_id: str) -> Newest | None:
        """What there is now where an imported plugin came from. None: nothing newer can come, as
        it was a file, one commit, or a tag without releases. Raises GitHubError."""
        origin = self.origin(plugin_id)
        if origin is None or not origin.commit:
            return None
        return await self.github.newest(parse_link(origin.source), origin.ref, origin.commit)

    async def fetch(self, plugin_id: str, newest: Newest) -> tuple[bytes, Origin]:
        """Raises GitHubError."""
        origin = self._origins[plugin_id]
        data = await self.github.at(parse_link(origin.source), newest.commit, MAX_ARCHIVE)
        return data, Origin(origin.source, newest.commit, newest.ref, origin.folder)

    async def from_origin(self, plugin_id: str, user: str) -> Pending:
        """The first step of an update. Raises PackageError, or GitHubError."""
        origin, newest = self.origin(plugin_id), await self.newest(plugin_id)
        if origin is None or newest is None or newest.commit == origin.commit:
            raise GitHubError("There is no update for this plugin.")
        return await self._read(*await self.fetch(plugin_id, newest), user, plugin_id)

    async def _read(self, data: bytes, origin: Origin, user: str, update_of: str = "") -> Pending:
        package = await asyncio.to_thread(open_package, data, origin)
        if update_of and package.manifest.id != update_of:
            raise PackageError(other_plugin(package.manifest.id, update_of))
        if problems := self.problems(package.manifest):
            raise PackageError(*problems)
        now = time.monotonic()
        kept = [p for p in self._pending.values() if p.until > now][-(MAX_WAITING - 1) :]
        pending = Pending(
            secrets.token_urlsafe(24), package, origin, user, now + MAX_AGE, bool(update_of)
        )
        self._pending = {p.token: p for p in (*kept, pending)}
        return pending

    def waiting(self, token: str, user: str) -> Pending | None:
        found = self._pending.get(token)
        return found if found and found.user == user and found.until > time.monotonic() else None

    def installed(self, plugin_id: str) -> PluginManifest | None:
        """The version that an import would replace."""
        found = self._plugins.found.get(plugin_id)
        return found.manifest if found and self._plugins.is_imported(plugin_id) else None

    def problems(self, m: PluginManifest) -> list[Problem]:
        """Why it does not fit with the plugins that are here now."""
        manager, found = self._plugins, []
        there = manager.found.get(m.id)
        if there and not manager.is_imported(m.id):
            found.append(
                Problem(
                    f"The id {m.id!r} is that of {there.manifest.long_name}, which was not "
                    "imported.",
                    "The author has to give the plugin another id."
                    if there.source.startswith("entry_point:majakka.plugins.")
                    else "Remove that one from the server first, and restart Majakka.",
                )
            )
        elif there:
            if needed_by := manager.needed_by(m.id):
                found.append(
                    Problem(
                        f"These plugins need the version that is here now: {', '.join(needed_by)}.",
                        "Disable them first, and enable them again after the import.",
                    )
                )
            if self._jobs.is_working(m.id):
                found.append(
                    Problem(f"{there.manifest.long_name} is working on a job.", "Try again later.")
                )
        if self._stays_off(m.id):
            return found  # it clashes with nothing until it is enabled, which checks it again
        others = [p.instance.manifest for i, p in manager.plugins.items() if i != m.id]
        for text in clash_problems(m, others):
            fix = "Disable the other plugin first." if "short name" in text else ""
            if text.startswith("missing"):
                fix = "Import or enable them first."
            elif text.startswith("OS types"):
                fix = "Disable the plugin that has them first, or have the author rename them."
            found.append(Problem(f"{text[0].upper()}{text[1:]}.", fix))
        return found

    def _stays_off(self, plugin_id: str) -> bool:
        """Another version of a plugin that is disabled."""
        return self._plugins.is_imported(plugin_id) and plugin_id in self._plugins.unwanted()

    # ------------------------------------------------------------------ the second step
    async def install(self, pending: Pending) -> PluginManifest:
        """Raises PackageError: then nothing has changed."""
        m = pending.package.manifest
        async with self._switch.changing:
            # Others may have changed something since it was shown.
            if problems := self.problems(m):
                raise PackageError(*problems)
            old, enable = self.installed(m.id), not self._stays_off(m.id)
            try:
                await self._replace(m, pending.package, enable)
            except BaseException as exc:
                await self._undo(m.id, had_one=old is not None, enable=enable)
                await self._inventory.refresh()
                if not isinstance(exc, Exception | SystemExit):
                    raise
                log.error("plugin.import_failed", plugin=m.id, error=repr(exc))
                await self._audited(pending, old, success=False)
                raise PackageError(
                    Problem(
                        f"The plugin did not load: {_reason(exc)}",
                        "The version from before is back."
                        if old
                        else "Nothing of it was kept. Its author has to correct this.",
                    )
                ) from exc
            await asyncio.to_thread(self._finish, m.id)
            self._pending.pop(pending.token, None)
            self._origins[m.id] = pending.origin
            await self._save_origins()
            if enable:
                await self._switch.keep(m.id, enabled=True)
            await self._inventory.refresh()
            await self._audited(pending, old, success=True)
        return m

    async def _replace(self, m: PluginManifest, package: PluginPackage, enable: bool) -> None:
        manager, new = self._plugins, self._dir / f".new-{m.id}"

        def write() -> None:
            _delete(new)
            _write(new, package.files)

        def swap() -> None:
            self._marker(m.id).touch()
            if (self._dir / m.id).is_dir():
                (self._dir / m.id).replace(self._before(m.id))
            new.replace(self._dir / m.id)

        await asyncio.to_thread(write)
        await manager.drop_imported(m.id)
        await asyncio.to_thread(swap)
        found = manager.add_imported(m.id, self._dir / m.id)
        if differ := same_manifest(m, found.manifest):
            raise ValueError(
                "its manifest.json does not say the same as the plugin itself, about: "
                + ", ".join(differ)
            )
        if enable:
            await manager.enable(m.id)
            if m.id not in manager.plugins:
                raise ValueError(" ".join(e.error for e in manager.errors if e.name == m.id))

    async def _undo(self, plugin_id: str, *, had_one: bool, enable: bool) -> None:
        manager = self._plugins
        for waiting in [
            i for i, p in manager.plugins.items() if plugin_id in p.instance.manifest.requires
        ]:  # it loaded for a moment, and they with it
            await manager.disable(waiting)
            manager.want(waiting)
        await manager.drop_imported(plugin_id)
        changed = self._marker(plugin_id).exists()

        def put_back() -> None:
            _delete(self._dir / f".new-{plugin_id}")
            if changed:
                self._put_back(plugin_id)

        await asyncio.to_thread(put_back)
        if had_one:
            try:
                manager.add_imported(plugin_id, self._dir / plugin_id)
                if enable:
                    await manager.enable(plugin_id)
            except Exception as exc:  # noqa: BLE001 - it did load before
                log.error("plugin.not_put_back", plugin=plugin_id, error=repr(exc))

    def _finish(self, plugin_id: str) -> None:
        self._marker(plugin_id).unlink(missing_ok=True)
        _delete(self._before(plugin_id))

    async def _audited(
        self, pending: Pending, old: PluginManifest | None, *, success: bool
    ) -> None:
        m = pending.package.manifest
        origin = {k: v for k, v in asdict(pending.origin).items() if v}
        await self._audit.record(
            "plugin.import",
            f"Plugin {m.short_name}",
            success=success,
            **({"old": old.version} if old else {}),
            new=m.version,
            **origin,
        )

    # ------------------------------------------------------------------ removing
    async def remove(self, plugin_id: str) -> PluginManifest:
        """With its settings, secrets and what it kept. Raises ValueError for the user."""
        async with self._switch.changing:
            old = self.installed(plugin_id)
            if old is None:
                raise ValueError("Only imported plugins can be removed here.")
            if self._jobs.is_working(plugin_id):
                raise ValueError(f"{old.long_name} is working on a job. Try again later.")
            await self._plugins.drop_imported(plugin_id)

            def delete() -> None:
                # Renamed first, so that it is gone at once also if Majakka stops meanwhile.
                _delete(self._before(plugin_id))
                os.replace(self._dir / plugin_id, self._before(plugin_id))
                _delete(self._before(plugin_id))

            await asyncio.to_thread(delete)
            await self._options.forget(plugin_id)
            await plugin_cache.forget(self._db, plugin_id)
            await self._switch.forget(plugin_id)
            self._plugins.want(plugin_id)
            self._origins.pop(plugin_id, None)
            await self._save_origins()
            await self._plugins.enable_waiting(old)
            await self._inventory.refresh()
            await self._audit.record("plugin.remove", f"Plugin {old.short_name}", old=old.version)
        return old


def other_plugin(found: str, wanted: str) -> Problem:
    return Problem(
        f"The repository now has the plugin {found!r} there, and not {wanted!r}.",
        "Import it from a link if you want it.",
    )


def _files(data: bytes, origin: Origin) -> tuple[str, dict[str, bytes]]:
    archive = read_archive(data)
    if origin.commit:  # GitHub puts everything in one folder, named after the commit
        archive = Archive(
            {p.partition("/")[2]: d for p, d in archive.files.items() if "/" in p},
            {p.partition("/")[2] for p in archive.links if "/" in p},
        )
    return find_package(archive, origin.folder)


def open_package(data: bytes, origin: Origin) -> PluginPackage:
    """Raises PackageError."""
    name, files = _files(data, origin)
    return check_package(files, name)


def claimed_version(data: bytes, origin: Origin) -> str:
    """The version that a package says it has, also if it cannot be imported. Empty: unknown."""
    try:
        version = json.loads(_files(data, origin)[1][MANIFEST])["version"]
    except (PackageError, ValueError, KeyError, TypeError, RecursionError):
        return ""
    return version[:50] if isinstance(version, str) else ""


def _reason(exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    return (text if isinstance(exc, ValueError) else f"{type(exc).__name__}: {text}")[:1000]
