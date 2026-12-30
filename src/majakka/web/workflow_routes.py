"""Workflows: the page with all of them, the page to add or edit one, and running one."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError

from majakka.core import variable_lists
from majakka.core.auth.models import Principal, Role
from majakka.core.maintenance import BEGINS
from majakka.core.plugins.actions import Suggestion
from majakka.core.plugins.base import PluginManifest
from majakka.core.runtime import Runtime
from majakka.core.workflow_spec import (
    OPS,
    Scope,
    StepSpec,
    Value,
    VariableSpec,
    VariableType,
    Workflow,
    WorkflowError,
    WorkflowSpec,
    calls,
    describe,
    refs,
    run_values,
    walk,
    whole_ref,
)
from majakka.core.workflows import WorkflowNotFoundError, suggest_from
from majakka.web import render
from majakka.web.drawers import fragment, go, over, wanted
from majakka.web.security import flash, require_page, verify_csrf
from majakka.web.workflow_diagram import flow, inline

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
Writer = Annotated[Principal, Depends(require_page(Role.OPERATOR))]


def _used(
    workflow: Workflow, manifests: Mapping[str, PluginManifest]
) -> list[tuple[PluginManifest | str, list[str]]]:
    """The plugins with the hosts that they are used on, also in conditions. One that is off has
    its id, and steps that back up have "": both only if they have hosts."""
    hosts: dict[str, dict[str, None]] = {}
    for p in walk(workflow.steps):
        for c in calls(p.step):
            hosts.setdefault(c.plugin, {}).update(dict.fromkeys(c.hosts))
        if p.step.kind == "backup":
            hosts.setdefault("", {}).update(dict.fromkeys(p.step.hosts))
    found = [(manifests.get(i, i), list(on)) for i, on in hosts.items() if on or i in manifests]
    return sorted(found, key=lambda x: (x[0] if isinstance(x[0], str) else x[0].long_name).lower())


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def _workflow(request: Request, workflow_id: str) -> Workflow:
    try:
        return await _rt(request).workflows.get(workflow_id)
    except WorkflowNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


_KINDS = ("action", "backup", "if", "group", "compare", "check")


def _messages(exc: ValidationError) -> list[str]:
    out = []
    for e in exc.errors():
        field, *rest = e["loc"] or ("",)
        said = e["msg"].removeprefix("Value error, ")
        if e["type"] == "too_short" and rest and rest[-1] == "conditions":
            said = "add at least one condition"
        if field == "steps" and rest:
            # With the steps that it is in: "2, then 1". The rest is about the form of the data.
            place = [str(int(x) + 1) if isinstance(x, int) else str(x) for x in rest]
            shown = [x for x in place if x not in _KINDS]
            out.append(f"Step {' '.join(shown)}: {said}")
        elif field == "steps" and e["type"] == "too_short":
            out.append("Add at least one action.")
        elif field in ("variables", "triggers") and rest:
            kind = str(field).removesuffix("s").capitalize()
            what = f" ({rest[-1]})" if len(rest) > 1 and isinstance(rest[-1], str) else ""
            out.append(f"{kind} {int(rest[0]) + 1}{what}: {said}")
        elif field:
            out.append(f"{str(field).capitalize()}: {said}")
        else:
            out.append(f"{said[:1].upper()}{said[1:]}.")
    return out


PARTS = ("steps", "variables", "triggers")  # sent as JSON


async def _editor(
    request: Request,
    workflow: Workflow | None,
    values: dict[str, Any],
    errors: list[str] | None = None,
) -> Response:
    """``values``: name, description, and PARTS."""
    rt = _rt(request)
    hosts: dict[str, list[str]] = {}
    actions = []
    for a in rt.workflows.actions():
        if a.plugin_id not in hosts:
            usable = sorted(rt.host_use.hosts_for(a.plugin_id), key=lambda h: h.name.lower())
            hosts[a.plugin_id] = [h.id for h in usable]
        spec = a.spec.model_dump(mode="json", exclude={"workflow", "timeout_seconds"})
        for shown, f in zip(spec["inputs"], a.spec.inputs, strict=True):
            shown["suggest"] = bool(suggest_from(f))
        actions.append(
            {"plugin": a.plugin_id, "plugin_name": a.plugin_name, "label": a.label, **spec}
        )
    everything = sorted(rt.inventory.all(), key=lambda h: h.name.lower())
    lists = variable_lists.offered(rt.plugins)
    in_lists = await variable_lists.read(rt.plugins, [x.source for x in lists])
    return await render(
        request,
        "workflow.html",
        400 if errors else 200,
        workflow=workflow,
        v=values,
        # For workflow.js.
        data={
            "actions": actions,
            "hosts": hosts,  # the ids of those each plugin uses
            # Also what the hosts of an event are chosen by.
            "all_hosts": [
                {
                    "id": h.id,
                    "name": h.name,
                    "tags": h.tags,
                    "plugins": rt.host_use.plugins_for(h),
                    "os_type": h.os_type,
                    "window": h.maintenance is not None,
                }
                for h in everything
            ],
            "host_plugins": {
                i: m.long_name
                for i, m in sorted(
                    rt.plugins.host_users().items(), key=lambda p: p[1].long_name.lower()
                )
            },
            "os_types": {
                t: rt.inventory.os_types.label(t) for t in sorted({h.os_type for h in everything})
            },
            "needs_window": BEGINS,
            "unsaved": bool(errors),
            **{part: values[part] for part in ("name", "description", *PARTS)},
            "lists": [
                {
                    "source": x.source,
                    "name": f"{x.plugin_name}: {x.spec.name}",
                    "description": x.spec.description,
                    "values": [v.model_dump() for v in in_lists[x.source]],
                }
                for x in lists
            ],
            "events": rt.workflows.events(),
            "ops": OPS,
            "backs_up": rt.jobs.backs_up(),
        },
        shapes={i: rt.plugins.plugins[i].instance.manifest.icon for i in sorted(hosts)},
        time_zone=rt.system.time_zone,
        errors=errors or [],
    )


async def _save(request: Request, workflow: Workflow | None) -> Response:
    await verify_csrf(request)
    form = await request.form()
    values: dict[str, Any] = {k: str(form.get(k, "")).strip() for k in ("name", "description")}
    # Browsers send line breaks as two characters, but count them as one for the maximum length.
    values["description"] = values["description"].replace("\r\n", "\n")
    values |= {part: [] for part in PARTS}
    for part in PARTS:
        try:
            # Forms without the others are from before there were any.
            found = json.loads(str(form.get(part, "" if part == "steps" else "[]")))
            if not isinstance(found, list) or not all(isinstance(s, dict) for s in found):
                raise ValueError
        except (ValueError, RecursionError):  # also what json raises
            return await _editor(request, workflow, values, [f"The {part} could not be read."])
        values[part] = found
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
    return RedirectResponse("/workflows", 303)


MAX_IN_QUESTION = 15  # lines about each host, in the question before a run


async def _question(
    rt: Runtime, workflow: Workflow, values: Mapping[str, Value] | None = None
) -> tuple[str, bool]:
    """To confirm a run: with the hosts that it may restart, and what else that stops. And whether
    there are any. ``values``: of the variables, or else those that are filled in at first."""
    specs = {(a.plugin_id, a.spec.short_name): a.spec for a in rt.workflows.actions()}
    known = values if values is not None else {v.name: v.value for v in workflow.variables}
    scope = Scope({v.name: v for v in workflow.variables}, known, rt.inventory.get)
    ids: dict[str, None] = {}
    for w in walk(workflow.steps):
        spec = specs.get((w.step.plugin, w.step.action)) if isinstance(w.step, StepSpec) else None
        if spec is None:
            continue
        try:
            if spec.may_restart(scope.inputs(spec.inputs, w.step.inputs)):
                ids |= dict.fromkeys(scope.hosts(w.step.hosts))
        except ValueError:  # a host that is gone, or {{this_host}}: not about a restart
            only = {n: v for n, v in w.step.inputs.items() if not refs(v)}
            if spec.may_restart(only):
                ids |= dict.fromkeys(scope.hosts(w.step.hosts))
    parts = [f"Run {workflow.name} now?"]
    for host in filter(None, map(rt.inventory.get, ids)):
        impact = await rt.impact.of(host)
        about = f"It may restart {host.name}" + (", which also stops:" if impact else ".")
        parts.append("\n".join([about, *impact.lines(MAX_IN_QUESTION)]))
    return "\n\n".join(parts), len(parts) > 1


def _labels(rt: Runtime, workflow: Workflow) -> Callable[[Any], str]:
    """What a step is called where they are drawn. An If has its conditions."""
    numbers = {p.step.id: p.number for p in walk(workflow.steps)}
    labels = {(a.plugin_id, a.spec.short_name): a.label for a in rt.workflows.actions()}

    def label(step: Any) -> str:
        if step.kind == "if":
            return f"If {describe(step.condition, numbers, label)}"
        if step.kind == "backup":
            return "Back up hosts"
        name = f"{step.plugin}.{step.action} (not available)"
        return labels.get((step.plugin, step.action), name)

    return label


@router.get("/workflows", response_class=HTMLResponse)
async def workflows(request: Request, _: Reader) -> Response:
    rt = _rt(request)
    found = await rt.workflows.all()
    manifests = {i: p.instance.manifest for i, p in rt.plugins.plugins.items()}
    labels = [(w, _labels(rt, w)) for w in found]
    used = {w.id: _used(w, manifests) for w in found}
    sources = {m.id: m for x in used.values() for m, _ in x if not isinstance(m, str)}
    return await render(
        request,
        "workflows.html",
        workflows=found,
        questions={w.id: (await _question(rt, w))[0] for w in found if not w.asks},
        flows={w.id: inline(w.steps, label) for w, label in labels},
        counts={w.id: len(walk(w.steps)) for w in found},
        used=used,
        sources=sorted(sources.values(), key=lambda m: m.long_name.lower()),
        # What the search finds besides what the table shows.
        words={
            w.id: " ".join(
                [
                    *(label(p.step) for p in walk(w.steps)),
                    *(m.long_name for m, _ in used[w.id] if not isinstance(m, str)),
                ]
            )
            for w, label in labels
        },
        next_runs={w.id: rt.workflow_triggers.next_run(w) for w in found},
        events=rt.workflows.events(),
        titles={w.id: {f"{{{{{v.name}}}}}": v.title for v in w.variables} for w in found},
        names={h.id: h.name for h in rt.inventory.all()},
    )


_EMPTY: dict[str, Any] = {"name": "", "description": "", **{part: [] for part in PARTS}}


@router.get("/workflows/suggestions")
async def suggestions(
    request: Request,
    _: Writer,
    plugin: str,
    action: str,
    field: str,
    host: Annotated[list[str] | None, Query()] = None,
) -> list[Suggestion]:
    """For an input of an action, while someone types: see static/workflow.js."""
    return await _rt(request).workflows.suggestions(plugin, action, field, host or [])


@router.get("/workflows/new", response_class=HTMLResponse)
async def new_workflow(request: Request, _: Writer) -> Response:
    """A page of its own and not a drawer, unlike other forms: a workflow needs the room."""
    return await _editor(request, None, _EMPTY)


@router.post("/workflows/new")
async def create_workflow(request: Request, _: Writer) -> Response:
    return await _save(request, None)


@router.get("/workflows/{workflow_id}/edit", response_class=HTMLResponse)
async def edit_workflow(request: Request, workflow_id: str, _: Writer) -> Response:
    workflow = await _workflow(request, workflow_id)
    return await _editor(request, workflow, workflow.model_dump(mode="json", exclude={"id"}))


@router.post("/workflows/{workflow_id}/edit")
async def update_workflow(request: Request, workflow_id: str, _: Writer) -> Response:
    return await _save(request, await _workflow(request, workflow_id))


def _suggests(rt: Runtime, workflow: Workflow, variable: VariableSpec) -> dict[str, Any] | None:
    """The input that a variable is for, if there are suggestions for it: then the form before a
    run has the same."""
    specs = {(a.plugin_id, a.spec.short_name): a.spec for a in rt.workflows.actions()}
    scope = Scope({}, {v.name: v.value for v in workflow.variables}, rt.inventory.get)
    for w in walk(workflow.steps):
        spec = specs.get((w.step.plugin, w.step.action)) if isinstance(w.step, StepSpec) else None
        for f in spec.inputs if spec else []:
            if whole_ref(w.step.inputs.get(f.name)) == variable.name and suggest_from(f):
                return {
                    "plugin": w.step.plugin,
                    "action": w.step.action,
                    "field": f.name,
                    "several": f.several,
                    "hosts": scope.hosts(w.step.hosts),
                }
    return None


async def _run_form(
    request: Request,
    workflow: Workflow,
    values: Mapping[str, Any],
    errors: list[str] | None = None,
    question: str = "",
) -> Response:
    """The drawer that asks for the variables of a run. ``question``: about what it restarts."""
    rt = _rt(request)
    lists = await variable_lists.read(rt.plugins, [v.source for v in workflow.asks if v.source])
    return await fragment(
        request,
        "workflow_run.html",
        400 if errors or question else 200,
        workflow=workflow,
        values=values,
        suggests={v.name: _suggests(rt, workflow, v) for v in workflow.asks},
        lists=lists,
        hosts=sorted(rt.inventory.all(), key=lambda h: h.name.lower()),
        question=question,
        confirmed=_digest(question),
        errors=errors or [],
    )


def _digest(question: str) -> str:
    return hashlib.sha256(question.encode()).hexdigest() if question else ""


@router.get("/workflows/{workflow_id}/steps", response_class=HTMLResponse)
async def show_steps(request: Request, workflow_id: str, _: Reader) -> Response:
    """The drawer with the steps that do not fit in the table."""
    workflow = await _workflow(request, workflow_id)
    if not wanted(request):
        return over("/workflows", request)
    return await fragment(
        request,
        "workflow_steps.html",
        workflow=workflow,
        flow=flow(workflow.steps, _labels(_rt(request), workflow), vertical=True),
        branches=any(s.kind == "if" for s in workflow.steps),
    )


@router.get("/workflows/{workflow_id}/run", response_class=HTMLResponse)
async def ask_before_run(request: Request, workflow_id: str, _: Writer) -> Response:
    workflow = await _workflow(request, workflow_id)
    if not wanted(request):
        return over("/workflows", request)
    return await _run_form(request, workflow, {v.name: v.value for v in workflow.asks})


@router.post("/workflows/{workflow_id}/run")
async def run_workflow(request: Request, workflow_id: str, principal: Writer) -> Response:
    await verify_csrf(request)
    workflow = await _workflow(request, workflow_id)
    rt = _rt(request)
    form = await request.form()
    given: dict[str, Any] = {}
    for v in workflow.asks:
        name = f"v.{v.name}"
        if v.type is VariableType.HOSTS:
            given[v.name] = [str(x) for x in form.getlist(name)]
        elif v.type is VariableType.BOOL:
            given[v.name] = name in form
        else:
            given[v.name] = str(form.get(name, ""))
    try:
        if workflow.asks:  # else the button already asked
            filled = await variable_lists.filled(rt.plugins, workflow.variables)
            now = workflow.model_copy(update={"variables": filled})
            values = run_values(now, given, rt.inventory.get)
            question, restarts = await _question(rt, workflow, values)
            if restarts and form.get("confirmed") != _digest(question):
                return await _run_form(request, workflow, given, question=question)
        job_id = await rt.jobs.run_workflow(workflow, principal.username, given)
    except WorkflowError as exc:
        if workflow.asks:
            return await _run_form(request, workflow, given, exc.messages)
        flash(request, str(exc), "error")
        return RedirectResponse("/workflows", 303)
    if wanted(request):
        flash(request, f"Started {workflow.name}. See Jobs for its result.", "success")
        return await go(request, "/workflows")
    return RedirectResponse(f"/jobs/{job_id}", 303)


@router.post("/workflows/{workflow_id}/delete")
async def delete_workflow(request: Request, workflow_id: str, _: Writer) -> Response:
    await verify_csrf(request)
    workflow = await _workflow(request, workflow_id)
    await _rt(request).workflows.delete(workflow.id)
    flash(request, f"Deleted {workflow.name}.", "success")
    return RedirectResponse("/workflows", 303)
