"""Draw the steps of a workflow: boxes from left to right, with a branch for each way of an If.

Unlike the diagram of a panel (diagram.py), every branch has a lane of its own, so that no arrow
goes behind a box.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from majakka.core.workflow_spec import IfStep

BOX_H, GAP_X, GAP_Y, PAD = 28, 26, 10, 2
LANE = 10  # the height of a way around a branch, which has no boxes
CHAR_W, ROOM, MAX_W = 7, 18, 260  # an estimate of the width of a label, on the wide side
STUB = 8  # the straight end of an arrow


@dataclass(frozen=True)
class Box:
    label: str
    x: int
    y: int
    w: int


@dataclass(frozen=True)
class Arrow:
    path: str
    x: int  # its point
    y: int
    otherwise: bool  # if the conditions of an If do not hold


@dataclass
class Flow:
    width: int = 0
    height: int = 0
    boxes: list[Box] = field(default_factory=list)
    arrows: list[Arrow] = field(default_factory=list)


@dataclass(frozen=True)
class _End:
    """A line that waits for the next step. Without one, it is not drawn."""

    path: str
    x: int
    y: int
    otherwise: bool = False


def flow(steps: Sequence[Any], label: Callable[[Any], str]) -> Flow:
    drawn = Flow()

    def draw(steps: Sequence[Any], x: int, y: int, ends: list[_End]) -> tuple[int, int, list[_End]]:
        """From this corner. Returns the right side, the bottom, and the open ends."""
        right, bottom = x - GAP_X, y + BOX_H
        for step in steps:
            left, middle = right + GAP_X, y + BOX_H // 2
            text = f"{len(drawn.boxes) + 1}. {label(step)}"
            box = Box(text, left, y, min(MAX_W, len(text) * CHAR_W + ROOM))
            drawn.boxes.append(box)
            for e in ends:
                tip = left - STUB
                line = f"{e.path}H{left - GAP_X}" if e.x < left - GAP_X else e.path
                bend = (left - GAP_X + tip) // 2
                line += f"C{bend} {e.y} {bend} {middle} {tip} {middle}"
                drawn.arrows.append(Arrow(line, left, middle, e.otherwise))
            right = left + box.w
            out = _End(f"M{right} {middle}", right, middle)
            if not isinstance(step, IfStep):
                ends = [out]
                continue
            start, ends = right + GAP_X, []
            top = y
            for branch, otherwise in ((step.then, False), (step.otherwise, True)):
                way = _End(out.path, right, middle, otherwise)
                if branch:
                    side, bottom_, more = draw(branch, start, top, [way])
                    right_of = side
                else:  # around the other one
                    lane = top + (BOX_H if not otherwise else LANE) // 2
                    bend = box.x + box.w + GAP_X // 2
                    line = f"{out.path}C{bend} {middle} {bend} {lane} {start} {lane}"
                    more = [_End(line, start, lane, otherwise)]
                    right_of, bottom_ = start, top + (BOX_H if not otherwise else LANE)
                ends += more
                right = max(right, right_of)
                bottom = max(bottom, bottom_)
                top = bottom_ + GAP_Y
        return right, bottom, ends

    right, bottom, _ = draw(steps, PAD, PAD, [])
    drawn.width, drawn.height = right + PAD, bottom + PAD
    return drawn
