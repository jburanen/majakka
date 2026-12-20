"""Searching and paging the tables of panels, so that plugins don't have to."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from majakka.core.plugins import Button, Cell, Table


@dataclass(frozen=True)
class TablePage:
    rows: list[tuple[str | None, Any]]  # with the key of each row, if it has one
    search: str
    page: int  # from 1
    pages: int
    total: int  # rows that match


def _text(cell: Any) -> str:
    if cell is None or isinstance(cell, datetime | Button):
        return ""  # times are shown in the browser's time zone, which is not known here
    return cell.text if isinstance(cell, Cell) else str(cell)


def table_page(table: Table, number: int, view: Mapping[str, str]) -> TablePage:
    """The rows to show of table ``number`` in a panel, from 0. ``view`` has what the
    browser sent: names with a dot are core's, and a plugin's filter cannot have one."""
    keys = table.keys if table.keys is not None else [None] * len(table.rows)
    rows = list(zip(keys, table.rows, strict=True))
    search = view.get(f"search.{number}", "") if table.search else ""
    if words := search.casefold().split():
        texts = [" ".join(map(_text, row)).casefold() for _, row in rows]
        rows = [r for r, text in zip(rows, texts, strict=True) if all(w in text for w in words)]
    total = len(rows)
    if table.page_size is None:
        return TablePage(rows, search, 1, 1, total)
    pages = max(1, -(-total // table.page_size))
    asked = view.get(f"page.{number}", "1")
    page = int(asked) if asked.isascii() and asked.isdecimal() and len(asked) < 9 else 1
    page = min(max(page, 1), pages)
    start = (page - 1) * table.page_size
    return TablePage(rows[start : start + table.page_size], search, page, pages, total)
