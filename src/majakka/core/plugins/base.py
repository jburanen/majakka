"""Plugin base class and manifest.

A plugin is a Python class subclassing :class:`Plugin`, registered through the
``majakka.plugins`` entry-point group (or dropped into the plugins directory).
It declares a :class:`PluginManifest` and implements one or more capability
interfaces from :mod:`majakka.core.plugins.capabilities`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from fastapi import APIRouter

    from majakka.core.events import EventBus
    from majakka.core.secrets import SecretStore
    from majakka.core.transport import TransportFactory

# Bump the major number on any breaking change to the plugin-facing API
# (this module, capabilities.py, core/models.py, PluginContext).
PLUGIN_API_VERSION = "1.0"


class PluginTier(StrEnum):
    """Core plugins ship with Majakka and are expected to be present;
    modular plugins are optional and may be bundled or third-party."""

    CORE = "core"
    MODULAR = "modular"


class PluginManifest(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    name: str
    version: str
    description: str = ""
    tier: PluginTier = PluginTier.MODULAR
    # Major.minor of PLUGIN_API_VERSION this plugin was written against.
    api_version: str = PLUGIN_API_VERSION
    author: str | None = None
    homepage: str | None = None
    # Other plugin ids that must be loaded first.
    requires: list[str] = Field(default_factory=list)
    # Pydantic model describing the plugin's config block (optional).
    config_schema: dict[str, Any] | None = None


@dataclass(slots=True)
class PluginContext:
    """Services core hands to each plugin. This is the plugin's whole view of
    the platform: plugins must not import core internals directly."""

    plugin_id: str
    config: dict[str, Any]
    secrets: SecretStore
    events: EventBus
    transports: TransportFactory
    logger: Any


class Plugin:
    """Base class for all plugins.

    Subclasses set ``manifest`` and implement any capability protocols. All
    lifecycle hooks are optional.
    """

    manifest: ClassVar[PluginManifest]

    def __init__(self, ctx: PluginContext) -> None:
        self.ctx = ctx

    async def setup(self) -> None:
        """Called once after load. Validate config, open clients, subscribe to events."""

    async def teardown(self) -> None:
        """Called on shutdown. Close connections, flush state."""

    def router(self) -> APIRouter | None:
        """Optional FastAPI router, mounted at ``/api/plugins/<id>``."""
        return None

    async def health(self) -> dict[str, Any]:
        """Plugin self-health, surfaced at ``/api/plugins``."""
        return {"status": "ok"}
