"""Workflows: the page with all of them, the drawer to add or edit one, and running one."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from majakka.core.auth.models import Principal, Role
from majakka.core.runtime import Runtime
from majakka.core.workflows import Workflow, WorkflowError, WorkflowNotFoundError, WorkflowSpec
from majakka.web import render
from majakka.web.drawers import fragment, go, over, wanted
from majakka.web.security import flash, require_page, verify_csrf

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Writer = Annotated[Principal, Depends(require_page(Role.OPERATOR))]


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def _workflow(request: Request, workflow_id: str) -> Workflow:
    try:
        return await _rt(request).workflows.get(workflow_id)
    except WorkflowNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


def _messages(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        field, *rest = e["loc"] or ("workflow",)
        if field == "steps" and rest:
            out.append(f"Step {int(rest[0]) + 1}: {'.'.join(map(str, rest[1:]))}: {e['msg']}")
        elif field == "steps" and e["type"] == "too_short":
            out.append("Add at least one action.")
        else:
            out.append(f"{str(field).capitalize()}: {e['msg']}")
    return out


async def _editor(
    request: Request,
    workflow: Workflow | None,
    values: dict[str, Any],
    errors: list[str] | None = None,
) -> Response:
    """``values``: name, description, steps."""
    rt = _rt(request)
    hosts: dict[str, list[dict[str, str]]] = {}
    actions = []
    for a in rt.workflows.actions():
        if a.plugin_id not in hosts:
            usable = sorted(rt.host_use.hosts_for(a.plugin_id), key=lambda h: h.name.lower())
            hosts[a.plugin_id] = [{"id": h.id, "name": h.name} for h in usable]
        actions.append(
            {
                "plugin": a.plugin_id,
                "plugin_name": a.plugin_name,
                "label": a.label,
                **a.spec.model_dump(mode="json", exclude={"workflow", "timeout_seconds"}),
            }
        )
    return await fragment(
        request,
        "workflow.html",
        400 if errors else 200,
        workflow=workflow,
        v=values,
        # For workflow.js.
        data={
            "actions": actions,
            "hosts": hosts,  # those each plugin uses
            "names": {h.id: h.name for h in rt.inventory.all()},
            "steps": values["steps"],
            "backs_up": rt.jobs.backs_up(),
        },
        plugins=sorted({(a["plugin"], a["plugin_name"]) for a in actions}, key=lambda p: p[1]),
        errors=errors or [],
    )


async def _save(request: Request, workflow: Workflow | None) -> Response:
    await verify_csrf(request)
    form = await request.form()
    values: dict[str, Any] = {k: str(form.get(k, "")).strip() for k in ("name", "description")}
    values["steps"] = []
    try:
        steps = json.loads(str(form.get("steps", "")))
        if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
            raise ValueError
    except ValueError:  # also what json raises
        return await _editor(request, workflow, values, ["The steps could not be read."])
    values["steps"] = steps
    service = _rt(request).workflows
    try:
        spec = WorkflowSpec.model_validate(values)
        if workflow is None:
            saved = await service.create(spec)
        else:
            saved = await service.update(workflow.id, spec)
    except ValidationError as exc:
        return await _editor(request, workflow, values, _messages(exc))
    except WorkflowError as exc:
        return await _editor(request, workflow, values, exc.messages)
    flash(request, f"Saved {saved.name}.", "success")
    return await go(request, "/workflows")


MAX_IN_QUESTION = 15  # lines about each host, in the question before a run


async def _question(rt: Runtime, workflow: Workflow) -> str:
    """To confirm a run: with the hosts that it may restart, and what else that stops."""
    specs = {(a.plugin_id, a.spec.short_name): a.spec for a in rt.workflows.actions()}
    ids: dict[str, None] = {}
    for s in workflow.steps:
        spec = specs.get((s.plugin, s.action))
        if spec and spec.may_restart(s.inputs):
            ids |= dict.fromkeys(s.hosts)
    parts = [f"Run {workflow.name} now?"]
    for host in filter(None, map(rt.inventory.get, ids)):
        impact = await rt.impact.of(host)
        about = f"It may restart {host.name}" + (", which also stops:" if impact else ".")
        parts.append("\n".join([about, *impact.lines(MAX_IN_QUESTION)]))
    return "\n\n".join(parts)


@router.get("/workflows", response_class=HTMLResponse)
async def workflows(request: Request, _: Reader) -> Response:
    rt = _rt(request)
    found = await rt.workflows.all()
    return await render(
        request,
        "workflows.html",
        workflows=found,
        questions={w.id: await _question(rt, w) for w in found},
        labels={(a.plugin_id, a.spec.short_name): a.label for a in rt.workflows.actions()},
        names={h.id: h.name for h in rt.inventory.all()},
    )


@router.get("/workflows/new", response_class=HTMLResponse)
async def new_workflow(request: Request, _: Writer) -> Response:
    if not wanted(request):
        return over("/workflows", request)
    return await _editor(request, None, {"name": "", "description": "", "steps": []})


@router.post("/workflows/new")
async def create_workflow(request: Request, _: Writer) -> Response:
    return await _save(request, None)


@router.get("/workflows/{workflow_id}/edit", response_class=HTMLResponse)
async def edit_workflow(request: Request, workflow_id: str, _: Writer) -> Response:
    workflow = await _workflow(request, workflow_id)
    if not wanted(request):
        return over("/workflows", request)
    return await _editor(request, workflow, workflow.model_dump(exclude={"id"}))


@router.post("/workflows/{workflow_id}/edit")
async def update_workflow(request: Request, workflow_id: str, _: Writer) -> Response:
    return await _save(request, await _workflow(request, workflow_id))


@router.post("/workflows/{workflow_id}/run")
async def run_workflow(request: Request, workflow_id: str, principal: Writer) -> Response:
    await verify_csrf(request)
    workflow = await _workflow(request, workflow_id)
    job_id = await _rt(request).jobs.run_workflow(workflow, principal.username)
    return RedirectResponse(f"/jobs/{job_id}", 303)


@router.post("/workflows/{workflow_id}/delete")
async def delete_workflow(request: Request, workflow_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    workflow = await _workflow(request, workflow_id)
    await _rt(request).workflows.delete(workflow.id)
    flash(request, f"Deleted {workflow.name}.", "success")
    return await go(request, "/workflows")
