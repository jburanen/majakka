"""Sidebar navigation: which entries a user sees, in what order, and which one is active.

Each user can change the order and hide entries, except the dashboard (first) and the System
section (last). Entries stay in their section. The page of a plugin is hidden for all users, see
PluginSwitch.show(), so only those who may change that see the hidden ones when they edit.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from majakka.core.auth.models import Principal, Role
from majakka.core.plugins.base import PluginManifest


@dataclass(frozen=True)
class NavItem:
    label: str
    href: str
    icon: str  # a name in templates/_icons.html
    role: Role = Role.READ_ONLY
    plugin: PluginManifest | None = None  # draw this plugin's icon instead
    short: str = ""  # majakka.js shows this if the label does not fit
    hidden: bool = False  # only there while the user edits the sidebar
    usually_hidden: bool = False  # until the user shows it, see SHOWN
    tabs: tuple[NavItem, ...] = ()  # of a category: its plugins, see categories.py


@dataclass(frozen=True)
class NavSection:
    label: str
    entries: tuple[NavItem, ...]
    key: str = ""  # for the sections whose entries can move


HOME = "/"
OPERATE, PLUGINS = "operate", "plugins"
CATEGORIES = "categories"  # in place of PLUGINS for users who chose that, see categories.py
HIDDEN = "hidden"  # in an Order, next to the sections: what the user hid, except plugins
SHOWN = "shown"  # also in an Order: the entries hidden at first that the user showed
Order = Mapping[str, list[str]]  # the key of a section -> the addresses in it


@dataclass(frozen=True)
class SettingsItem:
    label: str
    href: str  # this page and those below it belong to the section
    role: Role = Role.ADMINISTRATOR


@dataclass(frozen=True)
class SettingsGroup:
    label: str
    entries: tuple[SettingsItem, ...]


# The menu inside Settings, which base.html draws on every page of a section. A
# new section is an entry here and a page at its address.
SETTINGS_NAV = (
    SettingsGroup(
        "Basics",
        (
            SettingsItem("General", "/settings/general"),
            SettingsItem("Organization", "/settings/organization"),
        ),
    ),
    SettingsGroup(
        "Logging",
        (
            SettingsItem("Logs and jobs", "/settings/logging"),
            SettingsItem("Notifications", "/settings/notifications"),
            SettingsItem("Syslog", "/settings/syslog"),
        ),
    ),
    SettingsGroup(
        "Security",
        (
            SettingsItem("Authentication", "/settings/auth"),
            SettingsItem("Host credentials", "/settings/domain-accounts", Role.OPERATOR),
            SettingsItem("HTTPS", "/settings/https"),
            SettingsItem("Reverse proxy", "/settings/proxy"),
        ),
    ),
)
ACCOUNT = "/account"
# The same, for the settings of the signed-in user, opened from their name in the sidebar. Every
# user has them all, whatever their role.
ACCOUNT_NAV = (
    SettingsGroup(
        "You",
        (
            SettingsItem("Profile", f"{ACCOUNT}/profile", Role.READ_ONLY),
            SettingsItem("Personalization", f"{ACCOUNT}/personalization", Role.READ_ONLY),
            SettingsItem("Notifications", f"{ACCOUNT}/notifications", Role.READ_ONLY),
        ),
    ),
    SettingsGroup("Privacy", (SettingsItem("Your data", f"{ACCOUNT}/data", Role.READ_ONLY),)),
)


NAV = (
    NavSection(
        "Operate",
        (
            NavItem("Dashboard", "/", "dashboard"),
            NavItem("Hosts", "/hosts", "server"),
            NavItem("Map", "/map", "map", usually_hidden=True),
            NavItem("Topology", "/topology", "topology"),
            NavItem("Workflows", "/workflows", "workflow"),
            NavItem("Jobs", "/jobs", "activity"),
        ),
        OPERATE,
    ),
    NavSection(
        "System",
        (
            NavItem("Plugins", "/plugins", "plugin"),
            NavItem("Logs", "/logs", "history"),
            NavItem("Settings", "/settings", "settings", Role.OPERATOR),
        ),
    ),
)


def nav_for(
    principal: Principal,
    manifests: list[PluginManifest],
    order: Order | None = None,
    hidden: Collection[str] = (),
) -> list[NavSection]:
    """The sections and entries this user's role can open, with those of plugins, in the
    order they chose. What is not in ``order`` yet comes after what is. ``hidden``: the ids of
    plugins."""
    own_hidden, own_shown = (order or {}).get(HIDDEN, []), (order or {}).get(SHOWN, [])
    role = principal.role_for()
    first, *rest = (
        NavSection(s.label, tuple(i for i in s.entries if role >= i.role), s.key) for s in NAV
    )
    added = tuple(
        NavItem(
            m.long_name,
            f"/plugins/{m.id}",
            "plugin",
            plugin=m,
            short=m.short_name,
            hidden=m.id in hidden,
        )
        for m in sorted(manifests, key=lambda m: m.long_name.lower())
        if m.sidebar
        and principal.can_read(m.id)
        and (m.id not in hidden or principal.can_administer())
    )
    home = tuple(i for i in first.entries if i.href == HOME)
    rest_of_first = [
        replace(i, hidden=i.href in own_hidden or (i.usually_hidden and i.href not in own_shown))
        for i in first.entries
        if i.href != HOME
    ]
    sections = [
        NavSection(first.label, (*home, *in_order(rest_of_first, order, OPERATE)), OPERATE),
        NavSection("Plugins", in_order(added, order, PLUGINS), PLUGINS),
    ]
    return [s for s in (*sections, *rest) if s.entries]


# A part of the host name, as GitLab and Forgejo also run on people's own servers.
SOURCE_SITES = (
    ("github", "github", "GitHub"),
    ("gitlab", "gitlab", "GitLab"),
    ("bitbucket", "bitbucket", "Bitbucket"),
    ("codeberg", "codeberg", "Codeberg"),
)


def in_order(items: Iterable[NavItem], order: Order | None, key: str) -> tuple[NavItem, ...]:
    place = {href: n for n, href in enumerate((order or {}).get(key, []))}
    return tuple(sorted(items, key=lambda i: place.get(i.href, len(place))))


def new_order(nav: list[NavSection], wanted: Order, saved: Order) -> dict[str, list[str]]:
    """What to store: the entries of each section that were named, and those that the user
    does not have now, such as the page of a plugin that is off."""
    found = {key: list(saved.get(key, [])) for key in (OPERATE, PLUGINS, CATEGORIES)}
    for section in nav:
        if section.key:
            mine = {i.href for i in section.entries} - {HOME}
            named = [h for h in dict.fromkeys(wanted.get(section.key, [])) if h in mine]
            hidden = [h for h in found[section.key] if h not in mine]
            found[section.key] = named + hidden
    return found


def new_visibility(
    nav: list[NavSection], shown: Mapping[str, bool], saved: Order
) -> dict[str, list[str]]:
    """What to store under HIDDEN and SHOWN, after the user showed or hid some entries: those
    hidden at first that they showed under SHOWN, the others that they hid under HIDDEN."""
    can_hide = {
        i.href: i.usually_hidden
        for s in nav
        if s.key
        for i in s.entries
        if i.href != HOME and i.plugin is None
    }
    changed = {href: on for href, on in shown.items() if href in can_hide}
    hidden = {href for href in saved.get(HIDDEN, []) if href not in changed}
    showing = {href for href in saved.get(SHOWN, []) if href not in changed}
    for href, on in changed.items():
        if can_hide[href] and on:
            showing.add(href)
        elif not can_hide[href] and not on:
            hidden.add(href)
    return {HIDDEN: sorted(hidden), SHOWN: sorted(showing)}


def source_site(url: str) -> tuple[str, str]:
    """The icon and the name of the site that has the source of a plugin."""
    host = (urlsplit(url).hostname or "").lower()
    for part, icon, name in SOURCE_SITES:
        if part in host:
            return icon, name
    return "repository", host


@dataclass(frozen=True)
class Crumb:
    label: str
    href: str


def back_to(nav: list[NavSection], address: str) -> Crumb | None:
    """The page a user came from, to go back to: ``address`` is from a link, so anyone can
    write it. It has to be an entry of the sidebar, with its search or filters, or the page
    of a plugin about one host."""
    try:
        given = urlsplit(address)
    except ValueError:
        return None
    if given.scheme or given.netloc or len(address) > 1000:
        return None
    for item in (i for s in nav for i in s.entries):
        about_host = item.plugin and given.path.startswith(f"{item.href}/hosts/")
        if about_host:
            return Crumb(item.label, given.path)
        if given.path == item.href:
            return Crumb(item.label, item.href + (f"?{given.query}" if given.query else ""))
    return None


def active_item(nav: list[NavSection], path: str) -> NavItem | None:
    """The entry a page belongs to: the one with the longest matching address, as
    /plugins/apt is below /plugins."""
    if path.startswith("/dashboards/"):
        path = HOME
    items = [i for s in nav for i in s.entries]
    found = [
        i for i in items if path == i.href or (i.href != "/" and path.startswith(f"{i.href}/"))
    ]
    return max(found, key=lambda i: len(i.href), default=None)


def settings_for(principal: Principal, path: str = "") -> list[SettingsGroup]:
    """The part of the Settings menu this user's role can open. Below ACCOUNT: the menu of
    their own settings."""
    role = principal.role_for()
    menu = ACCOUNT_NAV if is_account(path) else SETTINGS_NAV
    groups = (SettingsGroup(g.label, tuple(i for i in g.entries if role >= i.role)) for g in menu)
    return [g for g in groups if g.entries]


def is_account(path: str) -> bool:
    return path == ACCOUNT or path.startswith(f"{ACCOUNT}/")


def settings_section(groups: list[SettingsGroup], path: str) -> SettingsItem | None:
    """The section a page belongs to, if it is a settings page."""
    for group in groups:
        for item in group.entries:
            if path == item.href or path.startswith(f"{item.href}/"):
                return item
    return None
