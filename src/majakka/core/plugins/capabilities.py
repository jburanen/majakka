"""What plugins are for, and the interfaces they can implement.

Each plugin declares its capabilities in its manifest. Some come with a protocol, through which
core uses the plugin. New capabilities and protocols are added here (a core change);
implementations live in plugins (modular).
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from majakka.core.models import (
    HealthCheck,
    Host,
    Notification,
    PatchOptions,
    PatchResult,
    PendingUpdate,
)

if TYPE_CHECKING:
    from majakka.core.plugins.panels import ActionResult


class Capability(StrEnum):
    """What a plugin is for: ``PluginManifest.capabilities`` names at least one. Users see them
    on the Plugins page, and can show only the plugins with the same one."""

    PATCHING = "patching"
    DHCP = "dhcp"
    DNS = "dns"
    PROXY = "proxy"
    VIRTUALIZATION = "virtualization"
    CONTAINERS = "containers"
    WEB_SERVER = "web server"
    NETWORKING = "networking"
    BACKUP = "backup"
    AUTHENTICATION = "authentication"
    MONITORING = "monitoring"
    STORAGE = "storage"
    FIREWALL = "firewall"
    SECRETS = "secrets"
    HOME_AUTOMATION = "home automation"
    SOURCE_CONTROL = "source control"
    CERTIFICATES = "certificates"
    # Those that add something to Majakka itself.
    MAJAKKA_AUTH = "majakka.auth"
    MAJAKKA_NOTIFIER = "majakka.notifier"
    MAJAKKA_HOSTS = "majakka.hosts"


# For the hints on the Plugins page. docs/plugins.md lists them too: a test compares the names.
CAPABILITIES: dict[Capability, str] = {
    Capability.PATCHING: "Finds and installs updates on hosts",
    Capability.DHCP: "Manages DHCP servers, scopes or reservations",
    Capability.DNS: "Manages DNS zones or records",
    Capability.PROXY: "Manages proxies and reverse proxies",
    Capability.VIRTUALIZATION: "Manages hypervisors and virtual machines",
    Capability.CONTAINERS: "Manages containers",
    Capability.WEB_SERVER: "Manages web servers and the sites on them",
    Capability.NETWORKING: "Manages switches, routers or other parts of the network",
    Capability.BACKUP: "Makes, checks or restores backups",
    Capability.AUTHENTICATION: "Manages directories or identity providers",
    Capability.MONITORING: "Checks the health or state of systems",
    Capability.STORAGE: "Manages storage, such as a NAS, pools or shares",
    Capability.FIREWALL: "Manages firewalls and their rules",
    Capability.SECRETS: "Manages or reads password and secret stores",
    Capability.HOME_AUTOMATION: "Manages smart home systems",
    Capability.SOURCE_CONTROL: "Manages code repositories and their hosts",
    Capability.CERTIFICATES: "Manages TLS certificates, or watches when they expire",
    Capability.MAJAKKA_AUTH: "Adds ways to sign in to Majakka",
    Capability.MAJAKKA_NOTIFIER: "Delivers Majakka's notifications",
    Capability.MAJAKKA_HOSTS: "Adds hosts to Majakka's inventory",
}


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


@runtime_checkable
class UpdateBackups(Protocol):
    """A plugin with an action that has ``backs_up`` implements this to make those backups before
    updates too (since plugin API 9.7). Without it, core only does that if the user asks for it."""

    def backs_up_before_updates(self) -> bool:
        """Whether to do that, by the settings of the plugin. Users can choose otherwise for each
        job, and each step of a workflow. Return quickly."""
        ...


@runtime_checkable
class BackupProvider(UpdateBackups, Protocol):
    """Makes backups that core can ask for, such as snapshots of virtual machines (since plugin API
    8.6). Before a job installs updates on a host, core asks for one of each linked item that is
    that host, see linked.py. Not required of plugins with Capability.BACKUP."""

    async def back_up(self, host: Host, item: str) -> ActionResult:
        """Make one, and wait until it is there. ``item`` is the id of a LinkedItem that the plugin
        gave for ``host``. If it fails, the updates are not installed. If
        this item cannot have one at all, return ``ok=True`` and say so in the message."""
        ...


@runtime_checkable
class RebootProvider(Protocol):
    """Restarts its linked items from outside, such as a virtual machine through its hypervisor
    (since plugin API 9.6). The drawer to reboot a host that is one of them offers it next to a
    reboot by Majakka itself, which needs a login for the host. Not tied to a capability."""

    async def reboot_item(self, host: Host, item: str) -> ActionResult:
        """Restart it in an orderly way, and wait until that is done. ``item`` is the id of a
        LinkedItem that the plugin gave for ``host``. Core has checked the maintenance windows."""
        ...


# Core uses plugins with these through a protocol, so a plugin that declares one implements its
# protocol, and the other way around. The others only say what the plugin is for.
CAPABILITY_PROTOCOLS: dict[Capability, type] = {
    Capability.PATCHING: PatchProvider,
    Capability.MAJAKKA_NOTIFIER: Notifier,
    Capability.MAJAKKA_HOSTS: InventorySource,
}
