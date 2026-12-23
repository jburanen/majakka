"""Line up two versions of a text for a Diff block: side by side, as a diff shows them."""

from __future__ import annotations

import difflib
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


def diff_rows(before: str, after: str, context: int | None = CONTEXT) -> list[DiffRow]:
    """``context``: unchanged lines kept around each change; None keeps all of them."""
    a, b = before.splitlines(), after.splitlines()
    rows: list[DiffRow] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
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
