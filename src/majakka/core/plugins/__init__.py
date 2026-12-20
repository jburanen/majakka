"""Plugin system: base classes, capabilities, actions, panels, OS types, and the loader."""

from majakka.core.plugins.actions import ActionSpec
from majakka.core.plugins.base import (
    PLUGIN_API_VERSION,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    RefreshSpec,
)
from majakka.core.plugins.cache import CacheEntry, PluginCache
from majakka.core.plugins.capabilities import (
    Capability,
    HealthChecker,
    InventorySource,
    Notifier,
    PatchProvider,
)
from majakka.core.plugins.fields import FieldType, InputField
from majakka.core.plugins.os_types import OSTypeSpec
from majakka.core.plugins.panels import (
    ActionResult,
    Block,
    Button,
    Buttons,
    Cell,
    Chart,
    Diagram,
    Edge,
    Filters,
    Form,
    Node,
    PanelContent,
    PanelSpec,
    Series,
    Stat,
    Stats,
    Table,
    Text,
)

__all__ = [
    "PLUGIN_API_VERSION",
    "ActionResult",
    "ActionSpec",
    "Block",
    "Button",
    "Buttons",
    "CacheEntry",
    "Capability",
    "Cell",
    "Chart",
    "Diagram",
    "Edge",
    "FieldType",
    "Filters",
    "Form",
    "HealthChecker",
    "InputField",
    "InventorySource",
    "Node",
    "Notifier",
    "OSTypeSpec",
    "PanelContent",
    "PanelSpec",
    "PatchProvider",
    "Plugin",
    "PluginCache",
    "PluginContext",
    "PluginManifest",
    "PluginTier",
    "RefreshSpec",
    "Series",
    "Stat",
    "Stats",
    "Table",
    "Text",
]
