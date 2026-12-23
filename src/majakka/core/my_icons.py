"""Icons that users pasted or uploaded as SVG, for every field that takes the name of an icon.
They are shared by all users, and named ``my-<name>``, next to the icons of ``links.py``. An icon
is only ever added, never replaced, so nobody can change what another user's link shows."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from majakka.core import links
from majakka.core.db import Database
from majakka.core.logbook import AuditLog

SETTING = "my_icons"  # name -> {"svg": the text, "mono": bool}
MAX_SIZE = 100_000  # characters of one icon
MAX_ICONS = 500
# Elements that run code, or show other pages or media.
_BANNED = {"script", "foreignobject", "iframe", "object", "embed", "audio", "video", "handler"}
_COLOR_PROPS = ("fill", "stroke", "stop-color", "color")
_NOT_A_COLOUR = {"", "none", "transparent", "currentcolor", "inherit", "initial", "unset"}


@dataclass(frozen=True)
class MyIcon:
    svg: str
    mono: bool  # one colour: drawn in the colour of the text, as mdi and si icons are

    @property
    def version(self) -> str:
        return hashlib.sha256(self.svg.encode()).hexdigest()[:10]


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1].lower()


def check_svg(text: str) -> MyIcon:
    """The icon, if the text is a safe SVG. Raises ValueError with a message for the user."""
    text = text.strip().removeprefix("\ufeff")
    if not text:
        raise ValueError("The SVG is empty.")
    if len(text) > MAX_SIZE:
        raise ValueError(f"An SVG icon has up to {MAX_SIZE // 1000} kB.")
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.IGNORECASE):
        raise ValueError("The SVG cannot have a DOCTYPE or entities.")
    try:
        root = ET.fromstring(text)  # noqa: S314 - DOCTYPE and entities are refused above
    except ET.ParseError as exc:
        raise ValueError(f"That is not an SVG: {exc}.") from exc
    if _local(root.tag) != "svg":
        raise ValueError("That is not an SVG: it does not start with <svg>.")
    colours: set[str] = set()
    for el in root.iter():
        tag = _local(el.tag)
        if tag in _BANNED:
            raise ValueError(f"The SVG cannot have <{tag}> in it.")
        for name, value in el.attrib.items():
            attr, value = _local(name), value.strip()
            if attr.startswith("on"):
                raise ValueError("The SVG cannot run scripts.")
            if attr == "href" and not value.startswith("#"):
                if not (tag == "image" and value.startswith("data:image/")):
                    raise ValueError("The SVG cannot link to other files.")
            if attr in _COLOR_PROPS:
                colours.add(value.lower())
        styles = [el.attrib.get("style", "")] + ([el.text or ""] if tag == "style" else [])
        for style in styles:
            low = style.lower()
            if "@import" in low or "javascript:" in low or re.search(r"url\(\s*['\"]?(?!#)", low):
                raise ValueError("The SVG cannot load other files in its styles.")
            for _prop, value in re.findall(
                r"(?<![\w-])(fill|stroke|stop-color|color)\s*:\s*([^;}]+)", low
            ):
                colours.add(value.strip().removesuffix("!important").strip())
    used = colours - _NOT_A_COLOUR
    return MyIcon(svg=text, mono=len(used) <= 1)


def icon_name(hint: str) -> str:
    """A name for an icon from what it is called, such as the name of its file."""
    hint = re.sub(r"\.svg$", "", hint.strip().lower())
    return re.sub(r"[^a-z0-9]+", "-", hint).strip("-")[:60].strip("-") or "icon"


class MyIcons:
    def __init__(self, db: Database, audit: AuditLog) -> None:
        self._db = db
        self._audit = audit
        self._icons: dict[str, MyIcon] = {}
        # What uses icons: each takes the tag of one that is deleted off, and says how often it
        # was used. Wired up in the runtime.
        self.users: list[Callable[[str], Awaitable[int]]] = []

    async def load(self) -> None:
        saved = await self._db.get_setting(SETTING, {})
        self._icons = {n: MyIcon(svg=i["svg"], mono=bool(i["mono"])) for n, i in saved.items()}
        self._publish()

    def _publish(self) -> None:
        links.set_my_icons({n: (i.version, i.mono) for n, i in self._icons.items()})

    def get(self, name: str) -> MyIcon | None:
        return self._icons.get(name)

    def all(self) -> dict[str, MyIcon]:
        return dict(self._icons)

    async def remove(self, name: str, actor: str) -> int:
        """Delete an icon. Where it was used, the usual icon is shown again. How many places
        used it. Raises KeyError if there is no such icon."""
        if name not in self._icons:
            raise KeyError(name)
        tag = f"my-{name}"
        used = 0
        for forget in self.users:  # while the icon is still known, so the layouts still load
            used += await forget(tag)
        self._icons = {k: i for k, i in self._icons.items() if k != name}
        await self._db.set_setting(
            SETTING, {k: {"svg": i.svg, "mono": i.mono} for k, i in self._icons.items()}
        )
        self._publish()
        await self._audit.record("icon.remove", tag, actor=actor, used=used)
        return used

    async def add(self, svg: str, hint: str, actor: str) -> str:
        """The tag of the icon, such as my-router: the one there is if it has the same SVG.
        Raises ValueError with a message for the user."""
        icon = check_svg(svg)
        for name, there in self._icons.items():
            if there.svg == icon.svg:
                return f"my-{name}"
        if len(self._icons) >= MAX_ICONS:
            raise ValueError(f"There are already {MAX_ICONS} icons of your own.")
        base = name = icon_name(hint)
        n = 1
        while name in self._icons:
            n += 1
            name = f"{base[:56]}-{n}"
        self._icons = {**self._icons, name: icon}
        await self._db.set_setting(
            SETTING, {k: {"svg": i.svg, "mono": i.mono} for k, i in self._icons.items()}
        )
        self._publish()
        await self._audit.record("icon.add", f"my-{name}", actor=actor)
        return f"my-{name}"
