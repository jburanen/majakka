"""The activity log (what was done to hosts) and the audit log (changes to Majakka).

Both pages work the same. The audit log is read-write only: it shows usernames,
addresses and failed sign-ins.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.db import ActivityRecord
from majakka.core.logbook import (
    ACTIVITY_ACTIONS,
    AUDIT_ACTIONS,
    MAX_RETENTION_DAYS,
    ActivityLog,
    AuditLog,
)
from majakka.core.runtime import Runtime
from majakka.web import render
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]

PAGE_SIZE = 100


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _plugin_actions(rt: Runtime) -> dict[str, str]:
    manifests = [p.instance.manifest for p in rt.plugins.plugins.values()]
    return {m.log_name(a.short_name): a.name for m in manifests for a in m.actions}


# The actions whose subject is not a host, and what it is.
SUBJECTS = {"job.start": "action", "workflow.run": "workflow"}


@dataclass(frozen=True)
class About:
    """What an entry of the activity log is about: one host, or a number of them."""

    host: str | None
    host_id: str | None
    count: int | None
    detail: dict[str, Any]  # the rest


def _about(entry: ActivityRecord, names: dict[str, str]) -> About:
    detail = dict(entry.detail)
    if entry.host_id:
        return About(entry.subject or entry.host_id, entry.host_id, None, detail)
    hosts = detail.pop("hosts", None)  # ids, or how many
    host = entry.subject
    if host and (kind := SUBJECTS.get(entry.action)):
        detail, host = {kind: host, **detail}, None
    if isinstance(hosts, int):
        return About(host, None, hosts, detail)
    if hosts and len(hosts) > 1:
        return About(host, None, len(hosts), detail)
    if hosts:
        return About(names.get(hosts[0], hosts[0]), hosts[0], None, detail)
    return About(host, None, None, detail)


async def _page(
    request: Request,
    book: AuditLog | ActivityLog,
    actions: dict[str, str],
    *,
    before: int | None,
    area: str,
    q: str,
    host: str = "",
    **ctx: Any,
) -> Response:
    q = q.strip()
    # One extra entry tells whether there is another page.
    found = await book.entries(
        limit=PAGE_SIZE + 1,
        before=before,
        area=area,
        search=q,
        where=ActivityRecord.host_id == host if host else None,
    )
    entries = found[:PAGE_SIZE]
    path = request.url.path
    older = ""
    if len(found) > PAGE_SIZE:
        params = {"before": entries[-1].id, "area": area, "q": q, "host": host}
        older = f"{path}?" + urlencode({k: v for k, v in params.items() if v})
    return await render(
        request,
        "log.html",
        path=path,
        entries=entries,
        older=older,
        filtered=bool(q or area or host or before is not None),
        area=area,
        areas=await book.areas(),
        q=q,
        host=host,
        actions=actions,
        stats=await book.stats(),
        retention=await book.retention_days(),
        max_retention=MAX_RETENTION_DAYS,
        **ctx,
    )


@router.get("/activity", response_class=HTMLResponse)
async def activity_page(
    request: Request,
    _: Reader,
    before: int | None = None,
    area: str = "",
    q: str = "",
    host: str = "",
) -> Response:
    rt = _rt(request)
    names = {h.id: h.name for h in rt.inventory.all()}
    return await _page(
        request,
        rt.activity,
        {**ACTIVITY_ACTIONS, **_plugin_actions(rt)},
        before=before,
        area=area,
        q=q,
        host=host,
        title="Activity log",
        intro="What Majakka and its plugins did to your hosts.",
        activity=True,
        about=lambda e: _about(e, names),
        host_name=names.get(host, host),
    )


@router.get("/audit", response_class=HTMLResponse)
async def audit_page(
    request: Request, _: Writer, before: int | None = None, area: str = "", q: str = ""
) -> Response:
    return await _page(
        request,
        _rt(request).audit,
        AUDIT_ACTIONS,
        before=before,
        area=area,
        q=q,
        title="Audit log",
        intro="Changes to Majakka's configuration, and sign-ins.",
        activity=False,
    )


async def _set_retention(request: Request, book: AuditLog | ActivityLog, page: str) -> Response:
    await verify_csrf(request)
    form = await request.form()
    raw = str(form.get("days", "")).strip()
    try:
        # isdecimal: int() would also take "1_0" or "+5".
        deleted = await book.set_retention_days(
            int(raw) if raw.isascii() and raw.isdecimal() and len(raw) < 6 else -1
        )
        flash(request, f"Retention saved. {deleted} old entries deleted.", "success")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse(page, 303)


@router.post("/activity/retention")
async def set_activity_retention(request: Request, _: Writer) -> Response:
    return await _set_retention(request, _rt(request).activity, "/activity")


@router.post("/audit/retention")
async def set_audit_retention(request: Request, _: Writer) -> Response:
    return await _set_retention(request, _rt(request).audit, "/audit")
