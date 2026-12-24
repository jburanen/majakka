"""The links in a Links panel. Each user has their own, in their layout of the dashboard."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Annotated, Any
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, model_validator

MAX_LINKS = 100
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:(?!\d)", re.IGNORECASE)  # not the port in "nas:8080"


def web_address(value: str) -> str:
    """With https:// before it, if there is nothing. Raises ValueError."""
    value = value.strip()
    if not _SCHEME.match(value):
        value = f"https://{value.lstrip('/')}"
    if re.search(r"[\s\x00-\x1f\\\\]", value):
        raise ValueError("a link cannot have spaces or backslashes")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise ValueError("a link must start with https:// or http://")
    if not parts.hostname:
        raise ValueError("enter an address, such as https://example.com")
    if parts.username is not None or parts.password is not None:
        raise ValueError("leave the username and password out of the link")
    return value


@dataclass(frozen=True)
class LinkIcon:
    url: str
    mono: bool  # one shape, to draw in the colour of the text


@dataclass(frozen=True)
class IconSource:
    title: str
    site: str
    names: str  # address of the list of all icons, for the suggestions of links.js
    icon: str  # address of one, with {name} and {extension}
    mono: bool = False


# The browser gets everything from a public CDN, not Majakka.
_CDN = "https://cdn.jsdelivr.net"
ICON_SOURCES = {
    "mdi": IconSource(
        title="Material Design Icons",
        site="https://pictogrammers.com/library/mdi/",
        names=f"{_CDN}/npm/@mdi/svg@latest/meta.json",
        icon=f"{_CDN}/npm/@mdi/svg@latest/svg/{{name}}.svg",
        mono=True,
    ),
    "si": IconSource(
        title="Simple Icons",
        site="https://simpleicons.org/",
        names=f"{_CDN}/npm/simple-icons@latest/data/simple-icons.json",
        icon=f"{_CDN}/npm/simple-icons@latest/icons/{{name}}.svg",
        mono=True,
    ),
    "sh": IconSource(
        title="selfh.st/icons",
        site="https://selfh.st/icons/",
        names=f"{_CDN}/gh/selfhst/icons@main/index.json",
        icon=f"{_CDN}/gh/selfhst/icons@main/{{extension}}/{{name}}.{{extension}}",
    ),
}
_ICON = re.compile(r"(mdi|si|sh|my)-([a-z0-9-]+)(?:\.(svg|png|webp))?")
MY_ICONS = "/icons/my"  # the SVGs that users pasted or uploaded: see my_icons.py
# What there is of those: name -> (version, mono). Kept up to date by MyIcons.
_mine: dict[str, tuple[str, bool]] = {}


def set_my_icons(found: dict[str, tuple[str, bool]]) -> None:
    global _mine
    _mine = dict(found)


def icon_sources() -> dict[str, Any]:
    """The prefixes for icons.js, with the icons of users under "my"."""
    mine = {n: {"url": _my_url(n, v), "mono": mono} for n, (v, mono) in _mine.items()}
    return {
        **{prefix: asdict(source) for prefix, source in ICON_SOURCES.items()},
        "my": {"title": "Your own SVG icons", "site": "", "names": "", "icon": "", "known": mine},
    }


def _my_url(name: str, version: str) -> str:
    return f"{MY_ICONS}/{name}.svg?v={version}"


def link_icon(tag: str) -> LinkIcon | None:
    """The icon for a tag such as mdi-router, si-github, sh-proxmox or sh-proxmox.svg, the way
    Homepage writes them. ``None`` if it is not one."""
    found = _ICON.fullmatch(tag)
    if not found or (found[3] and found[1] != "sh"):
        return None
    if found[1] == "my":
        mine = _mine.get(found[2])
        return LinkIcon(_my_url(found[2], mine[0]), mono=mine[1]) if mine else None
    source = ICON_SOURCES[found[1]]
    url = source.icon.format(name=found[2], extension=found[3] or "png")
    return LinkIcon(url, mono=source.mono)


def icon_tag(value: str) -> str:
    """The name of an icon as it is kept, or empty. Raises ValueError."""
    value = value.strip().lower()
    if value and not link_icon(value):
        raise ValueError(
            "an icon is a name such as mdi-router, si-github, sh-proxmox.svg or one of your own"
        )
    return value


class Link(BaseModel):
    """A text, an icon, or both. One with only an icon is drawn as an icon, next to the
    others like it, as words in a line."""

    url: Annotated[str, Field(max_length=2000), AfterValidator(web_address)]
    text: str = Field(default="", max_length=100)
    note: str = Field(default="", max_length=200)  # below the text; for only an icon, its tooltip
    icon: Annotated[str, Field(max_length=100), AfterValidator(icon_tag)] = ""

    @model_validator(mode="after")
    def _text_or_icon(self) -> Link:
        if not self.text.strip() and not self.icon:
            raise ValueError("enter an icon, a title, or both")
        return self

    @property
    def image(self) -> LinkIcon | None:
        return link_icon(self.icon)

    @property
    def only_icon(self) -> bool:
        """Drawn as only its icon: it has no text, and its icon is there."""
        return not self.text.strip() and self.image is not None

    @property
    def name(self) -> str:
        """What it is called, for screen readers and tooltips: its text, or its address."""
        return self.text.strip() or urlsplit(self.url).hostname or self.url


def link_runs(links: list[Link]) -> list[list[Link]]:
    """The links of a panel in order, those with only an icon that are next to each other
    together: they go on one line, as words."""
    runs: list[list[Link]] = []
    for link in links:
        if link.only_icon and runs and runs[-1][0].only_icon:
            runs[-1].append(link)
        else:
            runs.append([link])
    return runs
