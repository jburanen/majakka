"""Static inventory: optional extra targets from a YAML file (untracked, mounted at
runtime). They are read-only in Majakka. Others are added in the web UI or API.

Config (``plugins.config.static_inventory`` in majakka.yaml):
    path: /config/inventory.yaml
"""

from __future__ import annotations

from pathlib import Path

import yaml

from majakka.core.models import Target
from majakka.core.plugins import Plugin, PluginManifest, PluginTier


class StaticInventoryPlugin(Plugin):
    manifest = PluginManifest(
        id="static_inventory",
        name="Static inventory",
        version="0.1.1",
        description="Optional: extra, read-only targets from a YAML file.",
        tier=PluginTier.CORE,
    )

    def _path(self) -> Path:
        return Path(self.ctx.config.get("path", "/config/inventory.yaml"))

    async def discover(self) -> list[Target]:
        path = self._path()
        if not path.is_file():
            self.ctx.logger.debug("static_inventory.no_file", path=str(path))
            return []
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        defaults = data.get("defaults", {})
        targets = []
        for raw in data.get("targets", []):
            conn = {**defaults.get("connection", {}), **raw.get("connection", {})}
            targets.append(
                Target.model_validate(
                    {
                        **raw,
                        "connection": conn,
                        "tags": sorted(set(defaults.get("tags", [])) | set(raw.get("tags", []))),
                        "source": self.manifest.id,
                    }
                )
            )
        return targets


PLUGIN = StaticInventoryPlugin
