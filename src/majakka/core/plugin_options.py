"""The settings that plugins declare in ``PluginManifest.settings``, for all users. They are edited
on the settings page of the plugin, and plugins read them with ``ctx.settings()``.

Secret settings, such as an API key, are not in the database: each plugin has a vault of its own
for them (:class:`~majakka.core.secrets.PluginSecrets`). A plugin reads them with ``ctx.secret()``,
and only its own."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any

from majakka.core.db import Database
from majakka.core.logbook import AuditLog
from majakka.core.os_types import check
from majakka.core.plugins.base import PluginManifest
from majakka.core.plugins.fields import FieldType, InputField
from majakka.core.plugins.manager import PluginManager
from majakka.core.plugins.uploads import browser_origin
from majakka.core.secrets import PluginSecrets, SecretValue

SETTING = "plugin_settings"  # plugin id -> name -> value
REFERENCE = "secret:"  # how a host refers to a Docker secret; not for plugin settings


class PluginOptions:
    def __init__(
        self,
        db: Database,
        audit: AuditLog,
        plugins: PluginManager,
        vault: Callable[[str], PluginSecrets] | None = None,
    ) -> None:
        self._db = db
        self._audit = audit
        self._plugins = plugins
        self._vault = vault  # plugin id -> its own secrets
        self._saved: dict[str, dict[str, Any]] = {}

    async def load(self) -> None:
        self._saved = dict(await self._db.get_setting(SETTING, {}))

    def _manifest(self, plugin_id: str) -> PluginManifest | None:
        found = self._plugins.found.get(plugin_id)
        return found.manifest if found else None

    def values(self, plugin_id: str) -> dict[str, Any]:
        """What was saved, or else the defaults. One without either is left out, and so are
        the secrets."""
        manifest, found = self._manifest(plugin_id), {}
        saved = self._saved.get(plugin_id, {})
        for f in manifest.settings if manifest else []:
            if f.is_secret:
                continue
            # A new version of the plugin may no longer allow what was saved.
            one = check([f], f.label, {f.name: saved[f.name]} if f.name in saved else {}, [])
            if f.name in one.settings:
                found[f.name] = one.settings[f.name]
            elif f.default is not None:
                found[f.name] = f.default
        return found

    def host_id(self, plugin_id: str, name: str) -> str:
        """The id of the host that a setting names, or "". Raises ValueError unless the plugin
        declares such a setting."""
        manifest = self._manifest(plugin_id)
        fields = manifest.settings if manifest else []
        if not any(f.name == name and f.type is FieldType.HOST for f in fields):
            raise ValueError(f"{name[:40]} is not a setting of this plugin that names a host")
        return str(self.values(plugin_id).get(name, ""))

    def browser_field(self, plugin_id: str) -> InputField | None:
        """The setting with the address at which browsers reach the plugin's server."""
        manifest = self._manifest(plugin_id)
        return next((f for f in manifest.settings if f.browser_address), None) if manifest else None

    def browser_origin(self, plugin_id: str) -> str:
        """The origin that an administrator saved there, or "". Also for a plugin that is disabled:
        see DirectUploads.origins()."""
        field = self.browser_field(plugin_id)
        saved = self._saved.get(plugin_id, {}).get(field.name) if field else None
        try:
            return browser_origin(saved) if isinstance(saved, str) else ""
        except ValueError:  # saved for an older version, where the setting was something else
            return ""

    # ------------------------------------------------------------------ secrets
    def _secret_field(self, plugin_id: str, name: str) -> InputField:
        """Raises ValueError unless the plugin declares a secret setting with this name."""
        manifest = self._manifest(plugin_id)
        field = next((f for f in manifest.settings if f.name == name), None) if manifest else None
        if field is None or not field.is_secret or self._vault is None:
            raise ValueError(f"{name[:40]} is not a secret setting of this plugin")
        return field

    def secret(self, plugin_id: str, name: str) -> SecretValue | None:
        """A secret setting of the plugin, or None if it has no value. Raises ValueError."""
        self._secret_field(plugin_id, name)
        assert self._vault is not None
        return self._vault(plugin_id).get(name)

    def secrets_set(self, plugin_id: str) -> set[str]:
        """The names of the secret settings that have a value."""
        manifest = self._manifest(plugin_id)
        if manifest is None or self._vault is None:
            return set()
        vault = self._vault(plugin_id)
        return {f.name for f in manifest.settings if f.is_secret and vault.has(f.name)}

    def check_secret(self, plugin_id: str, name: str, value: str) -> str:
        """Raises ValueError with a message for the user, which never repeats the value."""
        field = self._secret_field(plugin_id, name)
        value = value.replace("\r\n", "\n").strip()
        if not value:
            raise ValueError(f"{field.label}: enter a value.")
        if value.startswith(REFERENCE):
            raise ValueError(f"{field.label}: enter the value itself, not the name of a secret.")
        if len(value) > field.max_length:
            raise ValueError(f"{field.label}: is too long.")
        one_line = field.type is FieldType.SECRET
        if not all(c.isprintable() or (c == "\n" and not one_line) for c in value):
            raise ValueError(f"{field.label}: has characters that are not allowed.")
        return value

    async def save_secret(self, plugin_id: str, name: str, value: str) -> None:
        """Raises ValueError. The audit log gets the name, never the value."""
        value = self.check_secret(plugin_id, name, value)
        assert self._vault is not None
        self._vault(plugin_id).put(name, value)
        await self._audited(plugin_id, [name], "set")

    async def clear_secret(self, plugin_id: str, name: str) -> None:
        self._secret_field(plugin_id, name)
        assert self._vault is not None
        vault = self._vault(plugin_id)
        if vault.has(name):
            vault.delete(name)
            await self._audited(plugin_id, [name], "cleared")

    async def forget(self, plugin_id: str) -> None:
        """All settings of a plugin that was removed, with its secrets."""
        if self._vault is not None:
            self._vault(plugin_id).clear()
        if plugin_id in self._saved:
            self._saved = {i: v for i, v in self._saved.items() if i != plugin_id}
            await self._db.set_setting(SETTING, self._saved)

    async def _audited(self, plugin_id: str, names: Collection[str], what: str) -> None:
        manifest = self._manifest(plugin_id)
        if manifest:
            await self._audit.record(
                "settings.edit",
                f"Settings of plugin {manifest.short_name}",
                secrets={name: what for name in sorted(names)},
            )

    # ------------------------------------------------------------------ the others
    def check(self, plugin_id: str, given: Mapping[str, Any]) -> dict[str, Any]:
        """Raises ValueError with a message for the user. Only the settings that are not
        secrets: those are saved one by one, with save_secret()."""
        manifest = self._manifest(plugin_id)
        if manifest is None:
            raise ValueError("There is no such plugin.")
        fields = [f for f in manifest.settings if not f.is_secret]
        checked = check(fields, manifest.long_name, given, [])
        if checked.errors:
            raise ValueError(" ".join(checked.errors))
        return checked.settings

    async def save(self, plugin_id: str, given: Mapping[str, Any]) -> None:
        """All of them: those that are left out get their default. Raises ValueError."""
        new, old = self.check(plugin_id, given), self.values(plugin_id)
        self._saved = {**self._saved, plugin_id: new}
        await self._db.set_setting(SETTING, self._saved)
        changed = sorted(k for k in new.keys() | old.keys() if new.get(k) != old.get(k))
        manifest = self._manifest(plugin_id)
        if changed and manifest:
            await self._audit.record(
                "settings.edit",
                f"Settings of plugin {manifest.short_name}",
                old={k: old.get(k) for k in changed},
                new={k: new.get(k) for k in changed},
            )

    async def update(self, plugin_id: str, given: Mapping[str, Any]) -> None:
        """Change only these, such as from a form of the plugin itself. Raises ValueError. Not the
        browser address: pages send files there, which only an administrator can allow."""
        field = self.browser_field(plugin_id)
        was = self.values(plugin_id)
        if field and field.name in given and given[field.name] != was.get(field.name, ""):
            raise ValueError(f"{field.label}: change this on the settings page of the plugin.")
        await self.save(plugin_id, {**was, **given})
