"""Searching, sorting and paging the tables of panels, so that plugins don't have to, and the
columns of all tables."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import Button, Cell, Table

MAX_PLACE = 40  # as far as the hide-... rules in majakka.css go


@dataclass(frozen=True)
class Column:
    title: str
    look: str  # CSS class
    hint: str
    place: int  # in the row, from 1
    can_hide: bool
    usual: bool  # shown unless the user chose otherwise
    shown: bool


def table_columns(
    columns: Sequence[str | Sequence[str]],
    hidden: Sequence[str],
    choice: Mapping[str, bool],
    offset: int = 0,
) -> list[Column]:
    """What to show of a table: ``hidden`` has the titles that are off by default, and
    ``choice`` what the user changed. ``offset`` cells come before the first column."""
    found = []
    for place, c in enumerate(columns, offset + 1):
        title, look, hint = [*([c] if isinstance(c, str) else c), "", ""][:3]
        can_hide = bool(title) and place <= MAX_PLACE
        usual = not can_hide or title not in hidden
        shown = choice.get(title, usual) if can_hide else True
        found.append(Column(title, look, hint, place, can_hide, usual, shown))
    if not any(c.shown for c in found if c.title):  # the plugin may have renamed the others
        return [replace(c, shown=c.usual) for c in found]
    return found


def _centered(cell: Any) -> bool:
    """Only a number, the circle or icon of a status, or a button that is on or off."""
    if isinstance(cell, Button):
        return cell.on is not None
    if isinstance(cell, Cell):
        return (
            cell.dot
            or cell.icon
            or (
                cell.status is None and not cell.note and not cell.os_logo and cell.text.isdecimal()
            )
        )
    return isinstance(cell, int | float)


def column_looks(table: Table) -> list[str]:
    """The CSS classes of each column. Those of numbers and circles are centered, and so are those
    with icons, also while there is text in some rows."""
    looks = []
    for place in range(len(table.columns)):
        cells = [c for row in table.rows if not _blank(c := row[place])]
        icons = any(isinstance(c, Cell) and c.icon for c in cells)
        center = cells and (icons or all(map(_centered, cells)))
        title = table.columns[place]
        fixed = not title or title in table.fixed  # those without a title have buttons
        looks.append(" ".join(filter(None, ("center" if center else "", "fixed" if fixed else ""))))
    return looks


def _blank(cell: Any) -> bool:
    return cell is None or cell == "" or (isinstance(cell, Cell) and not cell.text)


@dataclass(frozen=True)
class TablePage:
    rows: list[tuple[str | None, Any]]  # with the key of each row, if it has one
    search: str
    page: int  # from 1
    pages: int
    total: int  # rows that match
    sort: str  # the title of a column, after "+" or "-" for the direction; or empty


def _text(cell: Any) -> str:
    if cell is None or isinstance(cell, datetime | Button):
        return ""  # times are shown in the browser's time zone, which is not known here
    return f"{cell.text} {cell.note}" if isinstance(cell, Cell) else str(cell)


_PARTS = re.compile(r"[0-9]{1,18}|[^0-9]+")
_SEVERITY = {
    HealthStatus.OK: 0,
    HealthStatus.UNKNOWN: 1,
    HealthStatus.WARNING: 2,
    HealthStatus.CRITICAL: 3,
}
_SortKey = tuple[tuple[int, float, str], ...]


def _sort_key(cell: Any) -> _SortKey:
    """Numbers come before text, and those in a text count as numbers: 9 is before 10. Dots and
    icons go from good to bad, and buttons from on to off."""
    if isinstance(cell, Button) and cell.on is not None:
        rank = _SEVERITY[cell.status or HealthStatus.OK] if cell.on else len(_SEVERITY)
        return ((0, rank + 1 if cell.disabled else rank, ""),)
    if isinstance(cell, datetime):
        aware = cell if cell.tzinfo else cell.replace(tzinfo=UTC)  # as it is shown
        return ((0, aware.timestamp(), ""),)
    if isinstance(cell, int | float):
        return ((0, cell, ""),)
    parts = _PARTS.findall(_text(cell).casefold())
    key = tuple((0, int(p), "") if p.isdecimal() else (1, 0, p) for p in parts)
    if isinstance(cell, Cell) and (cell.dot or cell.icon) and cell.status:
        return ((0, _SEVERITY[cell.status], ""), *key)
    return key


def _sorted(table: Table, rows: list[Any], sort: str) -> tuple[list[Any], str]:
    """The rows, and ``sort`` if it is valid. Empty cells are always last."""
    direction, title = sort[:1], sort[1:]
    if direction not in ("+", "-") or not title or title not in table.columns:
        return rows, ""
    place = table.columns.index(title)
    filled = [r for r in rows if not _blank(r[1][place])]
    empty = [r for r in rows if _blank(r[1][place])]
    filled.sort(key=lambda r: _sort_key(r[1][place]), reverse=direction == "-")
    return filled + empty, sort


def table_page(table: Table, number: int, view: Mapping[str, str]) -> TablePage:
    """The rows to show of table ``number`` in a panel, from 0. ``view`` has what the
    browser sent: names with a dot are core's, and a plugin's filter cannot have one."""
    keys = table.keys if table.keys is not None else [None] * len(table.rows)
    rows = list(zip(keys, table.rows, strict=True))
    search = view.get(f"search.{number}", "") if table.search else ""
    if words := search.casefold().split():
        texts = [" ".join(map(_text, row)).casefold() for _, row in rows]
        rows = [r for r, text in zip(rows, texts, strict=True) if all(w in text for w in words)]
    rows, sort = _sorted(table, rows, view.get(f"sort.{number}", ""))
    total = len(rows)
    if table.page_size is None:
        return TablePage(rows, search, 1, 1, total, sort)
    pages = max(1, -(-total // table.page_size))
    asked = view.get(f"page.{number}", "1")
    page = int(asked) if asked.isascii() and asked.isdecimal() and len(asked) < 9 else 1
    page = min(max(page, 1), pages)
    start = (page - 1) * table.page_size
    return TablePage(rows[start : start + table.page_size], search, page, pages, total, sort)
