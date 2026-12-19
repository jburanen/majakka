"""SSH host keys: the stored keys, importing them, and accepting a host's key."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from majakka.core.auth.models import Principal, Role
from majakka.core.host_keys import (
    HostKey,
    HostKeyError,
    KeyState,
    compare,
    display,
    endpoint,
    parse_key,
)
from majakka.core.models import Host
from majakka.core.runtime import Runtime
from majakka.web import render
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]

MAX_IMPORT = 1_000_000  # bytes


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


# ------------------------------------------------------------------ all stored keys
@router.get("/settings/host-keys", response_class=HTMLResponse)
async def host_keys(request: Request, _: Reader) -> Response:
    rt = _rt(request)
    names: dict[tuple[str, int], list[str]] = {}
    for t in rt.inventory.all():
        names.setdefault(endpoint(t), []).append(t.name)
    return await render(
        request,
        "settings/host_keys.html",
        keys=await rt.host_keys.all(),
        names=names,
        display=display,
    )


@router.post("/settings/host-keys/import")
async def import_host_keys(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    text = str(form.get("known_hosts", ""))
    upload = form.get("file")
    if isinstance(upload, UploadFile):
        text += "\n" + (await upload.read(MAX_IMPORT + 1)).decode("utf-8", "replace")
    if not text.strip():
        flash(request, "Paste host keys or choose a file.", "error")
    elif len(text) > MAX_IMPORT:
        flash(request, "That is too large to import.", "error")
    else:
        rt = _rt(request)
        done = await rt.host_keys.import_text(text, rt.inventory.all())
        flash(
            request,
            f"Imported {done.added} host key(s). {done.replaced} replaced, "
            f"{done.unchanged} already known.",
            "success" if done.added or done.unchanged else "warning",
        )
        if done.skipped:
            # The flash travels in the session cookie, so it must stay short.
            more = f", and {len(done.skipped) - 3} more" if len(done.skipped) > 3 else ""
            flash(request, f"Skipped {'; '.join(done.skipped[:3])}{more}.", "error")
    return RedirectResponse("/settings/host-keys", 303)


@router.post("/settings/host-keys/{key_id}/delete")
async def delete_host_key(request: Request, key_id: int, _: Writer) -> Response:
    await verify_csrf(request)
    try:
        await _rt(request).host_keys.delete(key_id)
        flash(request, "Host key deleted.", "success")
    except HostKeyError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/settings/host-keys", 303)


# ------------------------------------------------------------------ one host
def _ssh_host(request: Request, host_id: str) -> Host:
    host = _rt(request).inventory.get(host_id)
    if host is None or host.connection.transport != "ssh":
        raise HTTPException(404, "host not found, or it does not use SSH")
    return host


async def _host_page(
    request: Request, host: Host, offered: list[HostKey] | None = None, error: str = ""
) -> Response:
    rt = _rt(request)
    known, source = await rt.host_keys.known(host)
    states = compare(offered or [], known)
    return await render(
        request,
        "host_ssh_keys.html",
        host=host,
        address=display(*endpoint(host)),
        own=rt.inventory.is_own(host.id),
        known=known,
        source=source.value,
        offered=offered,
        states=states,
        # Nothing matches, or a key of a known type is another one.
        changed=bool(offered and known)
        and (KeyState.CHANGED in states.values() or KeyState.TRUSTED not in states.values()),
        up_to_date=bool(states) and set(states.values()) == {KeyState.TRUSTED},
        errors=[error] if error else [],
    )


@router.get("/hosts/{host_id}/host-keys", response_class=HTMLResponse)
async def host_host_keys(request: Request, host_id: str, _: Reader) -> Response:
    return await _host_page(request, _ssh_host(request, host_id))


@router.post("/hosts/{host_id}/host-keys/scan", response_class=HTMLResponse)
async def scan_host(request: Request, host_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    host = _ssh_host(request, host_id)
    try:
        return await _host_page(request, host, await _rt(request).host_keys.scan(host))
    except HostKeyError as exc:
        return await _host_page(request, host, error=str(exc))


@router.post("/hosts/{host_id}/host-keys/trust")
async def trust_host(request: Request, host_id: str, _: Writer) -> Response:
    """Accept the keys that were on the page, not whatever is presented now."""
    await verify_csrf(request)
    host = _ssh_host(request, host_id)
    form = await request.form()
    at = endpoint(host)
    try:
        if form.get("address") != display(*at):
            raise HostKeyError("The host's address has changed. Fetch its host key again.")
        await _rt(request).host_keys.trust(*at, [parse_key(str(k)) for k in form.getlist("key")])
    except HostKeyError as exc:
        return await _host_page(request, host, error=str(exc))
    flash(request, f"The host key of {host.name} is trusted.", "success")
    rt = _rt(request)
    if rt.inventory.needs_credentials(host) and rt.bootstrap.supports(host):
        return RedirectResponse(f"/hosts/{host_id}/bootstrap", 303)
    return RedirectResponse(f"/hosts/{host_id}/host-keys", 303)
