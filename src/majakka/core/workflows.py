"""Workflows: actions of plugins on chosen hosts, run in order.

Plugins advertise the actions in their manifest (``ActionSpec.workflow``). This
module keeps the definitions; the job engine runs them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from majakka.core.db import Database, WorkflowRecord
from majakka.core.host_use import HostUse
from majakka.core.inventory import InventoryService
from majakka.core.logbook import AuditLog
from majakka.core.os_types import check
from majakka.core.plugins.actions import ActionSpec
from majakka.core.plugins.manager import PluginManager


class WorkflowError(ValueError):
    """The workflow cannot be saved. The messages are for the user."""

    def __init__(self, *messages: str) -> None:
        super().__init__(" ".join(messages))
        self.messages = list(messages)


class WorkflowNotFoundError(WorkflowError):
    pass


# Whether to back up hosts before a step that installs updates on them: "" is as in the settings of
# the plugins that can, see BackupProvider.
BackupChoice = Literal["", "yes", "no"]


class StepSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plugin: str = Field(max_length=64)  # its id
    action: str = Field(max_length=32)  # ActionSpec.short_name
    hosts: list[str] = Field(default_factory=list, max_length=1000)  # ids
    inputs: dict[str, str | int | bool | None] = Field(default_factory=dict)
    backup: BackupChoice = ""  # only for actions with ActionSpec.patches


class WorkflowSpec(BaseModel):
    """What a user enters to define a workflow."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    steps: list[StepSpec] = Field(min_length=1, max_length=100)


class Workflow(WorkflowSpec):
    id: str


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
        steps = self._check(spec, [])
        rec = WorkflowRecord(
            id=str(uuid.uuid4()), name=spec.name, description=spec.description, steps=steps
        )
        async with self._db.session() as s:
            s.add(rec)
            await s.commit()
        await self._audit.record("workflow.add", spec.name, steps=_labels(steps))
        return _workflow(rec)

    async def update(self, workflow_id: str, spec: WorkflowSpec) -> Workflow:
        async with self._db.session() as s:
            rec = await s.get(WorkflowRecord, workflow_id)
            if rec is None:
                raise WorkflowNotFoundError("There is no such workflow.")
            new = {
                "name": spec.name,
                "description": spec.description,
                "steps": self._check(spec, rec.steps),
            }
            changed = [k for k, v in new.items() if getattr(rec, k) != v]
            for k, v in new.items():
                setattr(rec, k, v)
            await s.commit()
        if changed:
            detail: dict[str, Any] = {"changed": changed}
            if "steps" in changed:
                detail["steps"] = _labels(rec.steps)
            await self._audit.record("workflow.edit", spec.name, **detail)
        return _workflow(rec)

    async def delete(self, workflow_id: str) -> None:
        async with self._db.session() as s:
            rec = await s.get(WorkflowRecord, workflow_id)
            if rec is None:
                raise WorkflowNotFoundError("There is no such workflow.")
            await s.delete(rec)
            await s.commit()
        await self._audit.record("workflow.delete", rec.name)

    def _check(self, spec: WorkflowSpec, saved: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Check every step and complete its inputs. Steps that did not change may stay
        as they are, also if their plugin is off or a host is gone at the moment."""
        errors: list[str] = []
        steps = []
        saved = [StepSpec.model_validate(s).model_dump() for s in saved]  # also older ones
        for number, step in enumerate(spec.steps, 1):
            if step.model_dump() not in saved:
                step, found = self._check_step(step)
                errors += [f"Step {number}: {e}" for e in found]
            steps.append(step.model_dump())
        if errors:
            raise WorkflowError(*errors)
        return steps

    def _check_step(self, step: StepSpec) -> tuple[StepSpec, list[str]]:
        plugin = self._plugins.get(step.plugin)
        action = plugin.manifest.action(step.action) if plugin else None
        if action is None or not action.workflow:
            name = f"{step.plugin}.{step.action}"
            return step, [f"no enabled plugin offers the action {name}."]
        errors = []
        hosts = list(dict.fromkeys(step.hosts))
        if action.uses_hosts:
            usable = {h.id for h in self._host_use.hosts_for(step.plugin)}
            if not hosts:
                errors.append("choose at least one host.")
            for gone in [h for h in hosts if h not in usable]:
                known = self._inventory.get(gone)
                errors.append(
                    f"{known.name} is not used by the plugin."
                    if known
                    else f"the host {gone[:64]} does not exist."
                )
        elif hosts:
            errors.append("this action does not use hosts.")
        checked = check(action.inputs, action.name, step.inputs, [])
        errors += checked.errors
        update = {
            "hosts": hosts,
            "inputs": checked.settings,
            "backup": step.backup if action.patches else "",
        }
        return step.model_copy(update=update), errors


def _workflow(rec: WorkflowRecord) -> Workflow:
    return Workflow.model_validate(
        {"id": rec.id, "name": rec.name, "description": rec.description, "steps": rec.steps}
    )


def _labels(steps: list[dict[str, Any]]) -> list[str]:
    return [f"{s['plugin']}.{s['action']}" for s in steps]
