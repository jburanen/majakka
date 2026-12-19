from __future__ import annotations

import builtins
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ProviderType(StrEnum):
    LDAP = "ldap"
    OIDC = "oidc"
    SAML = "saml"


def setting(
    default: Any = ...,
    *,
    title: str,
    help: str = "",
    secret: bool = False,
    widget: str | None = None,
    placeholder: str | None = None,
    only_presets: tuple[str, ...] = (),
    hide_presets: tuple[str, ...] = (),
) -> Any:
    """A config field with the metadata the web UI needs to render it.

    ``secret`` fields are never shown back to the browser. The stored config
    holds a secret reference name; the value lives in the secret vault.
    ``only_presets`` / ``hide_presets`` limit the presets whose form shows the
    field (for example a value the preset derives from another field).
    """
    extra: dict[str, Any] = {"secret": secret}
    if widget:
        extra["widget"] = widget
    if placeholder:
        extra["placeholder"] = placeholder
    if only_presets:
        extra["only_presets"] = list(only_presets)
    if hide_presets:
        extra["hide_presets"] = list(hide_presets)
    return Field(default, title=title, description=help, json_schema_extra=extra)


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    description: str
    values: dict[str, Any] = field(default_factory=dict)
    # How Majakka can do most of the setup; "" = the admin fills in the full form.
    assist: Literal["", "discovery", "blueprint"] = ""


@dataclass(frozen=True)
class ProviderSpec:
    type: ProviderType
    label: str
    description: str
    config_model: builtins.type[BaseModel]  # field 'type' shadows the builtin
    presets: tuple[Preset, ...]
    # True: username + password on the login form. False: redirect to the IdP.
    interactive: bool
    available: bool = True
    unavailable_reason: str = ""

    def preset(self, preset_id: str | None) -> Preset:
        for p in self.presets:
            if p.id == preset_id:
                return p
        return self.presets[0]

    def secret_fields(self) -> list[str]:
        return [
            name
            for name, f in self.config_model.model_fields.items()
            if isinstance(f.json_schema_extra, dict) and f.json_schema_extra.get("secret")
        ]
