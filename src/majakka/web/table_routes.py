"""Saving which columns of a table a user sees, and in which order."""

from __future__ import annotations

from typing import Annotated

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
Title = Annotated[str, Field(min_length=1, max_length=200)]
_table = TypeAdapter(Annotated[str, Field(pattern=r"^[a-z0-9_/-]{1,200}$")])
_columns = TypeAdapter(Annotated[dict[Title, bool], Field(max_length=100)])
_order = TypeAdapter(Annotated[list[Title], Field(max_length=100)])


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
    rt: Runtime = request.app.state.runtime
    rec = TableColumnsRecord
    async with rt.db.session() as s:
        saved = await s.get(rec, (principal.key, table))
        if not columns and not order:
            if saved:
                await s.delete(saved)
        elif saved:
            saved.columns, saved.sequence = columns, order
        else:
            count = select(func.count()).select_from(rec).where(rec.owner == principal.key)
            if (await s.execute(count)).scalar_one() >= MAX_TABLES:
                raise HTTPException(400, "too many tables")
            s.add(rec(owner=principal.key, table_id=table, columns=columns, sequence=order))
        await s.commit()
    return Response(status_code=204)
