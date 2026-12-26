"""Domain models shared between core and plugins.

These are part of the public plugin API: change them carefully and bump
``PLUGIN_API_VERSION`` in :mod:`majakka.core.plugins.base` on breaking changes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Connection(BaseModel):
    """How to reach a host. Contains references to secrets, never secrets."""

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


DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


class MaintenanceScope(StrEnum):
    REBOOTS = "reboots"  # only restarts of the host wait for the window
    ALL = "all"  # every job that changes the host does, not those that only read


class MaintenanceWindow(BaseModel):
    """When a host may be restarted, or worked on, in Majakka's time zone. See
    core/maintenance.py, and ctx.may_reboot() for plugins (since plugin API 8.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    days: list[int]  # that it starts on: 0 for Monday to 6 for Sunday
    start: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")  # "02:00"
    end: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")  # before start: on the next day
    applies_to: MaintenanceScope = MaintenanceScope.REBOOTS

    @field_validator("days")
    @classmethod
    def _days(cls, value: list[int]) -> list[int]:
        if not value:
            raise ValueError("choose at least one for the maintenance window")
        if any(d not in range(7) for d in value):
            raise ValueError("0 for Monday to 6 for Sunday")
        return sorted(set(value))


class Host(BaseModel):
    """A system with an OS that Majakka connects to."""

    id: str
    name: str
    os_type: str = "linux"  # the id of an OSTypeSpec: linux, windows or from a plugin
    connection: Connection  # made from the settings, for transports
    ping: bool = False  # check regularly whether it answers
    tags: list[str] = Field(default_factory=list)
    # Ids of plugins chosen on the host. Others use it because it has their tag.
    plugins: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    # Where it is, as entered: free text, such as "Springfield, IL", "37.77, -122.42", an airport
    # code or a plus code (since plugin API 7.19). Empty if not given.
    location: str = ""
    # None: no limits. Ask ctx.may_reboot() instead of reading it (since plugin API 8.1).
    maintenance: MaintenanceWindow | None = None
    # The values of the OS type's fields. Secret fields are in secret_refs instead:
    # field name -> the name to pass to ctx.secrets.get().
    settings: dict[str, Any] = Field(default_factory=dict)
    secret_refs: dict[str, str] = Field(default_factory=dict)
    # What was last found out about it, see facts.py. An inventory source can add others.
    facts: dict[str, Any] = Field(default_factory=dict)
    # Which inventory source produced this host.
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
    host_id: str
    success: bool
    applied: list[PendingUpdate] = Field(default_factory=list)
    reboot_required: bool = False
    rebooted: bool = False
    # It was to be restarted, but its maintenance window is closed (since plugin API 8.1).
    reboot_held: bool = False
    output: str = ""
    error: str | None = None


class HealthStatus(StrEnum):
    OK = "ok"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


class HealthCheck(BaseModel):
    host_id: str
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

    type: str  # e.g. "job.completed", "patch.failed", "host.unreachable"
    source: str  # "core" or a plugin id
    host_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Urgency(StrEnum):
    """How much a notification matters: notifiers can show it, such as by colour or priority."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class Notification(BaseModel):
    """What a notifier delivers: made by core from an event, see core/notifications.py."""

    event_type: str  # such as "job.failed"
    title: str  # one line, such as "Job failed: Check for updates"
    body: str = ""  # plain text, a few lines
    urgency: Urgency = Urgency.INFO
    link: str = ""  # the full address of the page in Majakka that it is about, if any
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
