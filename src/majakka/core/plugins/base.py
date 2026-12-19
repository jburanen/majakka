"""Plugin base class and manifest.

A plugin is a Python class subclassing :class:`Plugin`, registered through the
``majakka.plugins`` entry-point group (or dropped into the plugins directory).
It declares a :class:`PluginManifest` and implements one or more capability
interfaces from :mod:`majakka.core.plugins.capabilities`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from pydantic import BaseModel, Field, model_validator

from majakka.core.models import Target, ToastLevel
from majakka.core.plugins.kinds import TargetKindSpec
from majakka.core.plugins.panels import ActionResult, PanelContent, PanelSpec

if TYPE_CHECKING:
    from fastapi import APIRouter

    from majakka.core.events import EventBus
    from majakka.core.secrets import SecretStore
    from majakka.core.transport import TransportFactory

# Bump the major number on any breaking change to the plugin-facing API
# (this module, capabilities.py, kinds.py, panels.py, core/models.py, PluginContext),
# and the minor number when something is added.
PLUGIN_API_VERSION = "3.1"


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
    # Dashboard panels this plugin offers; leave empty for none.
    panels: list[PanelSpec] = Field(default_factory=list)
    # Kinds of targets this plugin adds, next to Linux and Windows.
    target_kinds: list[TargetKindSpec] = Field(default_factory=list)
    # True: the plugin works with targets, so users can choose it on a target or
    # give it tags. Required for patch providers and health checkers.
    uses_targets: bool = False
    # Targets with this tag are the plugin's until the user sets other tags.
    suggested_tag: str | None = Field(default=None, pattern=r"^[^,\s]{1,64}$")

    @model_validator(mode="after")
    def _unique_panels(self) -> PluginManifest:
        if len({p.id for p in self.panels}) != len(self.panels):
            raise ValueError("panel ids must be unique within a plugin")
        if len({k.id for k in self.target_kinds}) != len(self.target_kinds):
            raise ValueError("target kind ids must be unique within a plugin")
        if self.suggested_tag and not self.uses_targets:
            raise ValueError("suggested_tag needs uses_targets")
        return self


class ToastSender(Protocol):
    def __call__(
        self, message: str, *, level: ToastLevel = ToastLevel.INFO, persistent: bool = False
    ) -> object: ...


def _no_toast(
    message: str, *, level: ToastLevel = ToastLevel.INFO, persistent: bool = False
) -> None:
    """Used where there is no web UI, such as in a plugin's own tests."""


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
    # Show a short message to every signed-in user who can see this plugin.
    toast: ToastSender = _no_toast
    # The targets this plugin is to use now. Still empty during setup().
    targets: Callable[[], list[Target]] = list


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

    async def panel(self, panel_id: str) -> PanelContent:
        """Content of one of the dashboard panels declared in the manifest.

        Called each time a user's dashboard loads the panel, so return quickly:
        show data the plugin already has rather than contacting hosts.
        """
        raise NotImplementedError

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """A user with read-write access pressed a button in a panel.

        ``action`` is one the panel declared. ``params`` comes from the
        browser: check it. Start long work in the background and return.
        """
        raise NotImplementedError

    async def health(self) -> dict[str, Any]:
        """Plugin self-health, surfaced at ``/api/plugins``."""
        return {"status": "ok"}
