"""Pages to add, change and delete targets. The list itself is in ops_routes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from majakka.core.auth.models import Principal, Role
from majakka.core.host_keys import KeySource
from majakka.core.inventory import TargetError, TargetSpec
from majakka.core.models import Target, TargetKind
from majakka.core.runtime import Runtime
from majakka.web import render
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]

EMPTY = {
    "id": "",
    "name": "",
    "kind": "host",
    "address": "",
    "port": "",
    "transport": "ssh",
    "username": "",
    "credential_ref": "",
    "auth": "key",
    "skip_host_key": "",
    "groups": "",
    "tags": "",
}


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _own_target(request: Request, target_id: str) -> Target:
    inventory = _rt(request).inventory
    target = inventory.get(target_id)
    if target is None or not inventory.is_own(target_id):
        raise HTTPException(404, "target not found")
    return target


def _values(target: Target) -> dict[str, str]:
    c = target.connection
    return {
        "id": target.id,
        "name": target.name,
        "kind": target.kind.value,
        "address": c.address,
        "port": str(c.port or ""),
        "transport": c.transport,
        "username": c.username or "",
        "credential_ref": c.credential_ref or "",
        "auth": str(c.options.get("auth", "key")),
        "skip_host_key": "" if c.verify_host_key else "on",
        "groups": ", ".join(target.groups),
        "tags": ", ".join(target.tags),
    }


def _labels(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _spec(values: dict[str, str], options: dict[str, Any]) -> TargetSpec:
    # Options without a field here were set through the API: keep them.
    options = {k: v for k, v in options.items() if k != "auth"}
    if values["auth"] == "password":
        options["auth"] = "password"
    connection = {k: values[k] or None for k in ("port", "username", "credential_ref")}
    return TargetSpec.model_validate(
        {
            "id": values["id"] or None,
            "name": values["name"],
            "kind": values["kind"],
            "connection": {
                **connection,
                "address": values["address"],
                "transport": values["transport"],
                # Named after the exception, so that a missing field means "check".
                "verify_host_key": not values["skip_host_key"],
                "options": options,
            },
            "groups": _labels(values["groups"]),
            "tags": _labels(values["tags"]),
        }
    )


def _messages(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        field = next((p for p in reversed(e["loc"]) if isinstance(p, str)), "target")
        text = e["msg"].removeprefix("Value error, ")
        out.append(f"{field.replace('_', ' ').capitalize()}: {text}")
    return out


async def _form(
    request: Request,
    values: dict[str, str],
    target_id: str | None,
    errors: list[str] | None = None,
) -> Response:
    return await render(
        request,
        "target.html",
        status_code=400 if errors else 200,
        v=values,
        target_id=target_id,
        kinds=list(TargetKind),
        errors=errors or [],
    )


async def _save(request: Request, target: Target | None) -> Response:
    await verify_csrf(request)
    form = await request.form()
    values = {f: str(form.get(f, "")).strip() for f in EMPTY}
    rt = _rt(request)
    target_id = None
    if target is not None:
        target_id = values["id"] = target.id
    try:
        spec = _spec(values, target.connection.options if target else {})
        if target_id is None:
            saved = await rt.inventory.create(spec)
        else:
            saved = await rt.inventory.update(target_id, spec)
    except ValidationError as exc:
        return await _form(request, values, target_id, _messages(exc))
    except TargetError as exc:
        return await _form(request, values, target_id, [str(exc)])
    flash(request, f"Saved {saved.name}.", "success")
    c = saved.connection
    ref = c.credential_ref
    if ref and not rt.secrets.exists(ref):
        flash(request, f"There is no secret named {ref} yet, so connecting will fail.", "warning")
    if c.transport == "ssh" and c.verify_host_key:
        _, source = await rt.host_keys.known(saved)
        if source is KeySource.NONE:
            # Majakka cannot connect before its key is accepted: go there next.
            return RedirectResponse(f"/targets/{saved.id}/host-keys", 303)
    return RedirectResponse("/targets", 303)


@router.get("/targets/new", response_class=HTMLResponse)
async def new_target(request: Request, _: Writer) -> Response:
    return await _form(request, EMPTY, None)


@router.post("/targets/new")
async def create_target(request: Request, _: Writer) -> Response:
    return await _save(request, None)


@router.get("/targets/{target_id}/edit", response_class=HTMLResponse)
async def edit_target(request: Request, target_id: str, _: Writer) -> Response:
    return await _form(request, _values(_own_target(request, target_id)), target_id)


@router.post("/targets/{target_id}/edit")
async def update_target(request: Request, target_id: str, _: Writer) -> Response:
    return await _save(request, _own_target(request, target_id))


@router.post("/targets/{target_id}/delete")
async def delete_target(request: Request, target_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    target = _own_target(request, target_id)
    try:
        await _rt(request).inventory.delete(target_id)
        flash(request, f"Deleted {target.name}.", "success")
    except TargetError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/targets", 303)
