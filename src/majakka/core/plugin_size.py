"""How much space plugins take: their own files, and what they keep in the database."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select

from majakka.core.db import Database, PluginCacheRecord, PluginStoreRecord
from majakka.core.plugins import Plugin
from majakka.core.plugins.manager import PluginManager


@dataclass(frozen=True)
class PluginSize:
    """In bytes."""

    files: int
    data: int  # the cache and the store, as JSON

    @property
    def total(self) -> int:
        return self.files + self.data


def _files(cls: type[Plugin]) -> int:
    """The package of the plugin, or its file if it has no package of its own."""
    module = sys.modules.get(cls.__module__)
    package = sys.modules.get(getattr(module, "__package__", None) or "")
    places = [Path(p) for p in getattr(package, "__path__", [])]
    if not places and (file := getattr(module, "__file__", None)):
        places = [Path(file)]
    total = 0
    for place in places:
        for path in [place] if place.is_file() else place.rglob("*"):
            try:
                total += path.stat().st_size if path.is_file() else 0
            except OSError:  # gone since, such as a file that Python replaces in __pycache__
                continue
    return total


async def plugin_sizes(db: Database, plugins: PluginManager) -> dict[str, PluginSize]:
    """By plugin id, for all that were found, also those that are off."""
    data: dict[str, int] = {}
    async with db.session() as s:
        for m in (PluginCacheRecord, PluginStoreRecord):
            for plugin_id, size in await s.execute(
                select(m.plugin_id, func.sum(m.size)).group_by(m.plugin_id)
            ):
                data[plugin_id] = data.get(plugin_id, 0) + int(size)
    classes = {i: f.cls for i, f in plugins.found.items()}
    files = await asyncio.to_thread(lambda: {i: _files(cls) for i, cls in classes.items()})
    return {i: PluginSize(files[i], data.get(i, 0)) for i in classes}
