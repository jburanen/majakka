"""Static inventory: optional extra hosts from a YAML file (untracked, mounted at
runtime). They are read-only in Majakka. Others are added in the web UI or API.

Config (``plugins.config.static_inventory`` in majakka.yaml):
    path: /config/inventory.yaml
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from majakka.core.models import Host
from majakka.core.plugins import Capability, Plugin, PluginManifest, PluginTier

# Values of "kind" from before 0.1.8. "kind" itself is what "os_type" was before 0.1.11.
OLD_KINDS = {"host", "hypervisor", "appliance", "container_host", "service"}


class StaticInventoryPlugin(Plugin):
    manifest = PluginManifest(
        id="static_inventory",
        short_name="inventory-file",
        long_name="Static inventory",
        icon='<path d="M5 4h14v16H5zM9 9h.01M12 9h4M9 12.5h.01M12 12.5h4M9 16h.01M12 16h4"/>',
        version="0.1.8",
        author="Majakka contributors",
        capabilities=[Capability.MAJAKKA_HOSTS],
        homepage="https://github.com/jburanen/majakka",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/static_inventory",
        description="Optional: extra, read-only hosts from a YAML file.",
        tier=PluginTier.CORE,
    )

    def _path(self) -> Path:
        return Path(self.ctx.config.get("path", "/config/inventory.yaml"))

    async def discover(self) -> list[Host]:
        path = self._path()
        if not path.is_file():
            self.ctx.logger.debug("static_inventory.no_file", path=str(path))
            return []
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if "targets" in data:
            self.ctx.logger.warning(
                "static_inventory.old_name", hint="Rename the list 'targets' to 'hosts'."
            )
        defaults = data.get("defaults", {})
        hosts = []
        for raw in [*data.get("targets", []), *data.get("hosts", [])]:
            conn = {**defaults.get("connection", {}), **raw.get("connection", {})}
            hosts.append(
                Host.model_validate(
                    {
                        **{k: v for k, v in raw.items() if k != "kind"},
                        "os_type": _os_type(raw.get("os_type", raw.get("kind")), conn),
                        "connection": conn,
                        "tags": sorted(set(defaults.get("tags", [])) | set(raw.get("tags", []))),
                        "source": self.manifest.id,
                    }
                )
            )
        return hosts


def _os_type(given: str | None, connection: dict[str, Any]) -> str:
    if given and given not in OLD_KINDS:
        return given
    return "windows" if connection.get("transport") == "winrm" else "linux"


PLUGIN = StaticInventoryPlugin
