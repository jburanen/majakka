"""Audit log page. Read-write only: it shows usernames, addresses and failed sign-ins."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from majakka.core.audit import MAX_RETENTION_DAYS, AuditLog
from majakka.core.auth.models import Principal, Role
from majakka.web import render
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Writer = Annotated[Principal, Depends(require_page(Role.READ_WRITE))]

PAGE_SIZE = 100
CATEGORIES = {
    "auth": "Sign-ins",
    "job": "Jobs",
    "target": "Targets",
    "host_key": "Host keys",
    "inventory": "Inventory",
    "panel": "Panel buttons",
    "dashboard": "Dashboards",
    "user": "Local accounts",
    "login_method": "Login methods",
    "settings": "Settings",
    "setup": "First-run setup",
}
ACTIONS = {
    "auth.login": "Signed in",
    "auth.login_failed": "Sign-in failed",
    "auth.logout": "Signed out",
    "job.submitted": "Started a job",
    "job.finished": "Job finished",
    "target.created": "Added a target",
    "target.updated": "Changed a target",
    "target.deleted": "Deleted a target",
    "target.bootstrapped": "Created a service account",
    "host_key.trusted": "Accepted a host key",
    "host_key.imported": "Imported a host key",
    "host_key.deleted": "Deleted a host key",
    "inventory.refreshed": "Refreshed the inventory",
    "panel.action": "Pressed a panel button",
    "dashboard.changed": "Changed their dashboard",
    "user.created": "Created an account",
    "user.updated": "Changed an account",
    "user.deleted": "Deleted an account",
    "login_method.created": "Added a login method",
    "login_method.updated": "Changed a login method",
    "login_method.deleted": "Deleted a login method",
    "settings.changed": "Changed a setting",
    "setup.completed": "Finished first-run setup",
}


def _audit(request: Request) -> AuditLog:
    return request.app.state.runtime.audit  # type: ignore[no-any-return]


@router.get("/audit", response_class=HTMLResponse)
async def audit_page(
    request: Request, _: Writer, before: int | None = None, category: str = "", q: str = ""
) -> Response:
    audit = _audit(request)
    q = q.strip()
    # One extra entry tells whether there is another page.
    found = await audit.entries(limit=PAGE_SIZE + 1, before=before, category=category, search=q)
    entries = found[:PAGE_SIZE]
    older = ""
    if len(found) > PAGE_SIZE:
        params = {"before": entries[-1].id, "category": category, "q": q}
        older = "/audit?" + urlencode({k: v for k, v in params.items() if v})
    return await render(
        request,
        "audit.html",
        entries=entries,
        older=older,
        paged=before is not None,
        category=category,
        q=q,
        categories=CATEGORIES,
        actions=ACTIONS,
        stats=await audit.stats(),
        retention=await audit.retention_days(),
        max_retention=MAX_RETENTION_DAYS,
    )


@router.post("/audit/retention")
async def set_retention(request: Request, _: Writer) -> Response:
    await verify_csrf(request)
    form = await request.form()
    raw = str(form.get("days", "")).strip()
    try:
        # isdecimal: int() would also take "1_0" or "+5".
        deleted = await _audit(request).set_retention_days(
            int(raw) if raw.isascii() and raw.isdecimal() and len(raw) < 6 else -1
        )
        flash(request, f"Retention saved. {deleted} old entries deleted.", "success")
    except ValueError as exc:
        flash(request, str(exc), "error")
    return RedirectResponse("/audit", 303)
