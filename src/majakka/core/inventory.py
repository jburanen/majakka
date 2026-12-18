"""Inventory service: aggregates targets from all InventorySource plugins.

Majakka is not a CMDB. The inventory is an in-memory, refreshable view
assembled from sources (a static YAML file, hypervisor APIs, ...).
"""

from __future__ import annotations

import fnmatch

from majakka.core.models import Target
from majakka.core.plugins.capabilities import Capability, InventorySource
from majakka.core.plugins.manager import PluginManager
from majakka.log import get_logger

log = get_logger(__name__)


class InventoryService:
    def __init__(self, plugins: PluginManager) -> None:
        self._plugins = plugins
        self._targets: dict[str, Target] = {}

    async def refresh(self) -> None:
        targets: dict[str, Target] = {}
        for plugin in self._plugins.with_capability(Capability.INVENTORY_SOURCE):
            assert isinstance(plugin, InventorySource)
            try:
                for t in await plugin.discover():
                    if t.id in targets:
                        log.warning("inventory.duplicate", target=t.id, source=t.source)
                    targets[t.id] = t
            except Exception as exc:  # noqa: BLE001
                log.error("inventory.source_failed", plugin=plugin.manifest.id, error=repr(exc))
        self._targets = targets
        log.info("inventory.refreshed", count=len(targets))

    def all(self) -> list[Target]:
        return list(self._targets.values())

    def get(self, target_id: str) -> Target | None:
        return self._targets.get(target_id)

    def select(
        self,
        *,
        ids: list[str] | None = None,
        tags: list[str] | None = None,
        groups: list[str] | None = None,
        name_glob: str | None = None,
    ) -> list[Target]:
        """Select targets: all given criteria must match (AND)."""
        out = []
        for t in self._targets.values():
            if ids and t.id not in ids:
                continue
            if tags and not set(tags) <= set(t.tags):
                continue
            if groups and not set(groups) & set(t.groups):
                continue
            if name_glob and not fnmatch.fnmatch(t.name, name_glob):
                continue
            out.append(t)
        return out
