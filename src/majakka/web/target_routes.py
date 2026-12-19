"""Pages to add, change and delete targets. The list itself is in ops_routes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.datastructures import FormData

from majakka.core.auth.models import Principal, Role
from majakka.core.bootstrap import DEFAULT_ACCOUNT, BootstrapRequest
from majakka.core.host_keys import KeySource
from majakka.core.inventory import TargetError, TargetSpec
from majakka.core.models import Target
from majakka.core.plugins.kinds import LINUX, FieldType, TargetKindSpec
from majakka.core.runtime import Runtime
from majakka.core.target_kinds import ACCOUNT_KINDS, is_login
from majakka.web import render
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _own_target(request: Request, target_id: str) -> Target:
    inventory = _rt(request).inventory
    target = inventory.get(target_id)
    if target is None or not inventory.is_own(target_id):
        raise HTTPException(404, "target not found")
    return target


def _labels(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _settings(form: FormData, kind: TargetKindSpec) -> dict[str, Any]:
    """The fields of the chosen kind. The form has those of every kind."""
    out: dict[str, Any] = {}
    for f in kind.fields:
        name = f"{kind.id}.{f.name}"
        out[f.name] = name in form if f.type is FieldType.BOOL else str(form.get(name, ""))
    return out


def _messages(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        field = next((p for p in reversed(e["loc"]) if isinstance(p, str)), "target")
        text = e["msg"].removeprefix("Value error, ")
        out.append(f"{field.capitalize()}: {text}")
    return out


async def _form(
    request: Request,
    values: dict[str, Any],
    target: Target | None,
    errors: list[str] | None = None,
) -> Response:
    """``values``: name, address, kind, ping ("yes", "no" or ""), tags, plugins,
    settings, later (create an account after saving)."""
    rt = _rt(request)
    users = {i: (m.name, rt.target_use.tags(i)) for i, m in rt.plugins.target_users().items()}
    for gone in target.plugins if target else []:
        users.setdefault(gone, (f"{gone} (not loaded)", []))
    return await render(
        request,
        "target.html",
        status_code=400 if errors else 200,
        v=values,
        target=target,
        kinds=rt.inventory.kinds.all(),
        users=users,
        account_kinds=ACCOUNT_KINDS,
        is_login=is_login,
        needs_credentials=target is None or rt.inventory.needs_credentials(target),
        errors=errors or [],
    )


async def _save(request: Request, target: Target | None) -> Response:
    await verify_csrf(request)
    form = await request.form()
    rt = _rt(request)
    values: dict[str, Any] = {
        k: str(form.get(k, "")).strip() for k in ("name", "address", "kind", "ping", "tags")
    }
    values["plugins"] = [str(p) for p in form.getlist("plugins")]
    kind = rt.inventory.kinds.get(values["kind"])
    values["settings"] = _settings(form, kind) if kind else {}
    later = kind is not None and form.get(f"{kind.id}.credentials") == "later"
    values["later"] = later
    try:
        spec = TargetSpec.model_validate(
            {
                **{k: v for k, v in values.items() if k != "later"},
                "credentials_later": later,
                "ping": {"yes": True, "no": False}.get(values["ping"]),
                "tags": _labels(values["tags"]),
            }
        )
        if target is None:
            saved = await rt.inventory.create(spec)
        else:
            saved = await rt.inventory.update(target.id, spec)
    except ValidationError as exc:
        return await _form(request, values, target, _messages(exc))
    except TargetError as exc:
        return await _form(request, values, target, exc.messages)
    flash(request, f"Saved {saved.name}.", "success")
    if rt.inventory.needs_credentials(saved):
        if await rt.bootstrap.needs_host_key(saved):
            flash(request, "Accept its host key next, then create the service account.", "info")
            return RedirectResponse(f"/targets/{saved.id}/host-keys", 303)
        return RedirectResponse(f"/targets/{saved.id}/bootstrap", 303)
    if saved.connection.transport == "ssh" and saved.connection.verify_host_key:
        _, source = await rt.host_keys.known(saved)
        if source is KeySource.NONE:
            # Majakka cannot connect before its key is accepted: go there next.
            return RedirectResponse(f"/targets/{saved.id}/host-keys", 303)
    return RedirectResponse("/targets", 303)


@router.get("/targets/new", response_class=HTMLResponse)
async def new_target(request: Request, _: Writer) -> Response:
    values = {"name": "", "address": "", "kind": LINUX.id, "ping": "yes", "tags": ""}
    return await _form(request, {**values, "plugins": [], "settings": {}, "later": False}, None)


@router.post("/targets/new")
async def create_target(request: Request, _: Writer) -> Response:
    return await _save(request, None)


@router.get("/targets/{target_id}/edit", response_class=HTMLResponse)
async def edit_target(request: Request, target_id: str, _: Writer) -> Response:
    target = _own_target(request, target_id)
    values = {
        "name": target.name,
        "address": target.connection.address,
        "kind": target.kind,
        "ping": "yes" if target.ping else "no",
        "tags": ", ".join(target.tags),
        "plugins": target.plugins,
        "settings": target.settings,
        "later": _rt(request).inventory.needs_credentials(target),
    }
    return await _form(request, values, target)


@router.post("/targets/{target_id}/edit")
async def update_target(request: Request, target_id: str, _: Writer) -> Response:
    return await _save(request, _own_target(request, target_id))


# ------------------------------------------------------------------ service account
async def _bootstrap_page(
    request: Request, target: Target, values: dict[str, Any], errors: list[str] | None = None
) -> Response:
    return await render(
        request,
        "target_bootstrap.html",
        status_code=400 if errors else 200,
        target=target,
        v=values,
        longest=ACCOUNT_KINDS[target.kind],
        needs_host_key=await _rt(request).bootstrap.needs_host_key(target),
        errors=errors or [],
    )


def _bootstrap_target(request: Request, target_id: str) -> Target:
    target = _own_target(request, target_id)
    if not _rt(request).bootstrap.supports(target):
        raise HTTPException(404, "not possible for this kind of target")
    return target


@router.get("/targets/{target_id}/bootstrap", response_class=HTMLResponse)
async def bootstrap_form(request: Request, target_id: str, _: Writer) -> Response:
    target = _bootstrap_target(request, target_id)
    return await _bootstrap_page(request, target, {"account": DEFAULT_ACCOUNT})


@router.post("/targets/{target_id}/bootstrap")
async def bootstrap(request: Request, target_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    target = _bootstrap_target(request, target_id)
    form = await request.form()
    # Shown again after an error. The password and key are not.
    values: dict[str, Any] = {
        "account": str(form.get("account", "")).strip(),
        "administrator": "administrator" in form,
        "take_over": "take_over" in form,
        "admin_username": str(form.get("admin_username", "")).strip(),
    }
    secrets = {k: str(form.get(k, "")) for k in ("admin_password", "admin_ssh_key")}
    try:
        wanted = BootstrapRequest.model_validate({**values, **secrets})
        await _rt(request).bootstrap.run(target_id, wanted)
    except ValidationError as exc:
        return await _bootstrap_page(request, target, values, _messages(exc))
    except TargetError as exc:
        return await _bootstrap_page(request, target, values, exc.messages)
    flash(
        request,
        f"Majakka created the account {wanted.account} on {target.name} and signs in with it now.",
        "success",
    )
    return RedirectResponse("/targets", 303)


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
