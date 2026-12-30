"""Draw the steps of a workflow: boxes with arrows, and a branch for each way of an If.

Unlike the diagram of a panel (diagram.py), every branch has a lane of its own, so that no arrow
goes behind a box. It goes from left to right, or from top to bottom. The layout is the same for
both: ``along`` is the direction of the arrows, and ``across`` is where the lanes are.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from majakka.core.workflow_spec import IfStep

BOX_H, GAP, LANES, PAD = 28, 26, 10, 2
LANE = 10  # the size of a way around a branch, which has no boxes
CHAR_W, ROOM, MIN_W = 7, 18, 90  # an estimate of the width of a label, on the wide side
# From top to bottom, a long label has several lines. The rest of it is in the tooltip.
LINE_H, MAX_CHARS, MAX_LINES = 16, 34, 6
CORNER = 6  # its radius
STUB = 8  # the straight end of an arrow
# What fits in the table of workflows without room from the other columns: two steps or so.
INLINE_W, INLINE_H = 300, 90


@dataclass(frozen=True)
class Box:
    label: str
    lines: list[str]
    x: int
    y: int
    w: int
    h: int = BOX_H


@dataclass(frozen=True)
class Arrow:
    path: str
    x: int  # its point
    y: int
    otherwise: bool  # if the conditions of an If do not hold


@dataclass
class Flow:
    vertical: bool = False
    width: int = 0
    height: int = 0
    boxes: list[Box] = field(default_factory=list)
    arrows: list[Arrow] = field(default_factory=list)


@dataclass(frozen=True)
class _End:
    """A line that waits for the next step. Without one, it is not drawn."""

    path: str
    along: int
    across: int
    otherwise: bool = False


def _texts(steps: Sequence[Any], label: Callable[[Any], str]) -> Iterator[str]:
    for s in steps:
        yield label(s)
        if isinstance(s, IfStep):
            yield from _texts([*s.then, *s.otherwise], label)


def _width(text: str) -> int:
    return len(text) * CHAR_W + ROOM


def _wrap(text: str) -> list[str]:
    return textwrap.wrap(
        text, MAX_CHARS, max_lines=MAX_LINES, placeholder=" …", break_on_hyphens=False
    )


def flow(steps: Sequence[Any], label: Callable[[Any], str], *, vertical: bool = False) -> Flow:
    drawn = Flow(vertical=vertical)
    # From top to bottom all boxes are as wide as the widest, so that the arrows are straight.
    lines = [line for t in _texts(steps, label) for line in _wrap(f"00. {t}")]
    widest = max([MIN_W, *map(_width, lines)])
    lane_size = widest if vertical else BOX_H

    def at(along: int, across: int) -> str:
        return f"{across} {along}" if vertical else f"{along} {across}"

    def curve(a: tuple[int, int], b: tuple[int, int]) -> str:
        if a[1] == b[1]:
            return f"L{at(*b)}"
        bend = (a[0] + b[0]) // 2
        if vertical:  # lanes are far apart, so with corners: a curve would be nearly flat
            r = CORNER if b[1] > a[1] else -CORNER
            return (
                f"L{at(bend - CORNER, a[1])}Q{at(bend, a[1])} {at(bend, a[1] + r)}"
                f"L{at(bend, b[1] - r)}Q{at(bend, b[1])} {at(bend + CORNER, b[1])}L{at(*b)}"
            )
        return f"C{at(bend, a[1])} {at(bend, b[1])} {at(*b)}"

    def draw(
        steps: Sequence[Any], along: int, across: int, ends: list[_End]
    ) -> tuple[int, int, list[_End]]:
        """From this corner. Returns how far it goes both ways, and the open ends."""
        far, side = along - GAP, across + lane_size
        middle = across + lane_size // 2
        for step in steps:
            start = far + GAP
            text = f"{len(drawn.boxes) + 1}. {label(step)}"
            lines = _wrap(text) if vertical else [text]
            w = widest if vertical else _width(text)
            h = BOX_H + LINE_H * (len(lines) - 1)
            x, y = (across, start) if vertical else (start, across)
            drawn.boxes.append(Box(text, lines, x, y, w, h))
            for e in ends:
                line, bend = e.path, max(e.along, start - GAP)
                if bend > e.along:
                    line += f"L{at(bend, e.across)}"
                line += curve((bend, e.across), (start - STUB, middle))
                line += f"L{at(start - 1, middle)}"
                tip = (middle, start) if vertical else (start, middle)
                drawn.arrows.append(Arrow(line, *tip, e.otherwise))
            far = start + (h if vertical else w)
            out = f"M{at(far, middle)}"
            if not isinstance(step, IfStep):
                ends = [_End(out, far, middle)]
                continue
            box_end, first, lane, ends = far, far + GAP, across, []
            for branch, otherwise in ((step.then, False), (step.otherwise, True)):
                if branch:
                    way = _End(out, box_end, middle, otherwise)
                    reach, edge, more = draw(branch, first, lane, [way])
                else:  # around the other one
                    size = LANE if otherwise else lane_size
                    here = lane + size // 2
                    line = out + curve((box_end, middle), (first, here))
                    reach, edge = first, lane + size
                    more = [_End(line, first, here, otherwise)]
                ends += more
                far, side, lane = max(far, reach), max(side, edge), edge + LANES
        return far, side, ends

    far, side, _ = draw(steps, PAD, PAD, [])
    drawn.width, drawn.height = (side + PAD, far + PAD) if vertical else (far + PAD, side + PAD)
    return drawn


def inline(steps: Sequence[Any], label: Callable[[Any], str]) -> Flow | None:
    """As it fits in a cell of a table, in the direction that does. None if neither does."""
    for vertical in (False, True):
        drawn = flow(steps, label, vertical=vertical)
        if drawn.width <= INLINE_W and drawn.height <= INLINE_H:
            return drawn
    return None
