"""Workflows: actions of plugins on chosen hosts, with conditions between them.

Plugins advertise the actions in their manifest (``ActionSpec.workflow``). This
module keeps the definitions, see workflow_spec.py for what they are made of; the
job engine runs them, and workflow_triggers.py starts those that nobody has to.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from majakka.core import variable_lists
from majakka.core.db import Database, WorkflowRecord
from majakka.core.host_use import HostUse
from majakka.core.inventory import InventoryService
from majakka.core.logbook import AuditLog
from majakka.core.os_types import Checked, check
from majakka.core.plugins.actions import ActionSpec, Suggestion
from majakka.core.plugins.fields import FieldType, InputField, Suggest
from majakka.core.plugins.manager import PluginManager
from majakka.core.workflow_spec import (
    HOST_TYPES,
    BackupChoice,
    BackupStep,
    CheckCondition,
    EventTrigger,
    IfStep,
    Scope,
    StepSpec,
    Value,
    VariableSpec,
    VariableType,
    Workflow,
    WorkflowError,
    WorkflowSpec,
    calls,
    comparisons,
    conditions,
    ref_problem,
    refs,
    walk,
    whole_ref,
)
from majakka.log import get_logger

__all__ = [
    "AvailableAction",
    "BackupChoice",
    "StepSpec",
    "Workflow",
    "WorkflowError",
    "WorkflowNotFoundError",
    "WorkflowService",
    "WorkflowSpec",
]

log = get_logger(__name__)
SUGGEST_TIMEOUT = 3  # seconds for a plugin: it is to answer from what it has
MAX_SUGGESTIONS = 500
# The usual names of inputs, see docs/plugins.md, for plugins that do not say what they want.
USUAL_SUGGESTIONS = {"hostname": Suggest.HOST_NAMES, "ip_address": Suggest.HOST_ADDRESSES}


class WorkflowNotFoundError(WorkflowError):
    pass


@dataclass(frozen=True)
class AvailableAction:
    plugin_id: str
    plugin_name: str
    label: str  # "apt.check", as in the activity log
    spec: ActionSpec


class WorkflowService:
    def __init__(
        self,
        db: Database,
        audit: AuditLog,
        plugins: PluginManager,
        inventory: InventoryService,
        host_use: HostUse,
    ) -> None:
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._inventory = inventory
        self._host_use = host_use
        # Called when a workflow was added, changed or deleted.
        self.on_change: Callable[[], None] = lambda: None
        # The events that can start one: type -> label. Set by the runtime.
        self.events: Callable[[], dict[str, str]] = dict

    def actions(self) -> list[AvailableAction]:
        """What the loaded plugins offer as steps."""
        found = []
        for plugin_id, loaded in self._plugins.plugins.items():
            m = loaded.instance.manifest
            found += [
                AvailableAction(plugin_id, m.long_name, m.log_name(a.short_name), a)
                for a in m.actions
                if a.workflow
            ]
        return sorted(found, key=lambda a: a.label.lower())

    async def all(self) -> list[Workflow]:
        async with self._db.session() as s:
            records = (await s.execute(select(WorkflowRecord))).scalars()
            return sorted(map(_workflow, records), key=lambda w: w.name.lower())

    async def get(self, workflow_id: str) -> Workflow:
        async with self._db.session() as s:
            rec = await s.get(WorkflowRecord, workflow_id)
        if rec is None:
            raise WorkflowNotFoundError("There is no such workflow.")
        return _workflow(rec)

    async def create(self, spec: WorkflowSpec) -> Workflow:
        new = self._check(spec, None, await self._filled(spec))
        rec = WorkflowRecord(id=str(uuid.uuid4()), **new)
        async with self._db.session() as s:
            s.add(rec)
            await s.commit()
        made = _workflow(rec)
        await self._audit.record("workflow.add", spec.name, **_about(made))
        self.on_change()
        return made

    async def update(self, workflow_id: str, spec: WorkflowSpec) -> Workflow:
        filled = await self._filled(spec)
        async with self._db.session() as s:
            rec = await s.get(WorkflowRecord, workflow_id)
            if rec is None:
                raise WorkflowNotFoundError("There is no such workflow.")
            old = _workflow(rec)
            new = self._check(spec, old, filled)
            was = old.model_dump(mode="json")
            changed = [k for k, v in new.items() if was[k] != v]
            for k, v in new.items():
                setattr(rec, k, v)
            await s.commit()
        saved = _workflow(rec)
        if changed:
            about = {k: v for k, v in _about(saved).items() if k in changed}
            await self._audit.record("workflow.edit", spec.name, changed=changed, **about)
            self.on_change()
        return saved

    async def delete(self, workflow_id: str) -> None:
        async with self._db.session() as s:
            rec = await s.get(WorkflowRecord, workflow_id)
            if rec is None:
                raise WorkflowNotFoundError("There is no such workflow.")
            await s.delete(rec)
            await s.commit()
        await self._audit.record("workflow.delete", rec.name)
        self.on_change()

    # ------------------------------------------------------------------ checks
    async def _filled(self, spec: WorkflowSpec) -> dict[str, VariableSpec]:
        found = await variable_lists.filled(self._plugins, spec.variables)
        return {v.name: v for v in found}

    def _check(
        self, spec: WorkflowSpec, saved: Workflow | None, filled: Mapping[str, VariableSpec]
    ) -> dict[str, Any]:
        """Check all of it and complete the inputs. Returns the columns of the record. Steps that
        did not change may stay as they are, also if their plugin is off or a host is gone at the
        moment, but not if what they refer to is no longer there."""
        spec = spec.model_copy(deep=True)
        errors: list[str] = []
        old_variables = {v.name: v for v in saved.variables} if saved else {}
        variables = {v.name: v for v in spec.variables}
        lists = {x.source for x in variable_lists.offered(self._plugins)}
        for v in spec.variables:
            if v == old_variables.get(v.name):
                continue  # such as one with a host that is gone at the moment
            try:
                if v.source and v.source not in lists:
                    raise ValueError(f"no enabled plugin has the list {v.source}")
                v.value = filled[v.name].check(v.value, self._inventory.get)
                if v.value is None and v.required and not v.ask:
                    raise ValueError("enter a value, or let each run ask for it")
            except ValueError as exc:
                errors.append(f"Variable {v.name}: {exc}.")
        if errors:  # the steps would only repeat them
            raise WorkflowError(*errors)
        different = {n for n, v in variables.items() if v != old_variables.get(n)}
        kept = [w.step.model_dump() for w in walk(saved.steps)] if saved else []
        before: list[str] = []
        for w in walk(spec.steps):
            step = w.step
            used = {r.partition(".")[0] for r in _refs_of(step)}
            found = self._references(step, variables, before)
            same = step.model_dump() in kept and (
                not used & different or not any(map(self._offered, calls(step)))
            )
            if not found and not same:
                if isinstance(step, StepSpec):
                    found = self._check_action(step, spec.variables)
                elif isinstance(step, BackupStep):
                    found = self._check_hosts(step, spec.variables)
                elif isinstance(step, IfStep):
                    for c in conditions(step.condition):
                        if isinstance(c, CheckCondition):
                            found += self._check_condition(c, spec.variables)
            errors += [f"Step {w.number}: {e}" for e in found]
            before.append(step.id)
        errors += self._check_triggers(spec, variables, saved)
        if errors:
            raise WorkflowError(*errors)
        return {
            k: v
            for k, v in spec.model_dump(mode="json").items()
            if k in ("name", "description", "steps", "variables", "triggers")
        }

    def _offered(self, step: Any) -> ActionSpec | None:
        if not isinstance(step, StepSpec):
            return None
        plugin = self._plugins.get(step.plugin)
        action = plugin.manifest.action(step.action) if plugin else None
        return action if action and action.workflow else None

    @staticmethod
    def _references(
        step: Any, variables: Mapping[str, VariableSpec], before: Sequence[str]
    ) -> list[str]:
        problems = []
        if isinstance(step, IfStep):
            for c in comparisons(step.condition):
                problems.append(
                    ref_problem(c.left, variables, before) if c.left else "choose what to compare."
                )
                problems += [ref_problem(r, variables, before) for r in refs(c.right)]
        for call in calls(step):
            here = bool(call.hosts)
            for value in call.inputs.values():
                problems += [ref_problem(r, variables, (), here) for r in refs(value)]
        chosen = step.hosts if isinstance(step, BackupStep) else ()
        for entry in (*chosen, *(h for call in calls(step) for h in call.hosts)):
            if (ref := whole_ref(entry)) and (
                ref not in variables or variables[ref].type not in HOST_TYPES
            ):
                problems.append(f"there is no variable {ref} with hosts.")
        return list(filter(None, problems))

    def _check_hosts(
        self, step: StepSpec | BackupStep, variables: Sequence[VariableSpec]
    ) -> list[str]:
        """Also completes them: each once."""
        step.hosts = list(dict.fromkeys(step.hosts))
        if not step.hosts:
            return ["choose at least one host."]
        errors = []
        plugin = step.plugin if isinstance(step, StepSpec) else None
        usable = {h.id for h in (self._host_use.hosts_for(plugin) if plugin else [])}
        for host_id in self._scope(variables).hosts(step.hosts):
            known = self._inventory.get(host_id)
            if known is None:
                errors.append(f"the host {host_id[:64]} does not exist.")
            elif plugin and host_id not in usable:
                errors.append(f"{known.name} is not used by the plugin.")
        return errors

    def _scope(self, variables: Sequence[VariableSpec]) -> Scope:
        """With the values that are known now: those that a run asks for can become others."""
        return Scope({v.name: v for v in variables}, _known(variables), self._inventory.get)

    def _check_action(self, step: StepSpec, variables: Sequence[VariableSpec]) -> list[str]:
        """Also completes its inputs."""
        action = self._offered(step)
        if action is None:
            return [f"no enabled plugin offers the action {step.plugin}.{step.action}."]
        errors = []
        if action.uses_hosts:
            errors += self._check_hosts(step, variables)
        elif step.hosts:
            errors.append("this action does not use hosts.")
        known = {v.name for v in variables if v.value is not None}
        # What only a run knows: checked then.
        later = {
            n
            for n, raw in step.inputs.items()
            if any(r.partition(".")[0] not in known for r in refs(raw))
        }
        errors += _wrong_types(action, step.inputs, {v.name: v for v in variables})
        if errors:
            return errors
        checked = self._try(action, step, variables, later)
        errors += checked.errors
        waits = {
            f.name for f in action.inputs if any(name in later for name in f.when)
        }  # whether these are asked for is not known either
        raw = {n: v for n, v in step.inputs.items() if refs(v) or n in waits}
        step.inputs = checked.settings | raw
        step.backup = step.backup if action.patches else ""
        return errors

    def _check_condition(self, c: CheckCondition, variables: Sequence[VariableSpec]) -> list[str]:
        """Also completes its inputs."""
        step = c.as_step()
        action = self._offered(step)
        if action is None or not action.answers:
            return [f"no enabled plugin can check {c.plugin}.{c.action}."]
        errors = self._check_action(step, variables)
        c.hosts = step.hosts
        c.inputs = {n: v for n, v in step.inputs.items() if n != action.fails_with}
        return errors

    def _try(
        self,
        action: ActionSpec,
        step: StepSpec,
        variables: Sequence[VariableSpec],
        later: set[str],
    ) -> Checked:
        fields = [
            f.model_copy(update={"required": False, "default": None}) if f.name in later else f
            for f in action.inputs
        ]
        given = {n: v for n, v in step.inputs.items() if n not in later}
        try:
            given = self._scope(variables).inputs(action.inputs, given)
        except ValueError as exc:
            return Checked(errors=[str(exc)])
        return check(fields, action.name, given, [])

    def _check_triggers(
        self,
        spec: WorkflowSpec,
        variables: Mapping[str, VariableSpec],
        saved: Workflow | None,
    ) -> list[str]:
        errors = []
        events = self.events()
        for t in spec.triggers:
            given = ""
            if isinstance(t, EventTrigger):
                if t.event not in events and t not in (saved.triggers if saved else []):
                    errors.append(f"Trigger: there is no event {t.event}.")
                given = t.host_variable
                found = variables.get(given)
                if given and (found is None or found.type not in HOST_TYPES or not found.ask):
                    errors.append(
                        f"Trigger: {given} is not a variable for hosts that each run asks for."
                    )
            errors += [
                f"Trigger: nobody is there to enter {v.name}. Give the variable a value, or do not "
                "require one."
                for v in spec.variables
                if v.ask and v.required and v.value is None and v.name != given
            ]
        return list(dict.fromkeys(errors))

    # ------------------------------------------------------------------ suggestions
    async def suggestions(
        self, plugin_id: str, action_name: str, field: str, chosen: Sequence[str]
    ) -> list[Suggestion]:
        """Values for an input. ``chosen``: the ids of the hosts of the step, if any."""
        plugin = self._plugins.get(plugin_id)
        action = plugin.manifest.action(action_name) if plugin else None
        spec = next((f for f in action.inputs if f.name == field), None) if action else None
        if plugin is None or action is None or not action.workflow or spec is None:
            return []
        source = suggest_from(spec)
        if source is None:
            return []
        if source is not Suggest.PLUGIN:
            hosts = sorted(self._inventory.all(), key=lambda h: h.name.lower())
            if source is Suggest.HOST_NAMES:
                return [Suggestion(value=h.name) for h in hosts]
            return [Suggestion(value=h.connection.address, label=h.name[:200]) for h in hosts]
        usable = self._host_use.hosts_for(plugin_id) if action.uses_hosts else []
        wanted = [h for h in usable if h.id in chosen] or usable
        try:
            async with asyncio.timeout(SUGGEST_TIMEOUT):
                found = await plugin.suggestions(action_name, field, wanted)
            return list(dict.fromkeys(found))[:MAX_SUGGESTIONS]
        except Exception as exc:  # noqa: BLE001 - users can still type
            log.error("workflow.suggestions_failed", plugin=plugin_id, error=repr(exc))
            return []


def suggest_from(field: InputField) -> Suggest | None:
    if field.suggest is None and field.type is FieldType.TEXT:
        return USUAL_SUGGESTIONS.get(field.name)
    return field.suggest


def _known(variables: Sequence[VariableSpec]) -> dict[str, Value]:
    return {v.name: v.value for v in variables}


def _refs_of(step: Any) -> list[str]:
    found = comparisons(step.condition) if isinstance(step, IfStep) else []
    values: list[Any] = [c.right for c in found]
    values += step.hosts if isinstance(step, BackupStep) else []
    for call in calls(step):
        values += [*call.inputs.values(), *call.hosts]
    return [c.left for c in found] + [r for v in values for r in refs(v)]


def _wrong_types(
    action: ActionSpec, inputs: Mapping[str, Any], variables: Mapping[str, VariableSpec]
) -> list[str]:
    """Switches and numbers need a variable of their own kind, or one with text that can be one."""
    fits = {
        FieldType.BOOL: (VariableType.BOOL,),
        FieldType.NUMBER: (VariableType.NUMBER, VariableType.TEXT, VariableType.SELECT),
    }
    errors = []
    for f in action.inputs:
        raw = inputs.get(f.name)
        if f.type not in fits or not refs(raw):
            continue
        variable = variables.get(whole_ref(raw))
        if variable is None or variable.type not in fits[f.type]:
            what = "a yes or no" if f.type is FieldType.BOOL else "a number"
            errors.append(f"{f.label}: needs a variable that is {what}.")
    return errors


def _workflow(rec: WorkflowRecord) -> Workflow:
    columns = ("id", "name", "description", "steps", "variables", "triggers")
    return Workflow.model_validate({c: getattr(rec, c) for c in columns})


def _about(w: Workflow) -> dict[str, Any]:
    """For the audit log."""
    steps = [
        f"{s.plugin}.{s.action}" if isinstance(s, StepSpec) else s.kind
        for s in (p.step for p in walk(w.steps))
    ]
    found: dict[str, Any] = {"steps": steps}
    if w.variables:
        found["variables"] = [v.name for v in w.variables]
    if w.triggers:
        found["triggers"] = [
            (t.event if isinstance(t, EventTrigger) else t.cron) + ("" if t.enabled else " (off)")
            for t in w.triggers
        ]
    return found
