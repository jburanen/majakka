"""The requests around an upload that goes straight to the server of a plugin, for panels and
drawers: one for the ticket, and one to say how it ended. See static/uploads.js."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import TypeAdapter, ValidationError

from majakka.core.auth.models import Principal
from majakka.core.direct_uploads import UploadRefused, Where, explain
from majakka.core.plugins import ActionResult, UploadProblem
from majakka.core.runtime import Runtime
from majakka.web.security import verify_csrf
from majakka.web.toast_routes import result_toast

MAX_PARAMS = 2_000_000  # characters
MAX_FILE_NAME = 1000
MAX_SIZE = 2**53  # what a number in JavaScript can count
NO_STORE = {"Cache-Control": "no-store"}


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def answer(
    request: Request, principal: Principal, where: Where, action: str, result: ActionResult
) -> dict[str, Any]:
    """As for a button, for both dashboard.js and drawer.js."""
    return {
        "ok": result.ok,
        "message": result.message,
        "errors": result.errors,
        "toast": result_toast(_rt(request), principal, where.source, action, result),
        "view": result.view,
        "href": result.href,
    }


def _failed(
    request: Request, principal: Principal, where: Where, action: str, message: str
) -> Response:
    result = ActionResult(ok=False, message=message, persistent=True)
    return JSONResponse(answer(request, principal, where, action, result), headers=NO_STORE)


async def start_upload(
    request: Request, principal: Principal, where: Where, action: str
) -> Response:
    """Call it after the check that the user may use the panel or drawer."""
    await verify_csrf(request)
    if action not in where.spec.actions:
        raise HTTPException(404, "action not found")
    form = await request.form()
    given, name, size = (str(form.get(k, "")) for k in ("params", "name", "size"))
    if len(given) > MAX_PARAMS:
        raise HTTPException(413, "this is too large")
    try:
        params = TypeAdapter(dict[str, str]).validate_json(given or "{}")
    except ValidationError as exc:
        raise HTTPException(400, "invalid parameters") from exc
    if not 0 < len(name) <= MAX_FILE_NAME:
        raise HTTPException(400, "invalid file name")
    if not (size.isascii() and size.isdecimal() and len(size) < 17 and int(size) <= MAX_SIZE):
        raise HTTPException(400, "invalid size")
    try:
        upload_id, ticket = await _rt(request).direct_uploads.start(
            principal.key,
            where,
            action,
            params,
            name,
            int(size),
            page=request.headers.get("origin", ""),
        )
    except UploadRefused as exc:
        return _failed(request, principal, where, action, str(exc))
    return JSONResponse(
        {"ok": True, "upload": upload_id, "address": ticket.address, "ticket": ticket.ticket},
        headers=NO_STORE,
    )


async def end_upload(
    request: Request, principal: Principal, where: Where, action: str, upload_id: str
) -> Response:
    """``problem`` in the form: empty if the server took the file, one of UploadProblem, or
    "unknown" if the browser does not know."""
    await verify_csrf(request)
    form = await request.form()
    said, status = str(form.get("problem", "")), str(form.get("status", ""))
    code = int(status) if status.isascii() and status.isdecimal() and len(status) == 3 else 0
    uploads = _rt(request).direct_uploads
    try:
        if not said:
            result = await uploads.done(principal.key, where, upload_id)
            return JSONResponse(answer(request, principal, where, action, result))
        if said == "unknown":
            problem, message = await uploads.find_out(where.source, form.get("reached") == "true")
        else:
            try:
                problem = UploadProblem(said)
            except ValueError as exc:
                raise HTTPException(400, "invalid problem") from exc
            message = explain(problem, code)
        await uploads.failed(principal.key, where, upload_id, problem, code)
    except UploadRefused as exc:
        return _failed(request, principal, where, action, str(exc))
    if problem is UploadProblem.CANCELLED:  # they know
        return JSONResponse({"ok": False, "message": "", "toast": None})
    return _failed(request, principal, where, action, message)
