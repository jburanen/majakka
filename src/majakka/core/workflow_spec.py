"""What a workflow is made of: steps, the conditions between them, variables, and what starts it.

Values refer to others as ``{{name}}``: a variable of the workflow, ``{{name.address}}`` of one that
is a host, or ``{{this_host.name}}`` for the host that the action runs on. Conditions can also ask
what came of an earlier step, as ``steps.s1.status``, or have a plugin look something up. Values are
filled in once and never read again as references, so what a user enters for a variable is only ever
text.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StringConstraints,
    Tag,
    field_validator,
    model_validator,
)

from majakka.core.models import Host
from majakka.core.os_types import check_value
from majakka.core.plugins.fields import FieldName, FieldType, InputField
from majakka.core.schedule import check_cron

MAX_STEPS = 100  # also those in branches
MAX_DEPTH = 5  # conditions in conditions
MAX_TEXT = 20_000  # characters of one value
THIS_HOST = "this_host"
RESERVED = frozenset({THIS_HOST, "steps"})  # not for variables
STEP_PARTS = ("status", "message", "output")
HOST_PARTS = ("name", "address")
_REF = re.compile(r"\{\{\s*([a-z][a-z0-9_]*(?:\.[a-z0-9_]+){0,2})\s*\}\}")

Value = str | int | bool | list[str] | None


class WorkflowError(ValueError):
    """The workflow cannot be saved, or not run. The messages are for the user."""

    def __init__(self, *messages: str) -> None:
        super().__init__(" ".join(messages))
        self.messages = list(messages)


# ------------------------------------------------------------------ variables
class VariableType(StrEnum):
    TEXT = "text"
    NUMBER = "number"
    BOOL = "bool"
    SELECT = "select"
    HOST = "host"  # the id of one
    HOSTS = "hosts"  # the ids of some


HOST_TYPES = (VariableType.HOST, VariableType.HOSTS)


class VariableSpec(BaseModel):
    """A value that the steps can use. Never a secret: it is stored and logged as it is."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: FieldName
    label: str = Field(default="", max_length=80)  # for the form before a run
    type: VariableType = VariableType.TEXT
    choices: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=100
    )
    # Instead of choices: a list of a plugin, "<plugin id>.<list id>". See variable_lists.py.
    source: str = Field(default="", pattern=r"^([a-z][a-z0-9_]{1,63}\.[a-z][a-z0-9_]{0,31})?$")
    # True: each run asks for it, with ``value`` filled in. False: it is always ``value``.
    ask: bool = False
    required: bool = True
    value: Value = None

    @property
    def title(self) -> str:
        return self.label or self.name

    @model_validator(mode="after")
    def _consistent(self) -> VariableSpec:
        if self.name in RESERVED:
            raise ValueError(f"{self.name} is a name that Majakka uses itself")
        if self.source and self.choices:
            raise ValueError(f"{self.name}: a list of a plugin has choices of its own")
        if (self.type is VariableType.SELECT) != bool(self.choices or self.source):
            raise ValueError(f"{self.name}: a list needs choices, and only a list has them")
        return self

    def check(self, value: Value, host: Callable[[str], Host | None]) -> Value:
        """The value in its usual form, or None for none. Raises ValueError for the user."""
        if self.type in HOST_TYPES:
            ids = [value] if isinstance(value, str) else value or []
            if not isinstance(ids, list):
                raise ValueError("choose a host")
            ids = list(dict.fromkeys(i for i in ids if i))
            if gone := [i for i in ids if host(i) is None]:
                raise ValueError(f"the host {gone[0][:64]} does not exist")
            if self.type is VariableType.HOSTS:
                return ids or None
            if len(ids) > 1:
                raise ValueError("choose one host")
            return ids[0] if ids else None
        if isinstance(value, str):
            value = value.replace("\r\n", "\n").strip()
        if value is None or value == "":
            return False if self.type is VariableType.BOOL else None
        if self.source and not self.choices:
            raise ValueError("the list of the plugin is empty, or not available now")
        if self.source and value not in self.choices:
            raise ValueError(f"{str(value)[:64]} is not in the list of the plugin")
        as_field = InputField(
            name=self.name,
            label=self.title,
            type=FieldType(self.type),
            choices={c: c for c in self.choices},
            max_length=MAX_TEXT,
        )
        return check_value(as_field, value)


# ------------------------------------------------------------------ conditions
class Op(StrEnum):
    EQUAL = "eq"
    NOT_EQUAL = "ne"
    CONTAINS = "contains"
    NOT_CONTAINS = "not_contains"
    LESS = "lt"
    AT_MOST = "le"
    MORE = "gt"
    AT_LEAST = "ge"
    EMPTY = "empty"
    NOT_EMPTY = "not_empty"


OPS = {
    Op.EQUAL: "is",
    Op.NOT_EQUAL: "is not",
    Op.CONTAINS: "contains",
    Op.NOT_CONTAINS: "does not contain",
    Op.LESS: "is less than",
    Op.AT_MOST: "is at most",
    Op.MORE: "is more than",
    Op.AT_LEAST: "is at least",
    Op.EMPTY: "is empty",
    Op.NOT_EMPTY: "is not empty",
}
_NUMBERS: dict[Op, Callable[[int, int], bool]] = {
    Op.LESS: lambda a, b: a < b,
    Op.AT_MOST: lambda a, b: a <= b,
    Op.MORE: lambda a, b: a > b,
    Op.AT_LEAST: lambda a, b: a >= b,
}
_ALONE = (Op.EMPTY, Op.NOT_EMPTY)


class Comparison(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal["compare"] = "compare"
    left: str = Field(max_length=100)  # what to look at, without braces: "domain"
    op: Op = Op.EQUAL
    right: str = Field(default="", max_length=1000)  # can have references, in braces


class CheckCondition(BaseModel):
    """Runs an action with ActionSpec.answers when the condition is looked at. It holds if the
    answer is yes, on each of its hosts if it has any."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["check"]
    plugin: str = Field(max_length=64)  # its id
    action: str = Field(max_length=32)  # ActionSpec.short_name
    hosts: Annotated[list[str], Field(max_length=1000)] = Field(default_factory=list)
    inputs: dict[str, str | int | bool | None] = Field(default_factory=dict)

    def as_step(self) -> StepSpec:
        return StepSpec(
            plugin=self.plugin, action=self.action, hosts=self.hosts, inputs=self.inputs
        )


def _condition_kind(c: Any) -> str:
    """Those from before there were checks can have none."""
    if isinstance(c, dict):
        return str(c.get("kind") or ("group" if "conditions" in c else "compare"))
    return str(getattr(c, "kind", ""))


class ConditionGroup(BaseModel):
    """all: AND. any: OR. none: NOT, true if none of them is."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["group"] = "group"
    match: Literal["all", "any", "none"] = "all"
    conditions: list[AnyCondition] = Field(min_length=1, max_length=20)


AnyCondition = Annotated[
    Annotated[Comparison, Tag("compare")]
    | Annotated[CheckCondition, Tag("check")]
    | Annotated[ConditionGroup, Tag("group")],
    Discriminator(_condition_kind),
]


# ------------------------------------------------------------------ steps
# Whether to back up hosts before a step that installs updates on them: "" is as in the settings of
# the plugins that can, see BackupProvider.
BackupChoice = Literal["", "yes", "no"]
# The ids of hosts, or "{{name}}" for the hosts of a variable.
StepHosts = Annotated[list[str], Field(max_length=1000)]


class _Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(default="", pattern=r"^(s[1-9][0-9]{0,5})?$")  # given when it is saved
    # What comes after it if it fails, on any of its hosts.
    on_failure: Literal["stop", "continue"] = "stop"


class StepSpec(_Step):
    kind: Literal["action"] = "action"
    plugin: str = Field(max_length=64)  # its id
    action: str = Field(max_length=32)  # ActionSpec.short_name
    hosts: StepHosts = Field(default_factory=list)
    inputs: dict[str, str | int | bool | None] = Field(default_factory=dict)
    backup: BackupChoice = ""  # only for actions with ActionSpec.patches


class BackupStep(_Step):
    """Backs up the hosts with every plugin that can."""

    kind: Literal["backup"]
    hosts: StepHosts = Field(default_factory=list)


class IfStep(_Step):
    kind: Literal["if"]
    condition: ConditionGroup
    then: list[AnyStep] = Field(default_factory=list, max_length=MAX_STEPS)
    otherwise: list[AnyStep] = Field(default_factory=list, max_length=MAX_STEPS)


def _kind(step: Any) -> str:
    """Steps from before there were others have none."""
    found = step.get("kind", "action") if isinstance(step, dict) else getattr(step, "kind", "")
    return str(found)


AnyStep = Annotated[
    Annotated[StepSpec, Tag("action")]
    | Annotated[BackupStep, Tag("backup")]
    | Annotated[IfStep, Tag("if")],
    Discriminator(_kind),
]


# ------------------------------------------------------------------ triggers
class ScheduleTrigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["schedule"]
    cron: str = Field(max_length=200)  # in the time zone of Majakka
    enabled: bool = True

    @field_validator("cron")
    @classmethod
    def _cron(cls, value: str) -> str:
        return check_cron(value)


FilterValue = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
FilterValues = Annotated[list[FilterValue], Field(max_length=100)]


class HostFilter(BaseModel):
    """Which hosts. One has to fit every kind that says something, with any of its values: a host
    with the tag "web" or "db", that uses the plugin apt."""

    model_config = ConfigDict(extra="forbid")

    names: FilterValues = Field(default_factory=list)  # * is any text, and ? any character
    tags: FilterValues = Field(default_factory=list)
    plugins: FilterValues = Field(default_factory=list)  # ids of those that use it
    os_types: FilterValues = Field(default_factory=list)

    def __bool__(self) -> bool:
        """Whether it leaves any out."""
        return bool(self.names or self.tags or self.plugins or self.os_types)

    def fits(self, host: Host, plugins: Iterable[str]) -> bool:
        """``plugins``: the ids of those that use the host. static/workflow.js does the same."""
        has = {t.casefold() for t in host.tags}
        return (
            (not self.names or any(_like(n, host.name) for n in self.names))
            and (not self.tags or any(t.casefold() in has for t in self.tags))
            and (not self.plugins or not set(self.plugins).isdisjoint(plugins))
            and (not self.os_types or host.os_type in self.os_types)
        )


def _like(pattern: str, name: str) -> bool:
    parts = {"*": ".*", "?": "."}
    found = "".join(parts.get(c) or re.escape(c) for c in pattern)
    return re.fullmatch(found, name, re.IGNORECASE | re.DOTALL) is not None


class EventTrigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["event"]
    event: str = Field(min_length=1, max_length=100)  # EventSpec.type
    # The variable that gets the host that the event is about. Then others do not start it.
    host_variable: str = Field(default="", max_length=32)
    # Only events about one of these hosts start it, and none that is not about a host.
    hosts: HostFilter = Field(default_factory=HostFilter)
    enabled: bool = True


Trigger = Annotated[ScheduleTrigger | EventTrigger, Field(discriminator="kind")]


# ------------------------------------------------------------------ the workflow
class WorkflowSpec(BaseModel):
    """What a user enters to define a workflow."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    variables: list[VariableSpec] = Field(default_factory=list, max_length=50)
    triggers: list[Trigger] = Field(default_factory=list, max_length=20)
    steps: list[AnyStep] = Field(min_length=1, max_length=MAX_STEPS)

    @field_validator("steps")
    @classmethod
    def _own(cls, value: list[AnyStep]) -> list[AnyStep]:
        """They get ids, and are completed when they are saved: not those of the caller."""
        return [s.model_copy(deep=True) for s in value]

    @model_validator(mode="after")
    def _consistent(self) -> WorkflowSpec:
        names = [v.name for v in self.variables]
        if twice := {n for n in names if names.count(n) > 1}:
            raise ValueError(f"there are two variables with the name {min(twice)}")
        steps = [w.step for w in walk(self.steps)]
        if len(steps) > MAX_STEPS:
            raise ValueError(f"at most {MAX_STEPS} steps")
        if any(w.depth > MAX_DEPTH for w in walk(self.steps)):
            raise ValueError(f"at most {MAX_DEPTH} conditions in each other")
        for s in steps:
            if isinstance(s, IfStep) and _depth(s.condition) > MAX_DEPTH:
                raise ValueError(f"at most {MAX_DEPTH} groups of conditions in each other")
        ids = [s.id for s in steps if s.id]
        if len(set(ids)) != len(ids):
            raise ValueError("two steps have the same id")
        free = (f"s{n}" for n in range(1, 2 * MAX_STEPS + 1) if f"s{n}" not in ids)
        for s in steps:
            s.id = s.id or next(free)
        return self


class Workflow(WorkflowSpec):
    id: str

    def variable(self, name: str) -> VariableSpec | None:
        return next((v for v in self.variables if v.name == name), None)

    @property
    def asks(self) -> list[VariableSpec]:
        return [v for v in self.variables if v.ask]


class Placed(BaseModel):
    """A step with its place: they are numbered as they are read, also those in branches."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    number: int
    depth: int
    branch: str  # "", "then" or "otherwise"
    step: Any


def walk(steps: Sequence[AnyStep]) -> list[Placed]:
    found: list[Placed] = []

    def add(steps: Sequence[AnyStep], depth: int, branch: str) -> None:
        for s in steps:
            found.append(
                Placed.model_construct(number=len(found) + 1, depth=depth, branch=branch, step=s)
            )
            if isinstance(s, IfStep):
                add(s.then, depth + 1, "then")
                add(s.otherwise, depth + 1, "otherwise")

    add(steps, 0, "")
    return found


def _depth(group: ConditionGroup) -> int:
    inner = (_depth(c) for c in group.conditions if isinstance(c, ConditionGroup))
    return 1 + max(inner, default=0)


def conditions(group: ConditionGroup) -> Iterator[Comparison | CheckCondition]:
    """All of them, also those in groups."""
    for c in group.conditions:
        if isinstance(c, ConditionGroup):
            yield from conditions(c)
        else:
            yield c


def comparisons(group: ConditionGroup) -> list[Comparison]:
    return [c for c in conditions(group) if isinstance(c, Comparison)]


def calls(step: Any) -> list[StepSpec]:
    """The actions of plugins that a step runs: its own, or those of its conditions."""
    if isinstance(step, IfStep):
        return [c.as_step() for c in conditions(step.condition) if isinstance(c, CheckCondition)]
    return [step] if isinstance(step, StepSpec) else []


# ------------------------------------------------------------------ references
def refs(value: object) -> list[str]:
    """What a value refers to."""
    return _REF.findall(value) if isinstance(value, str) else []


def whole_ref(value: object) -> str:
    """What it refers to, if that is all there is: "{{name}}"."""
    found = _REF.fullmatch(value.strip()) if isinstance(value, str) else None
    return found[1] if found else ""


def ref_problem(
    ref: str, variables: Mapping[str, VariableSpec], steps: Iterable[str] = (), here: bool = False
) -> str:
    """Why there is no such thing, or "". ``steps``: the ids of the steps that come before, for a
    condition. ``here``: the action runs on hosts."""
    name, _, part = ref.partition(".")
    if name == "steps":
        step, _, what = part.partition(".")
        if step not in set(steps):
            return "refers to a step that does not come before it."
        return "" if what in STEP_PARTS else f"a step has no {what or 'value'}."
    if name == THIS_HOST:
        if not here:
            return f"{THIS_HOST} is only for actions that run on hosts."
        return "" if part in HOST_PARTS else f"{THIS_HOST} needs .name or .address."
    variable = variables.get(name)
    if variable is None:
        return f"there is no variable {name}."
    if part and (variable.type is not VariableType.HOST or part not in HOST_PARTS):
        return f"the variable {name} has no {part}."
    return ""


def as_text(value: Value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    return ", ".join(value) if isinstance(value, list) else str(value)


@dataclass
class Scope:
    """What the references of one run stand for."""

    variables: Mapping[str, VariableSpec]
    values: Mapping[str, Value]
    host: Callable[[str], Host | None]
    # What came of the steps, by id: {"status", "message", "output"}.
    steps: dict[str, dict[str, str]] = field(default_factory=dict)

    def get(self, ref: str, here: Host | None = None) -> Value:
        """Raises ValueError for the user."""
        name, _, part = ref.partition(".")
        if name == "steps":
            step, _, what = part.partition(".")
            return self.steps.get(step, {"status": "skipped"}).get(what, "")
        if name == THIS_HOST and here is not None:
            return _of_host(here, part)
        variable = self.variables.get(name)
        if variable is None:
            raise ValueError(f"There is no value for {ref}.")
        value = self.values.get(name)
        if variable.type is VariableType.HOST and value:
            return _of_host(self._host(str(value)), part)
        if variable.type is VariableType.HOSTS and isinstance(value, list):
            return [self._host(i).name for i in value]
        return value

    def _host(self, host_id: str) -> Host:
        found = self.host(host_id)
        if found is None:
            raise ValueError(f"The host {host_id[:64]} no longer exists.")
        return found

    def fill(self, text: str, here: Host | None = None) -> Value:
        """A value with its references filled in. A single one keeps its type."""
        if ref := whole_ref(text):
            return self.get(ref, here)
        return _REF.sub(lambda m: as_text(self.get(m[1], here)), text)

    def hosts(self, chosen: Iterable[str]) -> list[str]:
        """The ids of the hosts of a step."""
        found: list[str] = []
        for entry in chosen:
            ref = whole_ref(entry)
            value = self.values.get(ref) if ref else entry
            found += [value] if isinstance(value, str) else value if isinstance(value, list) else []
        return list(dict.fromkeys(found))

    def inputs(
        self, fields: Sequence[InputField], given: Mapping[str, Any], here: Host | None = None
    ) -> dict[str, Any]:
        """The inputs of an action. What is empty is left out, so that its default applies."""
        types = {f.name: f.type for f in fields}
        found: dict[str, Any] = {}
        for name, raw in given.items():
            if not refs(raw):
                found[name] = raw
                continue
            value = self.fill(raw, here)
            if value is None or value == "":
                continue
            exact = types.get(name) in (FieldType.BOOL, FieldType.NUMBER)
            found[name] = value if exact else as_text(value)
        return found

    # -------------------------------------------------------------- conditions
    async def holds(
        self, group: ConditionGroup, check: Callable[[CheckCondition], Awaitable[bool]]
    ) -> bool:
        """From the first to the last, until it is certain. ``check`` runs the action of one. Raises
        ValueError for the user if something cannot be compared or found out."""
        for c in group.conditions:
            if isinstance(c, ConditionGroup):
                found = await self.holds(c, check)
            else:
                found = await check(c) if isinstance(c, CheckCondition) else self._compare(c)
            if found != (group.match == "all"):
                return group.match == "any"
        return group.match != "any"

    def _compare(self, c: Comparison) -> bool:
        left = self.get(c.left)
        if c.op in _ALONE:
            return (left is None or left in ("", [])) == (c.op is Op.EMPTY)
        right = as_text(self.fill(c.right))
        if c.op in _NUMBERS:
            return _NUMBERS[c.op](_number(left, c.left), _number(right, c.left))
        wanted = right.strip().casefold()
        if c.op in (Op.CONTAINS, Op.NOT_CONTAINS):
            within = [x.casefold() for x in left] if isinstance(left, list) else None
            text = as_text(left).casefold()
            return (wanted in (text if within is None else within)) == (c.op is Op.CONTAINS)
        if isinstance(left, bool):
            wanted = {"true": "yes", "false": "no"}.get(wanted, wanted)
        return (as_text(left).strip().casefold() == wanted) == (c.op is Op.EQUAL)


def _of_host(host: Host, part: str) -> str:
    return host.connection.address if part == "address" else host.name


def _number(value: Value, name: str) -> int:
    try:
        return int(as_text(value).strip())
    except ValueError:
        said = as_text(value)[:40]
        raise ValueError(f"Cannot compare {name}: {said or 'nothing'} is not a number.") from None


def describe(
    group: ConditionGroup, numbers: Mapping[str, int], check: Callable[[CheckCondition], str]
) -> str:
    """A condition in words, such as "domain is example.lan and status of step 1 is failed".
    ``check``: the words for one."""

    def left(ref: str) -> str:
        if not ref.startswith("steps."):
            return ref
        step, _, what = ref.removeprefix("steps.").partition(".")
        return f"{what} of step {numbers.get(step, '?')}"

    def one(c: Comparison | CheckCondition | ConditionGroup) -> str:
        if isinstance(c, ConditionGroup):
            return f"({describe(c, numbers, check)})"
        if isinstance(c, CheckCondition):
            return check(c)
        return f"{left(c.left)} {OPS[c.op]}{'' if c.op in _ALONE else f' {c.right}'}"

    joined = (" and " if group.match == "all" else " or ").join(map(one, group.conditions))
    return f"not ({joined})" if group.match == "none" else joined


def run_values(
    workflow: Workflow, given: Mapping[str, Any], host: Callable[[str], Host | None]
) -> dict[str, Value]:
    """The variables of one run. Raises WorkflowError. The workflow has its variables filled, see
    variable_lists.py."""
    errors = []
    asked = {v.name for v in workflow.asks}
    errors += [f"This workflow does not ask for {n[:40]}." for n in given if n not in asked]
    values: dict[str, Value] = {}
    for v in workflow.variables:
        value = given.get(v.name, v.value) if v.ask else v.value
        try:
            values[v.name] = v.check(value, host)
            if values[v.name] is None and v.required:
                raise ValueError("enter a value")
        except ValueError as exc:
            errors.append(f"{v.title}: {exc}.")
    if errors:
        raise WorkflowError(*errors)
    return values
