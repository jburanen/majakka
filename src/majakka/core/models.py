"""Domain models shared between core and plugins.

These are part of the public plugin API: change them carefully and bump
``PLUGIN_API_VERSION`` in :mod:`majakka.core.plugins.base` on breaking changes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class TargetKind(StrEnum):
    HOST = "host"  # a general-purpose OS (Linux, Windows, BSD)
    HYPERVISOR = "hypervisor"  # Proxmox, ESXi, Hyper-V
    APPLIANCE = "appliance"  # NAS, firewall, switch, etc.
    CONTAINER_HOST = "container_host"  # Docker / k8s node
    SERVICE = "service"  # an application reachable over an API


class Connection(BaseModel):
    """How to reach a target. Contains references to secrets, never secrets."""

    transport: str = "ssh"  # ssh | https | winrm | plugin-defined
    address: str  # hostname or IP
    port: int | None = None
    username: str | None = None
    # Name of a secret resolved via SecretStore (e.g. "ssh_key_lab").
    credential_ref: str | None = None
    # False: connect over SSH whatever host key is presented (no protection
    # against another machine answering at this address).
    verify_host_key: bool = True
    options: dict[str, Any] = Field(default_factory=dict)


class Target(BaseModel):
    """Something Majakka watches and/or patches."""

    id: str
    name: str
    kind: TargetKind = TargetKind.HOST
    connection: Connection
    tags: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    # Facts discovered at runtime (os family, version, ...). Not persisted config.
    facts: dict[str, Any] = Field(default_factory=dict)
    # Which inventory source produced this target.
    source: str = "static"


class UpdateSeverity(StrEnum):
    SECURITY = "security"
    BUGFIX = "bugfix"
    ENHANCEMENT = "enhancement"
    UNKNOWN = "unknown"


class PendingUpdate(BaseModel):
    package: str
    current_version: str | None = None
    available_version: str | None = None
    severity: UpdateSeverity = UpdateSeverity.UNKNOWN
    requires_reboot: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class PatchOptions(BaseModel):
    dry_run: bool = False
    security_only: bool = False
    allow_reboot: bool = False
    packages: list[str] | None = None  # None = all pending


class PatchResult(BaseModel):
    target_id: str
    success: bool
    applied: list[PendingUpdate] = Field(default_factory=list)
    reboot_required: bool = False
    rebooted: bool = False
    output: str = ""
    error: str | None = None


class HealthStatus(StrEnum):
    OK = "ok"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class HealthCheck(BaseModel):
    target_id: str
    check: str
    status: HealthStatus
    message: str = ""
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metrics: dict[str, float] = Field(default_factory=dict)


class ToastLevel(StrEnum):
    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"


class Event(BaseModel):
    """Something that happened. Published on the event bus; notifiers subscribe."""

    type: str  # e.g. "job.completed", "patch.failed", "target.unreachable"
    source: str  # "core" or a plugin id
    target_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
