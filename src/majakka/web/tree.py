"""Linked items as a tree, for the drawers that list them: see core/impact.py."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, NamedTuple


class TreeRow(NamedTuple):
    row: Any
    folds: bool  # it has parts, which a button shows and hides
    hidden: bool  # it is in one that is folded


def tree(rows: Sequence[Any]) -> Iterator[TreeRow]:
    """For rows with ``depth`` and ``host``, each followed by what is in it. Items with parts, such
    as a Docker project, are folded at first. Those that are a host themselves are not, so that
    what runs on it can be seen."""
    folded: int | None = None
    for number, row in enumerate(rows):
        if folded is not None and row.depth <= folded:
            folded = None
        has_parts = number + 1 < len(rows) and rows[number + 1].depth > row.depth
        folds = has_parts and not row.host
        yield TreeRow(row, folds, folded is not None)
        if folds and folded is None:
            folded = row.depth
