"""Sidebar navigation: which entries a user sees and which one is active."""

from __future__ import annotations

from dataclasses import dataclass

from majakka.core.auth.models import Principal, Role
from majakka.core.plugins.base import PluginManifest


@dataclass(frozen=True)
class NavItem:
    label: str
    href: str
    icon: str  # a name in templates/_icons.html
    role: Role = Role.READ_ONLY
    plugin: PluginManifest | None = None  # draw this plugin's icon instead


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
        (SettingsItem("Authentication", "/settings/auth"),),
    ),
    SettingsGroup("Network", (SettingsItem("Reverse proxy", "/settings/proxy"),)),
)


NAV = (
    NavSection(
        "Operate",
        (
            NavItem("Dashboard", "/", "dashboard"),
            NavItem("Hosts", "/hosts", "server"),
            NavItem("Workflows", "/workflows", "workflow"),
            NavItem("Jobs", "/jobs", "activity"),
            NavItem("Activity log", "/activity", "history"),
        ),
    ),
    NavSection(
        "System",
        (
            NavItem("Plugins", "/plugins", "plugin"),
            NavItem("Audit log", "/audit", "log", Role.READ_WRITE),
            NavItem("Settings", "/settings", "settings", Role.READ_WRITE),
        ),
    ),
)


def nav_for(principal: Principal, manifests: list[PluginManifest]) -> list[NavSection]:
    """The sections and entries this user's role can open, with those of plugins."""
    role = principal.role_for()
    first, *rest = (NavSection(s.label, tuple(i for i in s.entries if role >= i.role)) for s in NAV)
    added = tuple(
        NavItem(m.short_name, f"/plugins/{m.id}", "plugin", plugin=m)
        for m in sorted(manifests, key=lambda m: m.short_name.lower())
        if m.sidebar and principal.can_read(m.id)
    )
    return [s for s in (first, NavSection("Plugin pages", added), *rest) if s.entries]


def active_item(nav: list[NavSection], path: str) -> NavItem | None:
    """The entry a page belongs to: the one with the longest matching address, as
    /plugins/apt is below /plugins."""
    items = [i for s in nav for i in s.entries]
    found = [
        i for i in items if path == i.href or (i.href != "/" and path.startswith(f"{i.href}/"))
    ]
    return max(found, key=lambda i: len(i.href), default=None)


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
