"""Saving the order of the sidebar, and what is hidden in it."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, TypeAdapter, ValidationError

from majakka.core.auth.models import Principal, Role
from majakka.core.db import SidebarRecord
from majakka.core.runtime import Runtime
from majakka.web.nav import HIDDEN, nav_for, new_hidden, new_order
from majakka.web.security import require_page, verify_csrf

router = APIRouter(include_in_schema=False)
# Read-only is enough: it changes nothing but the user's own view, except for plugins.
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Address = Annotated[str, Field(max_length=200)]
_order = TypeAdapter(dict[str, Annotated[list[Address], Field(max_length=500)]])
_shown = TypeAdapter(Annotated[dict[Address, bool], Field(max_length=500)])


@router.post("/sidebar")
async def save_sidebar(request: Request, principal: Reader) -> Response:
    """``order``: the addresses in each section, as JSON. Empty: back to the defaults.
    ``shown``: the entries to show or hide, by address. For plugins that is for all users."""
    await verify_csrf(request)
    rt: Runtime = request.app.state.runtime
    try:
        form = await request.form()
        wanted = _order.validate_json(str(form.get("order", "")))
        shown = _shown.validate_json(str(form.get("shown", "{}")))
    except ValidationError as exc:
        raise HTTPException(400, "the order is not valid") from exc
    switch = rt.plugin_switch
    plugins = {f"/plugins/{m.id}": m.id for m in switch.loaded() if m.sidebar}
    if shown.keys() & plugins.keys() and not principal.can_administer():
        raise HTTPException(403, "only administrators can show or hide plugins")
    async with rt.db.session() as s:
        rec = await s.get(SidebarRecord, principal.key)
        if wanted:
            saved = rec.entries if rec else {}
            nav = nav_for(principal, switch.loaded(), hidden=switch.hidden)
            entries = new_order(nav, wanted, saved)
            entries[HIDDEN] = new_hidden(nav, shown, saved)
            await s.merge(SidebarRecord(owner=principal.key, entries=entries))
        elif rec:
            await s.delete(rec)
        await s.commit()
    for href in shown.keys() & plugins.keys():
        await switch.show(plugins[href], shown[href])
    await rt.audit.record("sidebar.edit", reset=not wanted)
    return Response(status_code=204)
