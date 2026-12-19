"""Capability interfaces a plugin can implement.

Core discovers what a plugin can do by checking ``isinstance(plugin, Protocol)``
against these runtime-checkable protocols. New capability types are added here
(a core change); implementations live in plugins (modular).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol, runtime_checkable

from majakka.core.models import (
    Event,
    HealthCheck,
    Host,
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
    async def notify(self, event: Event) -> None: ...


CAPABILITY_PROTOCOLS: dict[Capability, type] = {
    Capability.INVENTORY_SOURCE: InventorySource,
    Capability.PATCH_PROVIDER: PatchProvider,
    Capability.HEALTH_CHECKER: HealthChecker,
    Capability.NOTIFIER: Notifier,
}
