"""Searching, sorting and paging the tables of panels, so that plugins don't have to, and the
columns of all tables."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import Button, Cell, Links, Table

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
    """Only a number or percentage, the circle, symbol or icon of a status, or a button that
    is on or off, or that reboots a host."""
    if isinstance(cell, Button):
        return cell.on is not None or bool(cell.reboot)
    if isinstance(cell, Cell):
        return (
            cell.dot
            or bool(cell.symbol)
            or cell.icon
            or (
                (cell.status is None or cell.filter is not None)
                and not cell.note
                and not cell.hint
                and not cell.to
                and not cell.below
                and not cell.os_logo
                and cell.text.removesuffix("%").isdecimal()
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
        # Table.groups: next to each other, two groups differ in colour.
        group = next((n for n, g in enumerate(table.groups.values()) if title in g), None)
        band = "" if group is None else f"group group-{'ab'[group % 2]}"
        classes = ("center" if center else "", "fixed" if fixed else "", band)
        looks.append(" ".join(filter(None, classes)))
    return looks


def column_groups(table: Table) -> list[str]:
    """The title of the group of each column of Table.groups, or empty."""
    of = {c: name for name, columns in table.groups.items() for c in columns}
    return [of.get(title, "") if title else "" for title in table.columns]


def _blank(cell: Any) -> bool:
    if isinstance(cell, Links):
        return not cell.links
    return cell is None or cell == "" or (isinstance(cell, Cell) and not cell.text)


@dataclass(frozen=True)
class TablePage:
    rows: list[tuple[str | None, Any]]  # with the key of each row, if it has one
    search: str
    page: int  # from 1
    pages: int
    total: int  # rows that match
    sort: str  # the title of a column, after "+" or "-" for the direction; or empty
    pick: str = ""  # the name of the pick that is on
    favorites: frozenset[str] = frozenset()  # the keys of the rows that the user starred


def _text(cell: Any) -> str:
    if cell is None or isinstance(cell, datetime | Button):
        return ""  # times are shown in the browser's time zone, which is not known here
    if isinstance(cell, Links):
        return " ".join(f"{link.pill} {link.text}" for link in cell.links)
    if isinstance(cell, Cell):
        below = cell.below + cell.below_marked + cell.below_after
        parts = (cell.text, cell.note, cell.to, cell.hint, below, cell.below_more)
        return " ".join(filter(None, parts))
    return str(cell)


_PARTS = re.compile(r"[0-9]{1,18}|[^0-9]+")
# Within one status, dots of these colours sort as more severe the later they are.
_COLOR_RANK = {"grey": 1, "blue": 2, "green": 3, "yellow": 4, "orange": 5, "red": 6}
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
    if isinstance(cell, Button) and cell.reboot:  # in place of a dot, if a restart is needed
        return ((0, _SEVERITY[HealthStatus.WARNING if cell.note else HealthStatus.OK], ""),)
    if isinstance(cell, Links) and cell.sort is not None:
        return ((0, cell.sort, ""),)
    if isinstance(cell, datetime):
        aware = cell if cell.tzinfo else cell.replace(tzinfo=UTC)  # as it is shown
        return ((0, aware.timestamp(), ""),)
    if isinstance(cell, int | float):
        return ((0, cell, ""),)
    parts = _PARTS.findall(_text(cell).casefold())
    key = tuple((0, int(p), "") if p.isdecimal() else (1, 0, p) for p in parts)
    if isinstance(cell, Cell) and (cell.dot or cell.icon) and cell.status:
        color = _COLOR_RANK.get(cell.color or "", 0) if isinstance(cell, Cell) else 0
        return ((0, _SEVERITY[cell.status], ""), (0, color, ""), *key)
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


def _usual_sort(table: Table, rows: list[Any], unseen: Collection[str]) -> str:
    """The column that explains the order the plugin gave the rows, for the arrow in its title.
    Empty if none does, such as for the best matches of a search. More than one can fit, above all
    with few rows: times with the newest first are the best guess, and then names."""
    fits: list[tuple[int, int, str]] = []
    varied = False
    for place, title in enumerate(table.columns):
        cells = [c for row in rows if not _blank(c := row[1][place])]
        if not title or title in unseen or not cells:
            continue
        times = all(isinstance(c, datetime) for c in cells)
        text = not times and all((t := _text(c)) and not t.isdecimal() for c in cells)
        differ = any(_sort_key(c) != _sort_key(cells[0]) for c in cells)
        varied = varied or differ
        for sign in "+-":
            if not (_same_order(rows, _sorted(table, rows, sign + title)[0])):
                # Plugins sort text letter by letter: host10 before host9.
                letters = [_text(row[1][place]).casefold() for row in rows]
                if not text or letters != sorted(letters, reverse=sign == "-"):
                    continue
            if times:
                rank = 0 if sign == "-" else 3
            else:
                rank = 4 if sign == "-" else 1 if text else 2
            fits.append((rank + (0 if differ else 10), place, sign + title))
    if not fits or (varied and min(fits)[0] >= 10):
        return ""
    return min(fits)[2]


def _same_order(rows: list[Any], others: list[Any]) -> bool:
    return all(a is b for a, b in zip(rows, others, strict=True))


def table_page(
    table: Table,
    number: int,
    view: Mapping[str, str],
    unseen: Collection[str] = (),
    saved_sort: str = "",
    favorites: Collection[str] = (),
) -> TablePage:
    """The rows to show of table ``number`` in a panel, from 0. ``view`` has what the
    browser sent: names with a dot are core's, and a plugin's filter cannot have one. ``unseen``:
    the titles of the columns that are hidden now. ``saved_sort``: how the user sorted it before.
    ``favorites``: the keys of the rows that the user starred, if the table has Table.favorites.
    They come first, in the order of the sort."""
    keys = table.keys if table.keys is not None else [None] * len(table.rows)
    rows = list(zip(keys, table.rows, strict=True))
    # Before the search, so that the arrow stays where it is while someone types.
    chosen = view.get(f"sort.{number}") or saved_sort or table.sort
    rows, sort = _sorted(table, rows, chosen)
    if not sort:
        rows, sort = _sorted(table, rows, _usual_sort(table, rows, unseen))
    starred = frozenset(favorites) if table.favorites else frozenset()
    if starred:  # stable: the sort stays within each part
        rows = [r for r in rows if r[0] in starred] + [r for r in rows if r[0] not in starred]
    on = next((p for p in table.picks if p.name == view.get(f"pick.{number}")), None)
    pick = on.name if on else ""
    if on:
        picked = set(on.keys)
        rows = [r for r in rows if r[0] in picked]
    search = view.get(f"search.{number}", "") if table.search else ""
    if words := search.casefold().split():
        texts = [" ".join(map(_text, row)).casefold() for _, row in rows]
        rows = [r for r, text in zip(rows, texts, strict=True) if all(w in text for w in words)]
    total = len(rows)
    if table.page_size is None:
        return TablePage(rows, search, 1, 1, total, sort, pick, starred)
    pages = max(1, -(-total // table.page_size))
    asked = view.get(f"page.{number}", "1")
    page = int(asked) if asked.isascii() and asked.isdecimal() and len(asked) < 9 else 1
    page = min(max(page, 1), pages)
    start = (page - 1) * table.page_size
    shown = rows[start : start + table.page_size]
    return TablePage(shown, search, page, pages, total, sort, pick, starred)
