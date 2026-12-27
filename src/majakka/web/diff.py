"""Line up two versions of a text for a Diff block: side by side, as a diff shows them."""

from __future__ import annotations

import difflib
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from typing import Literal

Kind = Literal["same", "changed", "removed", "added", "gap"]
CONTEXT = 3  # unchanged lines kept around each change; longer runs are folded into a gap


@dataclass(frozen=True, slots=True)
class DiffRow:
    kind: Kind
    left_no: int | None = None
    left: str = ""
    right_no: int | None = None
    right: str = ""
    hidden: int = 0  # for a gap: how many unchanged lines it stands for


ANCHORED = 2000  # lines from which it is first split at lines that are in both only once


def _matches(a: list[str], b: list[str]) -> list[tuple[int, int, int]]:
    """Which lines are the same: from where in each, and how many. Comparing everything with
    everything takes seconds for a long text, so that is split at its unique lines first."""
    if max(len(a), len(b)) < ANCHORED:
        cuts = []
    else:
        once_a, once_b = Counter(a), Counter(b)
        place = {line: j for j, line in enumerate(b) if once_b[line] == 1}
        both = [(i, place[x]) for i, x in enumerate(a) if once_a[x] == 1 and x in place]
        cuts = _in_order(both)
    found: list[tuple[int, int, int]] = []
    i, j = 0, 0
    for cut_i, cut_j in [*cuts, (len(a), len(b))]:
        if cut_i > i or cut_j > j:
            part = difflib.SequenceMatcher(None, a[i:cut_i], b[j:cut_j], autojunk=False)
            found += [(i + x, j + y, n) for x, y, n in part.get_matching_blocks() if n]
        if cut_i < len(a):
            found.append((cut_i, cut_j, 1))
        i, j = cut_i + 1, cut_j + 1
    return found


def _in_order(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The most of these pairs whose second numbers go up too, as their first ones do."""
    ends: list[int] = []  # the lowest end of a row of each length, and which pair that is
    which: list[int] = []
    before: list[int] = []
    for n, (_, j) in enumerate(pairs):
        at = bisect_left(ends, j)
        before.append(which[at - 1] if at else -1)
        ends[at : at + 1] = [j]
        which[at : at + 1] = [n]
    out = []
    n = which[-1] if which else -1
    while n >= 0:
        out.append(pairs[n])
        n = before[n]
    return out[::-1]


def _steps(a: list[str], b: list[str]) -> list[tuple[bool, int, int, int, int]]:
    """In turn what is the same (True) and what is not, as ranges of lines in both."""
    out: list[tuple[bool, int, int, int, int]] = []
    i, j = 0, 0
    for x, y, n in [*_matches(a, b), (len(a), len(b), 0)]:
        if x > i or y > j:
            out.append((False, i, x, j, y))
        if n and out and out[-1][0]:  # right after the one before
            _, i1, _, j1, _ = out.pop()
            out.append((True, i1, x + n, j1, y + n))
        elif n:
            out.append((True, x, x + n, y, y + n))
        i, j = x + n, y + n
    return out


def diff_rows(before: str, after: str, context: int | None = CONTEXT) -> list[DiffRow]:
    """``context``: unchanged lines kept around each change; None keeps all of them."""
    a, b = before.splitlines(), after.splitlines()
    rows: list[DiffRow] = []
    for equal, i1, i2, j1, j2 in _steps(a, b):
        if equal:
            same = [
                DiffRow("same", i + 1, a[i], j + 1, b[j])
                for i, j in zip(range(i1, i2), range(j1, j2), strict=True)
            ]
            if context is None:
                rows += same
                continue
            first, last = not rows, i2 == len(a) and j2 == len(b)
            keep_head = 0 if first else context
            keep_tail = 0 if last else context
            if len(same) > keep_head + keep_tail + 1:
                hidden = len(same) - keep_head - keep_tail
                rows += same[:keep_head]
                rows.append(DiffRow("gap", hidden=hidden))
                rows += same[len(same) - keep_tail :] if keep_tail else []
            else:
                rows += same
            continue
        left, right = list(range(i1, i2)), list(range(j1, j2))
        for n in range(max(len(left), len(right))):
            i = left[n] if n < len(left) else None
            j = right[n] if n < len(right) else None
            kind: Kind = (
                "changed"
                if i is not None and j is not None
                else "removed"
                if j is None
                else "added"
            )
            rows.append(
                DiffRow(
                    kind,
                    i + 1 if i is not None else None,
                    a[i] if i is not None else "",
                    j + 1 if j is not None else None,
                    b[j] if j is not None else "",
                )
            )
    return rows
