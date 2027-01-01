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
    # Only for PluginManifest.settings: one of the hosts in Majakka, or none. The plugin gets it
    # with ctx.host_setting(), also if it uses no hosts otherwise (since plugin API 8.11).
    HOST = "host"
    # Only for a Form in a panel, or a drawer, once: files to upload, one or more. They are not in
    # ``params``: the plugin gets them with Plugin.panel_upload() (since plugin API 8.12) or
    # drawer_upload() (since 9.1).
    FILES = "files"


class Suggest(StrEnum):
    """Where a workflow gets the suggestions for a text or number field from."""

    PLUGIN = "plugin"  # Plugin.suggestions()
    HOST_NAMES = "host_names"  # of all hosts in Majakka
    HOST_ADDRESSES = "host_addresses"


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
    # Only for PluginManifest.settings (since plugin API 7.23): the group in its category, a box
    # with this title around the settings of the group. Empty: the box has the category's title.
    group: str = Field(default="", max_length=40)
    # Only for PluginManifest.settings, TEXT and NUMBER: links next to the field that fill it in,
    # as label -> value: {"1m": 60, "1h": 3600}.
    presets: dict[str, str | int] = Field(default_factory=dict)
    narrow: bool = False  # SELECT: only as wide as its choices need
    # SELECT, only in Table.filters and Form: its choices as buttons side by side, of which one is
    # pressed at a time, in place of a menu (since plugin API 7.21, in a Form since 8.14).
    buttons: bool = False
    # TEXT: more than 1 for a box of this many lines, which keeps line breaks, as for a
    # certificate (since plugin API 7.25).
    lines: int = Field(default=1, ge=1, le=20)
    # Only for PluginManifest.settings, TEXT with lines: a certificate that the server shows can
    # be fetched into it. Needs Plugin.certificate_source() (since plugin API 8.1).
    fetch_certificate: bool = False
    # TEXT, in the forms of panels: a schedule in crontab format. When the user leaves the field,
    # it is shown in words below it (since plugin API 8.10). Check it with check_cron() yourself.
    cron: bool = False
    # Only for the inputs of actions, TEXT and NUMBER: what a step of a workflow suggests while the
    # user types (since plugin API 9.7). ``several``: TEXT with values separated by commas, each of
    # which gets suggestions.
    suggest: Suggest | None = None
    several: bool = False
    # FILES: each file goes from the browser straight to the plugin's own server, and not through
    # Majakka, for files of any size. Needs Plugin.upload_ticket(), and a setting with
    # ``browser_address``. See uploads.py (since plugin API 9.18).
    direct: bool = False
    # Only for PluginManifest.settings, one TEXT field: the address at which browsers reach the
    # plugin's server, such as "https://files.example.lan:8443", which is often another one than
    # Majakka uses. Pages may then send files there. Only an administrator can change it, on the
    # settings page: ctx.save_settings() cannot (since plugin API 9.18).
    browser_address: bool = False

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
        if self.buttons and self.type is not FieldType.SELECT:
            raise ValueError(f"{self.name}: buttons are for a select field")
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
        if self.lines > 1 and self.type is not FieldType.TEXT:
            raise ValueError(f"{self.name}: lines are for a text field")
        if self.cron and self.type is not FieldType.TEXT:
            raise ValueError(f"{self.name}: a schedule is a text field")
        if self.suggest and self.type not in (FieldType.TEXT, FieldType.NUMBER):
            raise ValueError(f"{self.name}: suggestions are for a text or number field")
        if self.several and self.type is not FieldType.TEXT:
            raise ValueError(f"{self.name}: only a text field can have several values")
        if self.fetch_certificate and self.lines == 1:
            raise ValueError(f"{self.name}: a certificate needs lines")
        if self.type is FieldType.HOST and self.default is not None:
            raise ValueError(f"{self.name}: a host cannot have a default")
        if self.type is FieldType.FILES and self.default is not None:
            raise ValueError(f"{self.name}: files cannot have a default")
        if self.is_secret and self.default is not None:
            raise ValueError(f"{self.name}: a secret cannot have a default")
        if self.direct and self.type is not FieldType.FILES:
            raise ValueError(f"{self.name}: direct is for a field for files")
        if self.browser_address:
            if self.type is not FieldType.TEXT or self.lines > 1 or self.several:
                raise ValueError(f"{self.name}: a browser address is a text field of one line")
            if self.default is not None or self.presets:
                raise ValueError(f"{self.name}: only an administrator can enter a browser address")
        return self


def check_fields(
    fields: Iterable[InputField], *, settings: bool = False, files: bool = False
) -> None:
    """Names are unique, and ``when`` refers to a choice of an earlier field. ``settings``: they
    are those of a plugin. ``files``: they are those of a form in a panel, or of a drawer."""
    seen: dict[str, InputField] = {}
    for f in fields:
        if f.name in seen:
            raise ValueError(f"field {f.name} is declared twice")
        if f.type is FieldType.HOST and not settings:
            raise ValueError(f"{f.name}: only the settings of a plugin can ask for a host")
        if f.browser_address and not settings:
            raise ValueError(f"{f.name}: only the settings of a plugin have a browser address")
        if f.type is FieldType.FILES and not files:
            raise ValueError(f"{f.name}: only a form in a panel, or a drawer, can ask for files")
        for name, value in f.when.items():
            if name not in seen or value not in seen[name].choices:
                raise ValueError(f"{f.name}: 'when' needs a choice of an earlier select field")
        for name, texts in f.placeholders.items():
            if name not in seen or not texts.keys() <= seen[name].choices.keys():
                raise ValueError(f"{f.name}: 'placeholders' needs an earlier select field")
        seen[f.name] = f
