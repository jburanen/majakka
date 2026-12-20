"""Saving the order of the sidebar."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, TypeAdapter, ValidationError

from majakka.core.auth.models import Principal, Role
from majakka.core.db import SidebarRecord
from majakka.core.runtime import Runtime
from majakka.web.nav import nav_for, new_order
from majakka.web.security import require_page, verify_csrf

router = APIRouter(include_in_schema=False)
# Read-only is enough: it changes nothing but the user's own view.
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Address = Annotated[str, Field(max_length=200)]
_order = TypeAdapter(dict[str, Annotated[list[Address], Field(max_length=500)]])


@router.post("/sidebar")
async def save_sidebar(request: Request, principal: Reader) -> Response:
    """``order``: the addresses in each section, as JSON. Empty: back to the usual order."""
    await verify_csrf(request)
    rt: Runtime = request.app.state.runtime
    try:
        wanted = _order.validate_json(str((await request.form()).get("order", "")))
    except ValidationError as exc:
        raise HTTPException(400, "the order is not valid") from exc
    manifests = [p.instance.manifest for p in rt.plugins.plugins.values()]
    async with rt.db.session() as s:
        rec = await s.get(SidebarRecord, principal.key)
        if wanted:
            saved = rec.entries if rec else {}
            entries = new_order(nav_for(principal, manifests), wanted, saved)
            await s.merge(SidebarRecord(owner=principal.key, entries=entries))
        elif rec:
            await s.delete(rec)
        await s.commit()
    await rt.audit.record("sidebar.edit", reset=not wanted)
    return Response(status_code=204)
