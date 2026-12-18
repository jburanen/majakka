"""Render Pydantic config models as HTML forms, and parse them back."""

from __future__ import annotations

import types
import typing
from dataclasses import dataclass, field
from typing import Any, Literal, get_args, get_origin

from pydantic import BaseModel, ValidationError
from pydantic_core import PydanticUndefined
from starlette.datastructures import FormData


@dataclass
class FormField:
    name: str
    label: str
    kind: str  # text | int | bool | select | lines | textarea | secret | secret_textarea
    value: Any = ""
    help: str = ""
    placeholder: str = ""
    required: bool = False
    choices: list[str] = field(default_factory=list)
    secret_set: bool = False


def _kind(annotation: Any, extra: dict[str, Any]) -> tuple[str, list[str]]:
    if extra.get("secret"):
        return ("secret_textarea" if extra.get("widget") == "textarea" else "secret"), []
    if annotation is bool:
        return "bool", []
    if annotation is int:
        return "int", []
    origin = get_origin(annotation)
    if origin is Literal:
        return "select", [str(a) for a in get_args(annotation)]
    if origin in (list, typing.List) or extra.get("widget") == "lines":  # noqa: UP006
        return "lines", []
    if isinstance(annotation, types.UnionType):
        return "text", []
    if extra.get("widget") == "textarea":
        return "textarea", []
    return "text", []


def _shown(extra: dict[str, Any], preset: str | None) -> bool:
    only = extra.get("only_presets")
    if isinstance(only, list) and preset not in only:
        return False
    hide = extra.get("hide_presets")
    return not (isinstance(hide, list) and preset in hide)


def fields_for(
    model: type[BaseModel], values: dict[str, Any], preset: str | None = None
) -> list[FormField]:
    """Form fields for ``model``. With ``preset``, only the fields that preset shows."""
    out = []
    for name, f in model.model_fields.items():
        extra = f.json_schema_extra if isinstance(f.json_schema_extra, dict) else {}
        if preset is not None and not _shown(extra, preset):
            continue
        kind, choices = _kind(f.annotation, extra)
        default = None if f.default is PydanticUndefined else f.default
        value = values.get(name, default)
        if kind == "lines":
            value = "\n".join(value or [])
        ff = FormField(
            name=name,
            label=f.title or name,
            kind=kind,
            value="" if value is None else value,
            help=f.description or "",
            placeholder=str(extra.get("placeholder", "")),
            required=f.is_required(),
            choices=choices,
        )
        if kind.startswith("secret"):
            ff.secret_set = bool(values.get(name))
            ff.value = ""  # never send secrets back to the browser
        out.append(ff)
    return out


def lines(text: str | None) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def parse_form(model: type[BaseModel], form: FormData) -> tuple[dict[str, Any], dict[str, str]]:
    """Return (config values, submitted secrets). Validation happens on save."""
    config: dict[str, Any] = {}
    secrets: dict[str, str] = {}
    for ff in fields_for(model, {}):
        raw = form.get(ff.name)
        text = raw if isinstance(raw, str) else ""
        if ff.kind.startswith("secret"):
            secrets[ff.name] = text
        elif ff.kind == "bool":
            config[ff.name] = ff.name in form  # unchecked boxes are not submitted
        elif ff.name not in form or (ff.kind == "int" and not text.strip()):
            continue  # missing or blank: the model's default applies
        elif ff.kind == "lines":
            config[ff.name] = lines(text)
        elif ff.kind == "int":
            config[ff.name] = text.strip()
        else:
            config[ff.name] = text.strip() if ff.kind != "textarea" else text.strip("\n")
    return config, secrets


def error_messages(model: type[BaseModel], exc: ValidationError) -> list[str]:
    titles = {n: f.title or n for n, f in model.model_fields.items()}
    msgs = []
    for err in exc.errors():
        loc = err.get("loc") or ("",)
        label = titles.get(str(loc[0]), str(loc[0]))
        msg = str(err.get("msg", "invalid")).removeprefix("Value error, ")
        msgs.append(f"{label}: {msg}" if label else msg)
    return msgs
