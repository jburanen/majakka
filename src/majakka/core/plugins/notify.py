"""What plugins declare about notifications: the events they publish, and, for a notifier, the
addresses it delivers to. Core decides who gets which notification, see core/notifications.py.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from majakka.core.models import Urgency

EVENT_TYPE = r"^[a-z]+(-[a-z]+)*\.[a-z]+(_[a-z]+)*$"  # "<area>.<what>", as "apt.updates"


class EventSpec(BaseModel):
    """An event that users can be notified of. A plugin publishes it on ``ctx.events`` as an
    Event whose type starts with its short name, with ``data["title"]`` and, if it likes,
    ``data["body"]``, ``data["link"]`` (a path in Majakka, such as /plugins/apt) and
    ``data["key"]``, what makes two events the same for ``throttle_seconds``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = Field(pattern=EVENT_TYPE, max_length=64)
    label: str = Field(min_length=1, max_length=80)  # such as "Updates are available"
    description: str = ""
    urgency: Urgency = Urgency.INFO
    # Only operators and administrators get it: those who can change things.
    writers_only: bool = False
    # Only administrators get it, as for failed sign-ins (since 8.0).
    admin_only: bool = False
    # Not more often than this for the same key: 0 for always.
    throttle_seconds: int = Field(default=0, ge=0, le=86_400)


class AddressKind(StrEnum):
    """What a notifier delivers to."""

    EMAIL = "email"  # an email address; for a user, the one in their profile
    TEXT = "text"  # what the notifier needs, such as a topic: users enter their own
    NONE = "none"  # nothing: it has one place, such as a chat channel, set in its settings


class NotifierSpec(BaseModel):
    """How a notifier plugin delivers: in PluginManifest.notifier."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str = Field(min_length=1, max_length=40)  # what users choose, such as "Email"
    address: AddressKind = AddressKind.EMAIL
    address_label: str = Field(default="", max_length=40)  # for TEXT, such as "Topic"
    address_help: str = Field(default="", max_length=300)

    @property
    def personal(self) -> bool:
        """Whether it can deliver to each user on their own."""
        return self.address is not AddressKind.NONE
