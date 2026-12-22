"""Saving which columns of a table a user sees, in which order, how they sorted it, and which
rows they marked as favorites."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy import func, select

from majakka.core.auth.models import Principal, Role
from majakka.core.db import TableColumnsRecord
from majakka.core.runtime import Runtime
from majakka.web.security import require_page, verify_csrf

router = APIRouter(include_in_schema=False)
# Read-only is enough: it changes nothing but the user's own view.
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
MAX_TABLES = 500  # for each user
MAX_FAVORITES = 500  # in each table
Title = Annotated[str, Field(min_length=1, max_length=200)]
_table = TypeAdapter(Annotated[str, Field(pattern=r"^[a-z0-9_/-]{1,200}$")])
_columns = TypeAdapter(Annotated[dict[Title, bool], Field(max_length=100)])
_sort = TypeAdapter(Annotated[str, Field(pattern=r"^[+-].{1,200}$")])
_order = TypeAdapter(Annotated[list[Title], Field(max_length=100)])
_key = TypeAdapter(Annotated[str, Field(min_length=1, max_length=200)])


@router.post("/tables/columns")
async def save_columns(request: Request, principal: Reader) -> Response:
    """``columns``: the titles that differ from the usual, and whether to show each, as JSON.
    ``order``: the titles in the order of the user. Empty: the usual ones.
    Not logged, like the sizes of panels."""
    await verify_csrf(request)
    form = await request.form()
    try:
        table = _table.validate_python(form.get("table"))
        columns = _columns.validate_json(str(form.get("columns", "")))
        order = _order.validate_json(str(form.get("order", "[]")))
    except ValidationError as exc:
        raise HTTPException(400, "the columns are not valid") from exc
    # "Reset to default" is about the sort too.
    values: dict[str, Any] = {"columns": columns, "sequence": order}
    if form.get("reset"):
        values["sort"] = ""
    await _save(request, principal, table, values)
    return Response(status_code=204)


@router.post("/tables/sort")
async def save_sort(request: Request, principal: Reader) -> Response:
    """``sort``: the title of a column, after "+" or "-" for the direction."""
    await verify_csrf(request)
    form = await request.form()
    try:
        table = _table.validate_python(form.get("table"))
        sort = _sort.validate_python(form.get("sort"))
    except ValidationError as exc:
        raise HTTPException(400, "the sort is not valid") from exc
    await _save(request, principal, table, {"sort": sort})
    return Response(status_code=204)


@router.post("/tables/favorite")
async def save_favorite(request: Request, principal: Reader) -> Response:
    """``key``: the key of a row, as Table.keys has it, or the id of a host. ``on``: "1" to mark
    it as a favorite, anything else to unmark it. Not logged, like the sort."""
    await verify_csrf(request)
    form = await request.form()
    try:
        table = _table.validate_python(form.get("table"))
        key = _key.validate_python(form.get("key"))
    except ValidationError as exc:
        raise HTTPException(400, "the favorite is not valid") from exc
    rt: Runtime = request.app.state.runtime
    async with rt.db.session() as s:
        saved = await s.get(TableColumnsRecord, (principal.key, table))
        favorites = [k for k in (saved.favorites if saved else []) if k != key]
    if form.get("on") == "1":
        if len(favorites) >= MAX_FAVORITES:
            raise HTTPException(400, "too many favorites in this table")
        favorites.append(key)
    await _save(request, principal, table, {"favorites": favorites})
    return Response(status_code=204)


async def _save(request: Request, principal: Principal, table: str, values: dict[str, Any]) -> None:
    """Change these values, and forget a table for which everything is as usual."""
    rt: Runtime = request.app.state.runtime
    rec = TableColumnsRecord
    async with rt.db.session() as s:
        saved = await s.get(rec, (principal.key, table))
        if saved:
            for name, value in values.items():
                setattr(saved, name, value)
            if not (saved.columns or saved.sequence or saved.sort or saved.favorites):
                await s.delete(saved)
        elif any(values.values()):
            count = select(func.count()).select_from(rec).where(rec.owner == principal.key)
            if (await s.execute(count)).scalar_one() >= MAX_TABLES:
                raise HTTPException(400, "too many tables")
            usual: dict[str, Any] = {"columns": {}, "sequence": [], "sort": "", "favorites": []}
            s.add(rec(owner=principal.key, table_id=table, **(usual | values)))
        await s.commit()
