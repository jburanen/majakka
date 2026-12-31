"""The Topology page, and what it draws: see core/topology.py and static/topology.js."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from majakka.core.auth.models import Principal, Role
from majakka.core.runtime import Runtime
from majakka.core.topology import topology
from majakka.web import render
from majakka.web.drawers import PARAM
from majakka.web.security import require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
TOPOLOGY = "topology"  # in each user's preferences: a View
MAX_ENTRIES = 2000
MAX_VIEW = 500_000  # characters

_Id = Annotated[str, Field(max_length=900)]
_Kind = Annotated[str, Field(max_length=80)]
_Offset = Annotated[float, Field(ge=-100_000, le=100_000, allow_inf_nan=False)]


class Arranged(BaseModel):
    """What was folded and hidden when everything was last put in its usual place."""

    model_config = ConfigDict(extra="forbid")

    folds: dict[_Id, bool] = Field(default_factory=dict, max_length=MAX_ENTRIES)
    hidden: list[_Kind] = Field(default_factory=list, max_length=100)


class NodeGroup(BaseModel):
    """Nodes that belong together for the user, such as an app: a box with a name behind them."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    nodes: list[_Id] = Field(min_length=1, max_length=MAX_ENTRIES)


class View(BaseModel):
    """How one user arranged the page."""

    model_config = ConfigDict(extra="forbid")

    # "groups": those with many connections among each other are together.
    arrange: Literal["groups", "columns", "rows"] = "groups"
    # By node: how far it was dragged from its usual place. What is in it goes along. In columns,
    # by connections, and in rows.
    moved: dict[_Id, tuple[_Offset, _Offset]] = Field(default_factory=dict, max_length=MAX_ENTRIES)
    moved_groups: dict[_Id, tuple[_Offset, _Offset]] = Field(
        default_factory=dict, max_length=MAX_ENTRIES
    )
    moved_rows: dict[_Id, tuple[_Offset, _Offset]] = Field(
        default_factory=dict, max_length=MAX_ENTRIES
    )
    # Nodes that are open, or folded, unlike at first.
    folds: dict[_Id, bool] = Field(default_factory=dict, max_length=MAX_ENTRIES)
    hidden: list[_Kind] = Field(default_factory=list, max_length=100)
    # None: as it is now. Folding or hiding something later moves nothing else around.
    arranged: Arranged | None = None
    arranged_columns: Arranged | None = None
    arranged_rows: Arranged | None = None
    groups: list[NodeGroup] = Field(default_factory=list, max_length=200)


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


@router.get("/topology", response_class=HTMLResponse)
async def topology_page(request: Request, _: Reader) -> Response:
    return await render(request, "topology.html")


@router.get("/topology/data")
async def topology_data(request: Request, principal: Reader) -> Response:
    rt = _rt(request)
    found = await topology(rt.impact, rt.inventory.all(), principal.can_read)
    names = {i: p.instance.manifest.long_name for i, p in rt.plugins.plugins.items()}

    def node(n: Any) -> dict[str, Any]:
        out = n.model_dump(exclude={"plugin"}) | {"source": names.get(n.plugin, "")}
        if n.group == "host":
            details = f"/hosts/{quote(n.id.removeprefix('host:'), safe='')}/details"
            out["href"] = f"/topology?{urlencode({PARAM: details})}"  # a drawer on this page
        return dict(out)

    try:
        view = View.model_validate(await rt.system.preference(principal.key, TOPOLOGY) or {})
    except ValidationError:  # from another version of Majakka
        view = View()
    return JSONResponse(
        {
            "nodes": [node(n) for n in found.nodes],
            "links": [[x.source, x.target] for x in found.links],
            "view": view.model_dump(mode="json"),
        }
    )


@router.post("/topology/view")
async def save_view(request: Request, principal: Reader) -> Response:
    """For this user only. Not logged: it happens all the time."""
    await verify_csrf(request)
    given = str((await request.form()).get("view", ""))
    if len(given) > MAX_VIEW:
        raise HTTPException(413, "this is too large")
    try:
        view = View.model_validate_json(given)
    except ValidationError as exc:
        raise HTTPException(400, "the arrangement is not valid") from exc
    await _rt(request).system.save_preference(principal.key, TOPOLOGY, view.model_dump(mode="json"))
    return Response(status_code=204)
