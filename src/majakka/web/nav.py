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
    external: bool = False  # opens in a new tab, outside the app shell

    def is_active(self, path: str) -> bool:
        if self.href == "/":
            return path == "/"
        return path == self.href or path.startswith(f"{self.href}/")


@dataclass(frozen=True)
class NavSection:
    label: str
    entries: tuple[NavItem, ...]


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
            NavItem("Authentication", "/settings/auth", "shield", Role.READ_WRITE),
            NavItem("Audit log", "/audit", "log", Role.READ_WRITE),
            NavItem("API docs", "/docs", "code", external=True),
        ),
    ),
)


def nav_for(principal: Principal) -> list[NavSection]:
    """The sections and entries this user's role can open."""
    role = principal.role_for()
    sections = (NavSection(s.label, tuple(i for i in s.entries if role >= i.role)) for s in NAV)
    return [s for s in sections if s.entries]
