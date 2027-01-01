"""The OS types that are available now, and checking a host's settings against its type."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import asyncssh

from majakka.core.models import Connection, Host
from majakka.core.os_logos import logo_for
from majakka.core.plugins.fields import FieldType, InputField
from majakka.core.plugins.manager import PluginManager
from majakka.core.plugins.os_types import CORE_OS_TYPES, OSTypeSpec
from majakka.core.plugins.uploads import browser_origin

MAX_SECRET = 64_000


class OSTypeRegistry:
    """Core's OS types, and those of the plugins that are loaded."""

    def __init__(self, plugins: PluginManager) -> None:
        self._plugins = plugins

    def all(self) -> dict[str, OSTypeSpec]:
        found = dict(CORE_OS_TYPES)
        for loaded in self._plugins.plugins.values():
            found.update({k.id: k for k in loaded.instance.manifest.os_types})
        return found

    def get(self, os_type: str) -> OSTypeSpec | None:
        return self.all().get(os_type)

    def label(self, os_type: str) -> str:
        spec = self.get(os_type)
        return spec.label if spec else f"{os_type} (plugin not loaded)"

    def logo(self, os_type: str, os: str) -> str:
        """The shapes of the logo for a host with that OS, "" if there is none."""
        spec = self.get(os_type)
        if spec and spec.logo:
            return spec.logo
        return logo_for(os) or logo_for(spec.label if spec else "")


@dataclass
class Checked:
    settings: dict[str, Any] = field(default_factory=dict)
    new_secrets: dict[str, str] = field(default_factory=dict)  # value, or "secret:<name>"
    kept_secrets: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def is_login(f: InputField) -> bool:
    """Part of the credentials, which a service account brings with it."""
    return f.is_secret or f.name in ("username", "auth")


def needs_credentials(spec: OSTypeSpec | None, host: Host) -> bool:
    """A required secret is missing: the host was saved to create an account later."""
    return spec is not None and any(
        f.required and f.name not in host.secret_refs
        for f in spec.fields
        if f.is_secret and all(host.settings.get(k) == v for k, v in f.when.items())
    )


def check(
    fields: Sequence[InputField],
    label: str,
    given: Mapping[str, Any],
    saved: Collection[str],
    *,
    credentials_later: bool = False,
) -> Checked:
    """Check and complete what was entered for an OS type or action, called ``label``.
    ``saved``: secrets that may be left out."""
    out = Checked()
    names = {f.name for f in fields}
    out.errors += [f"{label} has no setting {n[:40]}." for n in given if n not in names]
    for f in fields:
        if any(out.settings.get(k) != v for k, v in f.when.items()):
            continue  # not asked for
        value = given.get(f.name)
        if isinstance(value, str):
            value = value.replace("\r\n", "\n").strip()
        missing = value is None or value == ""
        required = f.required and not (credentials_later and is_login(f))
        try:
            if f.is_secret:
                if not missing:
                    out.new_secrets[f.name] = _secret(f, value)
                elif f.name in saved:
                    out.kept_secrets.append(f.name)
                elif required:
                    raise ValueError("enter a value")
            elif not missing:
                out.settings[f.name] = check_value(f, value)
            elif f.default is not None:
                out.settings[f.name] = f.default
            elif required:
                raise ValueError("enter a value")
        except ValueError as exc:
            out.errors.append(f"{f.label}: {exc}")
    return out


def check_value(f: InputField, value: Any) -> str | int | bool:
    """The value of a field that is not a secret. Raises ValueError with what is wrong."""
    if f.type is FieldType.BOOL:
        if not isinstance(value, bool):
            raise ValueError("choose yes or no")
        return value
    if f.type is FieldType.NUMBER:
        if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) < 16:
            value = int(value)
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("enter a whole number")
        if (f.min is not None and value < f.min) or (f.max is not None and value > f.max):
            raise ValueError(f"enter a number from {f.min} to {f.max}")
        return value
    if not isinstance(value, str):
        raise ValueError("enter text")
    if f.type is FieldType.SELECT and value not in f.choices:
        raise ValueError("choose one from the list")
    text: str = value.replace("\r\n", "\n").strip() if f.lines > 1 else value
    allowed = (c.isprintable() or (c == "\n" and f.lines > 1) for c in text)
    if len(text) > f.max_length or not all(allowed):
        raise ValueError("is too long or has characters that are not allowed")
    return browser_origin(text) if f.browser_address else text


def _secret(f: InputField, value: Any) -> str:
    # The messages must not repeat the value.
    if not isinstance(value, str):
        raise ValueError("enter text")
    if len(value) > MAX_SECRET:
        raise ValueError("is too long")
    if f.type is FieldType.SSH_KEY and not value.startswith("secret:"):
        check_private_key(value)
    return value


def check_private_key(value: str) -> None:
    try:
        asyncssh.import_private_key(value.replace("\r\n", "\n").strip() + "\n")
    except (asyncssh.KeyImportError, asyncssh.KeyEncryptionError) as exc:
        if "passphrase" in str(exc).lower():
            raise ValueError("has a passphrase. Enter a key without one") from None
        raise ValueError("is not a private key that Majakka can read") from None


def same_login(a: OSTypeSpec | None, b: OSTypeSpec | None) -> bool:
    """The login of one works for the other, such as that of Linux for a type based on it."""
    if a is None or b is None:
        return False
    return a.id == b.id or (
        a.service_account is not None and a.service_account == b.service_account
    )


def connection_for(
    spec: OSTypeSpec | None, address: str, settings: Mapping[str, Any], refs: Mapping[str, str]
) -> Connection:
    """How transports reach the host, from the settings with well-known names."""
    if spec is None:
        return Connection(transport="unknown", address=address)
    # Where there is a service account, other secrets are optional: they are not the login.
    in_use = [
        f.name
        for f in spec.fields
        if f.name in refs and (f.required or spec.service_account is None)
    ]
    return Connection(
        transport=spec.transport,
        address=address,
        port=_if(settings.get("port"), int),
        username=_if(settings.get("username"), str),
        credential_ref=refs[in_use[0]] if in_use else None,
        verify_host_key=settings.get("skip_host_key_check") is not True,
        options={"auth": settings["auth"]} if "auth" in settings else {},
    )


def _if(value: Any, type_: type) -> Any:
    return value if isinstance(value, type_) else None
