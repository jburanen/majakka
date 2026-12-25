"""Capability interfaces a plugin can implement.

Core discovers what a plugin can do by checking ``isinstance(plugin, Protocol)``
against these runtime-checkable protocols. New capability types are added here
(a core change); implementations live in plugins (modular).
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Protocol, runtime_checkable

from majakka.core.models import (
    HealthCheck,
    Host,
    Notification,
    PatchOptions,
    PatchResult,
    PendingUpdate,
)


class Capability(StrEnum):
    INVENTORY_SOURCE = "inventory_source"
    PATCH_PROVIDER = "patch_provider"
    HEALTH_CHECKER = "health_checker"
    NOTIFIER = "notifier"


@runtime_checkable
class InventorySource(Protocol):
    """Produces hosts: a static file, a hypervisor API, DHCP leases, ..."""

    async def discover(self) -> list[Host]: ...


@runtime_checkable
class PatchProvider(Protocol):
    """Knows how to list and apply updates on a class of host, using the
    platform's own tooling (apt, dnf, Windows Update, a vendor API, ...)."""

    async def supports(self, host: Host) -> bool:
        """Return True if this provider can manage the host (based on facts)."""
        ...

    async def check(self, host: Host) -> list[PendingUpdate]: ...

    async def apply(self, host: Host, options: PatchOptions) -> PatchResult: ...


@runtime_checkable
class HealthChecker(Protocol):
    async def run_checks(self, host: Host) -> list[HealthCheck]: ...


@runtime_checkable
class Notifier(Protocol):
    """Delivers notifications: by email, to a chat, as a push message, ... Core decides which
    notification goes to whom, see core/notifications.py; the plugin only delivers it. It
    declares how in ``PluginManifest.notifier``."""

    async def deliver(self, notification: Notification, to: Sequence[str]) -> None:
        """Deliver it to these addresses, of the kind that the manifest says: empty for a
        notifier with AddressKind.NONE. Raises ValueError, or ConnectionError, with a message
        for the user if it could not be delivered."""
        ...


CAPABILITY_PROTOCOLS: dict[Capability, type] = {
    Capability.INVENTORY_SOURCE: InventorySource,
    Capability.PATCH_PROVIDER: PatchProvider,
    Capability.HEALTH_CHECKER: HealthChecker,
    Capability.NOTIFIER: Notifier,
}
