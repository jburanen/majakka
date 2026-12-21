"""The icon of a plugin, and the logo of an OS type. Part of the public plugin API.

An icon is the inside of an ``<svg>`` on a 24x24 grid: outlines that Majakka draws in the
colour of the text around them, so they fit every theme. A logo is the same, but filled and in its
own colours. Only shapes are allowed.
"""

from __future__ import annotations

import re
from typing import Annotated
from xml.etree import ElementTree

from pydantic import AfterValidator

MAX_LENGTH = 8000
_SHAPES = {"path", "circle", "ellipse", "line", "polyline", "polygon", "rect", "g"}
_GEOMETRY = {
    *("d", "cx", "cy", "r", "rx", "ry", "x", "y", "x1", "y1", "x2", "y2", "width", "height"),
    *("points", "transform", "stroke-width", "fill-rule", "opacity"),
}
_COLOURS = {"fill", "stroke"}
_THEME_COLOUR = re.compile(r"none|currentColor")
_ANY_COLOUR = re.compile(r"none|currentColor|#[0-9a-fA-F]{3}|#[0-9a-fA-F]{6}")


def _check(value: str, colours: re.Pattern[str] = _THEME_COLOUR) -> str:
    value = value.strip()
    if len(value) > MAX_LENGTH:
        raise ValueError(f"the icon is longer than {MAX_LENGTH} characters")
    if "<!" in value or "<?" in value:
        raise ValueError("the icon can only have SVG shapes")
    try:
        # Safe: without "<!" there can be no entities.
        root = ElementTree.fromstring(f"<svg>{value}</svg>")  # noqa: S314
    except ElementTree.ParseError as exc:
        raise ValueError(f"the icon is not valid SVG: {exc}") from None
    if len(root) == 0:
        raise ValueError("the icon is empty: give it SVG shapes, such as <path d='...'/>")
    for e in root.iter():
        if (e.text or "").strip() or (e.tail or "").strip():
            raise ValueError("the icon cannot have text")
        if e is root:
            continue
        if e.tag not in _SHAPES:
            raise ValueError(f"the icon cannot have <{e.tag}>, only {sorted(_SHAPES)}")
        for name, given in e.attrib.items():
            if name in _COLOURS and not colours.fullmatch(given):
                or_hex = " or a colour like #1793d1" if colours is _ANY_COLOUR else ""
                raise ValueError(f"{name} in the icon must be none or currentColor{or_hex}")
            if name not in _COLOURS | _GEOMETRY:
                raise ValueError(f"the icon cannot have the attribute {name}")
    return value


def _check_logo(value: str) -> str:
    return _check(value, _ANY_COLOUR) if value else ""


Icon = Annotated[str, AfterValidator(_check)]
Logo = Annotated[str, AfterValidator(_check_logo)]
