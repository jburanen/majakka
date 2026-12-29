"""The other view of the plugins in the sidebar: what they are for, in place of the plugins
themselves. The plugins of the one that is open are tabs at the top of the page.

A category is a capability of plugins (core/plugins/capabilities.py). Each user chooses the view
under Personalization.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from fastapi import Request

from majakka.core.plugins.capabilities import CAPABILITIES, Capability
from majakka.web.nav import (
    CATEGORIES,
    HIDDEN,
    PLUGINS,
    NavItem,
    NavSection,
    Order,
    active_item,
    in_order,
)

ADDRESS = "/categories"
OPENED = "plugin_category"  # in the session: the one that the user opened last
# How each is called in the sidebar, if not by its own name, and its icon in _icons.html.
_LOOKS: dict[Capability, tuple[str, str]] = {
    Capability.PATCHING: ("", "upgrade"),
    Capability.DHCP: ("DHCP", "cat_dhcp"),
    Capability.DNS: ("DNS", "globe"),
    Capability.PROXY: ("", "cat_proxy"),
    Capability.VIRTUALIZATION: ("", "cat_layers"),
    Capability.CONTAINERS: ("", "cat_box"),
    Capability.WEB_SERVER: ("Web servers", "cat_window"),
    Capability.NETWORKING: ("", "cat_network"),
    Capability.BACKUP: ("Backups", "cat_archive"),
    Capability.AUTHENTICATION: ("", "key"),
    Capability.MONITORING: ("", "cat_gauge"),
    Capability.STORAGE: ("", "cat_storage"),
    Capability.FIREWALL: ("Firewalls", "barrier"),
    Capability.SECRETS: ("", "cat_lock"),
    Capability.HOME_AUTOMATION: ("", "cat_home"),
    Capability.SOURCE_CONTROL: ("", "repository"),
    Capability.CERTIFICATES: ("", "cat_certificate"),
    Capability.MAJAKKA_AUTH: ("Majakka sign-in", "key"),
    Capability.MAJAKKA_NOTIFIER: ("Majakka notifications", "bell"),
    Capability.MAJAKKA_HOSTS: ("Majakka hosts", "server"),
}


def address(capability: Capability) -> str:
    return f"{ADDRESS}/{capability.value.replace(' ', '-').replace('.', '-')}"


def by_category(nav: list[NavSection], order: Order | None = None) -> list[NavSection]:
    """The same sidebar, with the categories of the plugins that ``nav`` shows in their place."""
    return [_categories(s.entries, order) if s.key == PLUGINS else s for s in nav]


def _categories(plugins: Collection[NavItem], order: Order | None) -> NavSection:
    hidden = (order or {}).get(HIDDEN, [])
    found = []
    for capability in CAPABILITIES:
        tabs = tuple(
            p for p in plugins if p.plugin and not p.hidden and capability in p.plugin.capabilities
        )
        if tabs:
            label, icon = _LOOKS[capability]
            href = address(capability)
            found.append(
                NavItem(
                    label or capability.value.capitalize(),
                    href,
                    icon,
                    hidden=href in hidden,
                    tabs=tabs,
                )
            )
    found.sort(key=lambda i: i.label.lower())
    return NavSection("Plugins", in_order(found, order, CATEGORIES), CATEGORIES)


@dataclass(frozen=True)
class Place:
    """Where a page is in the sidebar: its entry, and the tabs of that with the one it is in."""

    entry: NavItem | None
    tabs: tuple[NavItem, ...] = ()
    tab: NavItem | None = None


def place(nav: list[NavSection], shown: list[NavSection], path: str, opened: str) -> Place:
    """``nav`` has the plugins, ``shown`` is what the user sees. A plugin can be in more than one
    category: then it is in the one that the user ``opened`` last, or else in the first."""
    item = active_item(nav, path)
    if item is None or item.plugin is None or shown is nav:
        return Place(item)
    having = [i for s in shown for i in s.entries if item in i.tabs]
    having.sort(key=lambda i: (i.href != opened, i.hidden))
    if not having:
        return Place(None)
    entry = having[0]
    return Place(entry, entry.tabs if len(entry.tabs) > 1 else (), item)


def opened(request: Request) -> str:
    return str(request.session.get(OPENED, ""))
