"""The page with the logs: the activity log (what was done to hosts), the exception log (issues that
someone accepted) and the audit log (changes to Majakka, and sign-ins).

They are stored apart and shown together. The audit log is only for
administrators: it shows usernames, addresses and failed sign-ins.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.auth.models import Principal, Role
from majakka.core.db import ActivityRecord, AuditRecord, ExceptionRecord
from majakka.core.logbook import (
    ACTIVITY_ACTIONS,
    AUDIT_ACTIONS,
    EXCEPTION_ACTIONS,
    ActivityLog,
    AuditLog,
    ExceptionLog,
)
from majakka.core.runtime import Runtime
from majakka.web import render
from majakka.web.security import require_page

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]

PAGE_SIZE = 100
ACTIVITY, EXCEPTIONS, AUDIT = "activity", "exceptions", "audit"


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _plugin_actions(rt: Runtime) -> dict[str, str]:
    manifests = [p.instance.manifest for p in rt.plugins.plugins.values()]
    return {
        **{m.log_name(a): text for m in manifests for a, text in EXCEPTION_ACTIONS.items()},
        **{m.log_name(a.short_name): a.name for m in manifests for a in m.actions},
    }


# The actions whose subject is not a host, and what it is.
SUBJECTS = {"job.start": "action", "workflow.run": "workflow"}


@dataclass(frozen=True)
class About:
    """What an entry is about: one host, a number of them, or something else by name."""

    name: str | None
    host_id: str | None
    count: int | None
    detail: dict[str, Any]  # the rest


def _about(entry: ActivityRecord | AuditRecord | ExceptionRecord, names: dict[str, str]) -> About:
    detail = dict(entry.detail)
    if isinstance(entry, AuditRecord):
        return About(entry.subject, None, None, detail)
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


@router.get("/logs", response_class=HTMLResponse)
async def logs(
    request: Request,
    principal: Reader,
    log: Annotated[list[str] | None, Query()] = None,
    area: str = "",
    q: str = "",
    host: str = "",
    activity_before: int | None = None,
    exceptions_before: int | None = None,
    audit_before: int | None = None,
) -> Response:
    """``log``: which of them to show, or none for all. ``..._before``: the entry of that log
    to go on from, as each has its own ids."""
    rt, q = _rt(request), q.strip()
    books: dict[str, ActivityLog | AuditLog | ExceptionLog] = {
        ACTIVITY: rt.activity,
        EXCEPTIONS: rt.exceptions,
    }
    if principal.can_administer():
        books[AUDIT] = rt.audit
    chosen = [name for name in books if name in (log or [])]
    # The audit log does not know about hosts.
    shown = [ACTIVITY, EXCEPTIONS] if host else chosen or list(books)
    before = {
        ACTIVITY: activity_before,
        EXCEPTIONS: exceptions_before,
        AUDIT: audit_before,
    }
    # One extra entry tells whether there is another page.
    query: dict[str, Any] = {"limit": PAGE_SIZE + 1, "area": area, "search": q}
    found: list[list[tuple[str, Any]]] = []
    if ACTIVITY in shown:
        where = ActivityRecord.host_id == host if host else None
        entries = await rt.activity.entries(**query, before=activity_before, where=where)
        found.append([(ACTIVITY, e) for e in entries])
    if EXCEPTIONS in shown:
        where = ExceptionRecord.host_id == host if host else None
        accepted = await rt.exceptions.entries(**query, before=exceptions_before, where=where)
        found.append([(EXCEPTIONS, e) for e in accepted])
    if AUDIT in shown:
        found.append([(AUDIT, e) for e in await rt.audit.entries(**query, before=audit_before)])
    merged = list(heapq.merge(*found, key=lambda e: e[1].at, reverse=True))
    rows = merged[:PAGE_SIZE]
    older = ""
    if len(merged) > PAGE_SIZE:
        last = before | {name: e.id for name, e in rows}
        params: dict[str, Any] = {"log": chosen, "area": area, "q": q, "host": host}
        params |= {f"{name}_before": last[name] for name in shown}
        older = "/logs?" + urlencode({k: v for k, v in params.items() if v}, doseq=True)
    names = {h.id: h.name for h in rt.inventory.all()}
    areas = {a for book in books.values() for a in await book.areas()}
    return await render(
        request,
        "logs.html",
        rows=[(name, e, _about(e, names)) for name, e in rows],
        older=older,
        paged=any(before.values()),
        chosen=chosen,
        area=area,
        areas=sorted(areas, key=str.lower),
        q=q,
        host=host,
        host_name=names.get(host, host),
        actions={**AUDIT_ACTIONS, **ACTIVITY_ACTIONS, **_plugin_actions(rt)},
        stats={name: await book.stats() for name, book in books.items()},
        kept={name: await book.retention_days() for name, book in books.items()},
    )


@router.get("/activity")
@router.get("/audit")
async def old_address(request: Request, principal: Reader) -> Response:
    """Each log had its own page before 0.1.51. For bookmarks."""
    given = {k: v for k, v in request.query_params.items() if k in ("area", "q", "host")}
    query = urlencode({"log": request.url.path.strip("/"), **given})
    return RedirectResponse(f"/logs?{query}", 303)
