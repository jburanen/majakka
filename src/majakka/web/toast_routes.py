"""Toasts for the signed-in user, fetched by majakka.js, and the drawer with those not dismissed."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response

from majakka.core.auth.models import Principal, Role
from majakka.core.models import ToastLevel
from majakka.core.plugins import ActionResult
from majakka.core.runtime import Runtime
from majakka.core.toasts import ALERTS, Toast
from majakka.web.drawers import fragment, over, wanted
from majakka.web.security import notices, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def toast_json(rt: Runtime, toast: Toast) -> dict[str, Any]:
    plugin = rt.plugins.get(toast.source)
    return {
        "id": toast.id,
        "source": plugin.manifest.long_name if plugin else "",
        "message": toast.message,
        "level": toast.level.value,
        "persistent": toast.persistent,
        "job": toast.job_id,
    }


def result_toast(
    rt: Runtime, principal: Principal, source: str, action: str, result: ActionResult
) -> dict[str, Any] | None:
    """What a button did, for the user who pressed it. None: there is nothing to say. Only what
    changed something, or stays until it is dismissed, is in the notifications."""
    if not result.message:
        return None
    plugin = rt.plugins.get(source)
    spec = plugin.manifest.action(action) if plugin else None
    changed = result.changed and spec is not None and not spec.reads_only
    toast = rt.toasts.add(
        source,
        result.message,
        level=ToastLevel.SUCCESS if result.ok else ToastLevel.ERROR,
        persistent=result.persistent,
        owner=principal.key,
        job_id=result.job_id,
        notice=changed or result.persistent,
    )
    return toast_json(rt, toast)


NOTICES_HEADER = "X-Majakka-Notices"  # how many are in the notifications
ALERTS_HEADER = (
    "X-Majakka-Alerts"  # how many of them are warnings or errors, for the dot on the bell
)
JOBS_HEADER = "X-Majakka-Jobs"  # how many jobs are queued or running, for the sidebar
PLUGINS_HEADER = "X-Majakka-Plugins"  # the plugins running an action now, for the sidebar


@router.get("/toasts")
async def toasts(
    request: Request, response: Response, principal: Reader, after: int = 0
) -> list[dict[str, Any]]:
    rt = _rt(request)
    response.headers[JOBS_HEADER] = str(rt.jobs.busy())
    response.headers[PLUGINS_HEADER] = ",".join(rt.jobs.working())
    kept = notices(request, principal)
    response.headers[NOTICES_HEADER] = str(len(kept))
    response.headers[ALERTS_HEADER] = str(sum(t.level in ALERTS for t in kept))
    return [toast_json(rt, t) for t in rt.toasts.pending(principal, after)]


@router.get("/notifications")
async def notifications(request: Request, principal: Reader) -> Response:
    if not wanted(request):
        return over("/", request)
    rt = _rt(request)
    found = [toast_json(rt, t) | {"at": t.at} for t in notices(request, principal)]
    return await fragment(request, "_notifications.html", toasts=found)


@router.post("/notifications/dismiss")
async def dismiss_until(
    request: Request, principal: Reader, until: Annotated[int, Form()]
) -> Response:
    await verify_csrf(request)
    _rt(request).toasts.dismiss_until(principal, until)
    return Response(status_code=204)


@router.post("/toasts/{toast_id}/dismiss")
async def dismiss(request: Request, toast_id: int, principal: Reader) -> Response:
    await verify_csrf(request)
    _rt(request).toasts.dismiss(principal, toast_id)
    return Response(status_code=204)
