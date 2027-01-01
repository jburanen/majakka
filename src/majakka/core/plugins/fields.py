"""Input fields: what a plugin asks the user for, in an OS type or an action.

Part of the public plugin API. Core draws the form and checks the input.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

FieldName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]


class FieldType(StrEnum):
    TEXT = "text"
    NUMBER = "number"  # a whole number
    BOOL = "bool"
    SELECT = "select"
    # Secrets are stored encrypted and never shown again.
    SECRET = "secret"  # noqa: S105 - a type, not a password
    SECRET_TEXT = "secret_text"  # noqa: S105 - more than one line
    SSH_KEY = "ssh_key"  # a private key, checked when it is entered


SECRET_TYPES = frozenset({FieldType.SECRET, FieldType.SECRET_TEXT, FieldType.SSH_KEY})


class InputField(BaseModel):
    """One setting of an OS type, or one input of an action."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: FieldName
    label: str
    type: FieldType = FieldType.TEXT
    help: str = ""
    placeholder: str = ""
    required: bool = False
    default: str | int | bool | None = None
    choices: dict[str, str] = Field(default_factory=dict)  # SELECT: value -> label
    min: int | None = None  # NUMBER
    max: int | None = None
    max_length: int = Field(default=1000, ge=1, le=20_000)  # TEXT, in characters
    # Only asked for (and required) when earlier SELECT fields have these values.
    when: dict[str, str] = Field(default_factory=dict)
    # These two are only for the forms in panels. The placeholder for each choice of an earlier
    # SELECT field: {"type": {"A": "192.0.2.10"}}. Other choices have ``placeholder``.
    placeholders: dict[str, dict[str, str]] = Field(default_factory=dict)
    # Only for PluginManifest.settings: where it is on the settings page of the plugin. Empty: in
    # "General".
    category: str = Field(default="", max_length=40)
    # Only for PluginManifest.settings, TEXT and NUMBER: links next to the field that fill it in,
    # as label -> value: {"1m": 60, "1h": 3600}.
    presets: dict[str, str | int] = Field(default_factory=dict)
    narrow: bool = False  # SELECT: only as wide as its choices need
    # Only for the forms in panels (since plugin API 7.22). ``multiline``: TEXT of more than one line,
    # such as a file. ``from_file``: a button that fills it in from a file on the user's computer, for
    # such a TEXT and for SECRET_TEXT.
    multiline: bool = False
    from_file: bool = False

    @property
    def is_secret(self) -> bool:
        return self.type in SECRET_TYPES

    @model_validator(mode="after")
    def _consistent(self) -> InputField:
        if (self.type is FieldType.SELECT) != bool(self.choices):
            raise ValueError(f"{self.name}: choices belong to a select field, which needs them")
        if self.type is FieldType.SELECT and self.default not in (None, *self.choices):
            raise ValueError(f"{self.name}: the default is not one of the choices")
        if self.narrow and self.type is not FieldType.SELECT:
            raise ValueError(f"{self.name}: narrow is for a select field")
        if self.presets and self.type not in (FieldType.TEXT, FieldType.NUMBER):
            raise ValueError(f"{self.name}: presets are for a text or number field")
        if self.type is FieldType.NUMBER:
            for value in self.presets.values():
                if (
                    not isinstance(value, int)
                    or (self.min is not None and value < self.min)
                    or (self.max is not None and value > self.max)
                ):
                    raise ValueError(f"{self.name}: {value!r} is a preset that is not allowed")
        if self.multiline and self.type is not FieldType.TEXT:
            raise ValueError(f"{self.name}: multiline is for a text field")
        if self.from_file and not (self.multiline or self.type is FieldType.SECRET_TEXT):
            raise ValueError(f"{self.name}: from_file is for a field with more than one line")
        if self.is_secret and self.default is not None:
            raise ValueError(f"{self.name}: a secret cannot have a default")
        return self


def check_fields(fields: Iterable[InputField], *, form: bool = False) -> None:
    """Names are unique, and ``when`` refers to a choice of an earlier field. ``form``: they are in a
    form in a panel."""
    seen: dict[str, InputField] = {}
    for f in fields:
        if f.name in seen:
            raise ValueError(f"field {f.name} is declared twice")
        if not form and (f.multiline or f.from_file):
            raise ValueError(f"{f.name}: multiline and from_file are for the forms in panels")
        for name, value in f.when.items():
            if name not in seen or value not in seen[name].choices:
                raise ValueError(f"{f.name}: 'when' needs a choice of an earlier select field")
        for name, texts in f.placeholders.items():
            if name not in seen or not texts.keys() <= seen[name].choices.keys():
                raise ValueError(f"{f.name}: 'placeholders' needs an earlier select field")
        seen[f.name] = f
