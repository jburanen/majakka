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
    also: tuple[str, ...] = ()  # other pages that belong to this entry

    def is_active(self, path: str) -> bool:
        if path in self.also:
            return True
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
    href: str


@dataclass(frozen=True)
class SettingsGroup:
    label: str
    entries: tuple[SettingsItem, ...]


# The menu inside the Settings page. A new section is an entry here, a route in
# system_routes and a template that extends settings/_layout.html.
SETTINGS_NAV = (
    SettingsGroup("Basics", (SettingsItem("General", "/settings/general"),)),
    SettingsGroup("Network", (SettingsItem("Reverse proxy", "/settings/proxy"),)),
)
SETTINGS = {i.href: i for g in SETTINGS_NAV for i in g.entries}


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
            NavItem("Host keys", "/host-keys", "key"),
            NavItem("Plugins", "/plugins", "plugin"),
            NavItem("Authentication", "/settings/auth", "shield", Role.READ_WRITE),
            NavItem("Audit log", "/audit", "log", Role.READ_WRITE),
            NavItem(
                "Settings",
                SETTINGS_NAV[0].entries[0].href,
                "settings",
                Role.READ_WRITE,
                also=tuple(SETTINGS),
            ),
        ),
    ),
)


def nav_for(principal: Principal) -> list[NavSection]:
    """The sections and entries this user's role can open."""
    role = principal.role_for()
    sections = (NavSection(s.label, tuple(i for i in s.entries if role >= i.role)) for s in NAV)
    return [s for s in sections if s.entries]
