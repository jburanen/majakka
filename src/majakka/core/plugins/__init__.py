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
from majakka.core.plugins.cache import CacheEntry, PluginCache, PluginStore
from majakka.core.plugins.capabilities import (
    Capability,
    HealthChecker,
    InventorySource,
    Notifier,
    PatchProvider,
)
from majakka.core.plugins.fields import FieldType, InputField
from majakka.core.plugins.os_types import LINUX, OSTypeSpec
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
    PageSpec,
    PanelContent,
    PanelSpec,
    Series,
    Stat,
    Stats,
    Table,
    Text,
    chosen_keys,
)
from majakka.core.plugins.ping import PingReply
from majakka.core.transport.https import CertificateError

__all__ = [
    "LINUX",
    "PLUGIN_API_VERSION",
    "ActionResult",
    "ActionSpec",
    "Block",
    "Button",
    "Buttons",
    "CacheEntry",
    "Capability",
    "Cell",
    "CertificateError",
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
    "PageSpec",
    "PanelContent",
    "PanelSpec",
    "PatchProvider",
    "PingReply",
    "Plugin",
    "PluginCache",
    "PluginContext",
    "PluginManifest",
    "PluginStore",
    "PluginTier",
    "RefreshSpec",
    "Series",
    "Stat",
    "Stats",
    "Table",
    "Text",
    "chosen_keys",
]
