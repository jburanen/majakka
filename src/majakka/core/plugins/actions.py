"""Actions: what a plugin can do. Part of the public plugin API.

A plugin lists every action in ``PluginManifest.actions``. The activity log names
each one ``<plugin short name>.<action short name>``, such as ``apt.check``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from majakka.core.plugins.fields import FieldType, InputField, check_fields


class Suggestion(BaseModel):
    """A value for an input of an action, from Plugin.suggestions() (since plugin API 9.7)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str = Field(min_length=1, max_length=1000)  # what goes in the field
    label: str = Field(default="", max_length=200)  # what it is, if the value does not say so


class ListSpec(BaseModel):
    """A list that variables of workflows can take their choices from, such as the rules there are.
    Plugin.list_values() has what is in it (since plugin API 9.9)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")  # workflows are stored with it
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)


class ActionSpec(BaseModel):
    """One action. Core runs it through ``Plugin.run_action()`` as a step of a workflow, and
    in the jobs that the plugin starts with ``ctx.start_job()``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    short_name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")  # for the logs
    name: str = Field(min_length=1, max_length=80)  # for people
    description: str = ""
    # True: runs on hosts, once for each. False: runs once, for what is not a host.
    uses_hosts: bool = False
    # Offer it as a step in workflows.
    workflow: bool = False
    # What a workflow step asks for. A field with the same name and type as one in an
    # earlier step, of any plugin, is filled in with the value entered there.
    inputs: list[InputField] = Field(default_factory=list)
    # Jobs give up on one run (on one host) after this long.
    timeout_seconds: int = Field(default=3600, ge=1, le=86_400)

    # True: it changes nothing on the host, so it may run outside the maintenance window (since
    # plugin API 8.2). The action of PluginManifest.refresh always may.
    reads_only: bool = False
    # The BOOL input with which it only simulates, such as "dry_run": then the same goes for it.
    simulates_with: str = ""
    # True: it installs updates on the host, whatever they are of: packages, Windows, or the images
    # of containers. Core shows when each host last had one that worked, without a simulation
    # (since plugin API 8.3).
    patches: bool = False
    # True: it makes a backup of the host it runs on, and waits until that is there. Workflows
    # offer it, so it needs ``workflow`` (since plugin API 8.7).
    backs_up: bool = False

    # The BOOL input that allows it to restart the host, such as "allow_reboot": core then says
    # beforehand what else that stops (since plugin API 8.4). Return ActionResult.restarted too.
    restarts_with: str = ""

    # It answers a question: what is so if the answer is yes, such as "a DNS record is there". The
    # conditions of workflows offer it, so it needs ``workflow`` and ``reads_only``. Return
    # ActionResult.answer (since plugin API 9.8).
    answers: str = Field(default="", max_length=80)
    # The BOOL input with which the action fails if the answer is no, such as "must". Conditions
    # do not ask for it, and set it to False (since plugin API 9.8).
    fails_with: str = ""

    def may_restart(self, inputs: Mapping[str, Any]) -> bool:
        return (
            bool(self.restarts_with)
            and inputs.get(self.restarts_with) is True
            and not self.only_reads(inputs)
        )

    def only_reads(self, inputs: Mapping[str, Any]) -> bool:
        return self.reads_only or (
            bool(self.simulates_with) and inputs.get(self.simulates_with) is True
        )

    @model_validator(mode="after")
    def _consistent(self) -> ActionSpec:
        check_fields(self.inputs)
        if any(f.is_secret for f in self.inputs):
            # Workflows and jobs are stored in the database, which never holds secrets.
            raise ValueError("inputs cannot be secrets: use the credentials of the host")
        switches = {f.name for f in self.inputs if f.type is FieldType.BOOL}
        if self.simulates_with and self.simulates_with not in switches:
            raise ValueError("simulates_with needs one of the inputs, of the type BOOL")
        if self.restarts_with and (self.restarts_with not in switches or not self.uses_hosts):
            raise ValueError("restarts_with needs one of the inputs, of the type BOOL, and hosts")
        if self.answers and not (self.workflow and self.reads_only):
            raise ValueError("answers is for an action that only reads and that workflows can use")
        if self.fails_with and (self.fails_with not in switches or not self.answers):
            raise ValueError("fails_with needs one of the inputs, of the type BOOL, and answers")
        if self.patches and (self.reads_only or not self.uses_hosts):
            raise ValueError("patches is for an action that changes hosts")
        if self.backs_up and not (self.uses_hosts and self.workflow):
            raise ValueError("backs_up is for an action on hosts that workflows can use")
        if self.backs_up and any(f.required and f.default is None for f in self.inputs):
            raise ValueError("an action with backs_up cannot have inputs that are required")
        return self
