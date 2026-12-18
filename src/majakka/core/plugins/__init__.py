"""Plugin system: base classes, capability interfaces, and the loader."""

from majakka.core.plugins.base import (
    PLUGIN_API_VERSION,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
)
from majakka.core.plugins.capabilities import (
    Capability,
    HealthChecker,
    InventorySource,
    Notifier,
    PatchProvider,
)

__all__ = [
    "PLUGIN_API_VERSION",
    "Capability",
    "HealthChecker",
    "InventorySource",
    "Notifier",
    "PatchProvider",
    "Plugin",
    "PluginContext",
    "PluginManifest",
    "PluginTier",
]
