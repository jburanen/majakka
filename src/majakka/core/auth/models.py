from __future__ import annotations

import time
from collections.abc import Iterable
from enum import IntEnum

from pydantic import AliasChoices, BaseModel, Field


class Role(IntEnum):
    """Global roles, ordered: a higher value includes every lower permission.

    The numbers are stored, for local users and in sessions. ADMINISTRATOR was called
    read-write before there were operators, and kept its number.
    """

    NONE = 0
    READ_ONLY = 10
    OPERATOR = 15  # day-to-day work: nothing that changes Majakka itself, or for all users
    ADMINISTRATOR = 20

    @property
    def label(self) -> str:
        return self.name.lower().replace("_", "-")

    @classmethod
    def from_label(cls, label: str) -> Role:
        for role in cls:
            if role.label == label:
                return role
        raise ValueError(f"unknown role {label!r}")


def _norm(group: str) -> str:
    return " ".join(group.split()).casefold()


class RoleMapping(BaseModel):
    """Maps identity-provider groups to roles.

    Entries match case-insensitively. For LDAP an entry can be a group's full
    DN or its name (CN). For OIDC/SAML it is whatever the groups claim carries.
    """

    read_only_groups: list[str] = Field(default_factory=list)
    operator_groups: list[str] = Field(default_factory=list)
    # Login methods saved before 0.2.1 have the old name.
    administrator_groups: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("administrator_groups", "read_write_groups"),
    )
    # Reserved for per-module RBAC (roadmap): {"<plugin id>": RoleMapping-like}.

    def resolve(self, groups: Iterable[str]) -> Role:
        member_of = {_norm(g) for g in groups if g}
        role = Role.NONE
        if member_of & {_norm(g) for g in self.read_only_groups}:
            role = max(role, Role.READ_ONLY)
        if member_of & {_norm(g) for g in self.operator_groups}:
            role = max(role, Role.OPERATOR)
        if member_of & {_norm(g) for g in self.administrator_groups}:
            role = max(role, Role.ADMINISTRATOR)
        return role


class Identity(BaseModel):
    """What a login method proves about a user, before role mapping."""

    username: str
    display_name: str = ""
    email: str = ""
    groups: list[str] = Field(default_factory=list)


class Principal(BaseModel):
    """The signed-in user, as stored in the session cookie.

    Groups are deliberately not stored: AD users can be in hundreds of groups,
    which would overflow the cookie. The role is resolved once, at login.
    """

    username: str
    display_name: str = ""
    email: str = ""  # as the login method told it, if it did
    role: Role
    provider: str  # "local" or "<type>:<provider id>"
    provider_name: str = ""
    auth_time: float = Field(default_factory=time.time)
    session_id: str = ""  # made at sign-in, so that this one session can be ended

    @property
    def given_name(self) -> str:
        """For where the full name does not fit. Login methods only supply that one, as
        "Alice Example" or "Example, Alice"."""
        last, comma, first = self.display_name.partition(",")
        words = (first if comma and first.strip() else last).split()
        return words[0] if words else self.username

    @property
    def key(self) -> str:
        """Who this is: the same name at two login methods is two people."""
        return f"{self.provider}/{self.username}"

    def role_for(self, module: str | None = None) -> Role:
        """Effective role, optionally for one module.

        Per-module RBAC is on the roadmap. Until then every module uses the
        global role. Authorization checks already pass the module id, so only
        this method needs to change.
        """
        return self.role

    def can_read(self, module: str | None = None) -> bool:
        return self.role_for(module) >= Role.READ_ONLY

    def can_write(self, module: str | None = None) -> bool:
        """Day-to-day work: hosts, jobs, workflows and what plugins do."""
        return self.role_for(module) >= Role.OPERATOR

    def can_administer(self, module: str | None = None) -> bool:
        """Change Majakka itself, or something for all users: settings, plugins, sign-in."""
        return self.role_for(module) >= Role.ADMINISTRATOR
