"""Sidebar navigation: which entries a user sees and which one is active."""

from __future__ import annotations

from dataclasses import dataclass

from majakka.core.auth.models import Principal, Role


@dataclass(frozen=True)
class NavItem:
    label: str
    href: str
    icon: str  # a name in templates/_icons.html
    role: Role = Role.READ_ONLY

    def is_active(self, path: str) -> bool:
        if self.href == "/":
            return path == "/"
        return path == self.href or path.startswith(f"{self.href}/")


@dataclass(frozen=True)
class NavSection:
    label: str
    entries: tuple[NavItem, ...]


@dataclass(frozen=True)
class SettingsItem:
    label: str
    href: str  # this page and those below it belong to the section
    role: Role = Role.READ_WRITE


@dataclass(frozen=True)
class SettingsGroup:
    label: str
    entries: tuple[SettingsItem, ...]


# The menu inside Settings, which base.html draws on every page of a section. A
# new section is an entry here and a page at its address.
SETTINGS_NAV = (
    SettingsGroup("Basics", (SettingsItem("General", "/settings/general"),)),
    SettingsGroup(
        "Security",
        (
            SettingsItem("Authentication", "/settings/auth"),
            SettingsItem("Host keys", "/settings/host-keys", Role.READ_ONLY),
        ),
    ),
    SettingsGroup("Network", (SettingsItem("Reverse proxy", "/settings/proxy"),)),
)


NAV = (
    NavSection(
        "Operate",
        (
            NavItem("Dashboard", "/", "dashboard"),
            NavItem("Targets", "/targets", "server"),
            NavItem("Jobs", "/jobs", "activity"),
        ),
    ),
    NavSection(
        "System",
        (
            NavItem("Plugins", "/plugins", "plugin"),
            NavItem("Audit log", "/audit", "log", Role.READ_WRITE),
            NavItem("Settings", "/settings", "settings"),
        ),
    ),
)


def nav_for(principal: Principal) -> list[NavSection]:
    """The sections and entries this user's role can open."""
    role = principal.role_for()
    sections = (NavSection(s.label, tuple(i for i in s.entries if role >= i.role)) for s in NAV)
    return [s for s in sections if s.entries]


def settings_for(principal: Principal) -> list[SettingsGroup]:
    """The part of the Settings menu this user's role can open."""
    role = principal.role_for()
    groups = (
        SettingsGroup(g.label, tuple(i for i in g.entries if role >= i.role)) for g in SETTINGS_NAV
    )
    return [g for g in groups if g.entries]


def settings_section(groups: list[SettingsGroup], path: str) -> SettingsItem | None:
    """The section a page belongs to, if it is a settings page."""
    for group in groups:
        for item in group.entries:
            if path == item.href or path.startswith(f"{item.href}/"):
                return item
    return None
