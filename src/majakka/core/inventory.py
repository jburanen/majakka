"""Inventory service: the targets Majakka knows.

Targets are defined in the web UI or API and kept in the database, with their
credentials in an encrypted vault. InventorySource plugins (a YAML file, hypervisor
APIs, ...) can supply more; those are read-only here, held in memory and read again
on every refresh.
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
from collections.abc import Callable
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select

from majakka.core.audit import AuditLog
from majakka.core.db import Database, TargetRecord
from majakka.core.models import Target
from majakka.core.plugins.capabilities import Capability, InventorySource
from majakka.core.plugins.manager import PluginManager
from majakka.core.secrets import TARGET_PREFIX, SecretStore, SecretVault, check_reference
from majakka.core.target_kinds import (
    ACCOUNT_KINDS,
    Checked,
    KindRegistry,
    check,
    connection_for,
    needs_credentials,
)
from majakka.log import get_logger

log = get_logger(__name__)

OWN_SOURCE = "majakka"  # Target.source of targets defined in Majakka itself
REFERENCE = "secret:"  # "secret:<name>" uses a Docker secret instead of a typed value
_ADDRESS_RE = re.compile(r"[A-Za-z0-9:\[][^\s/@]{0,252}")

Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^,]*$")
]


class TargetError(ValueError):
    """The change is not possible. The messages are for the user."""

    def __init__(self, *messages: str) -> None:
        super().__init__(" ".join(messages))
        self.messages = list(messages)


class TargetNotFoundError(TargetError):
    pass


class TargetConflictError(TargetError):
    pass


class TargetSpec(BaseModel):
    """What a user enters to define a target."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Permanent: job history refers to it. Made from the name if left out.
    id: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    name: str = Field(min_length=1, max_length=128)
    address: str
    kind: str = Field(max_length=32)
    ping: bool
    tags: list[Label] = Field(default_factory=list)
    plugins: list[str] = Field(default_factory=list)  # ids of plugins that are to use it
    # The settings of the kind, secrets included. A saved secret may be left out.
    settings: dict[str, str | int | bool | None] = Field(default_factory=dict)
    # Allow missing credentials: Majakka creates an account afterwards.
    credentials_later: bool = False

    @field_validator("address")
    @classmethod
    def _address(cls, value: str) -> str:
        if not _ADDRESS_RE.fullmatch(value):
            raise ValueError("enter a hostname or IP address")
        return value

    @field_validator("tags", "plugins")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        return sorted(set(value))


class InventoryService:
    def __init__(
        self, plugins: PluginManager, db: Database, audit: AuditLog, secrets: SecretStore
    ) -> None:
        self.kinds = KindRegistry(plugins)
        self.on_change: Callable[[], None] = lambda: None
        self._plugins = plugins
        self._db = db
        self._audit = audit
        self._secrets = secrets
        self._changing = asyncio.Lock()
        self._own: dict[str, Target] = {}
        self._discovered: dict[str, Target] = {}

    async def refresh(self) -> None:
        targets: dict[str, Target] = {}
        for plugin in self._plugins.with_capability(Capability.INVENTORY_SOURCE):
            assert isinstance(plugin, InventorySource)
            try:
                for t in await plugin.discover():
                    if t.id in targets:
                        log.warning("inventory.duplicate", target=t.id, source=t.source)
                    targets[t.id] = t
            except Exception as exc:  # noqa: BLE001
                log.error("inventory.source_failed", plugin=plugin.manifest.id, error=repr(exc))
        self._discovered = targets
        await self._load_own()
        for target_id in self._own.keys() & targets.keys():
            log.warning("inventory.duplicate", target=target_id, source=targets[target_id].source)
        log.info("inventory.refreshed", count=len(self.all()))

    async def _load_own(self) -> None:
        async with self._db.session() as s:
            records = (await s.execute(select(TargetRecord))).scalars()
            self._own = {r.id: self._to_target(r) for r in records}
        self.on_change()

    def _to_target(self, r: TargetRecord) -> Target:
        return Target(
            id=r.id,
            name=r.name,
            kind=r.kind,
            connection=connection_for(self.kinds.get(r.kind), r.address, r.settings, r.secret_refs),
            ping=r.ping,
            tags=r.tags,
            plugins=r.plugins,
            settings=r.settings,
            secret_refs=r.secret_refs,
            source=OWN_SOURCE,
        )

    # ------------------------------------------------------------------ changes
    async def create(self, spec: TargetSpec) -> Target:
        target_id = spec.id or _id_from(spec.name)
        async with self._changing:
            existing = self.get(target_id)
            if existing is not None:
                raise TargetConflictError(
                    f"There is already a target with the id {target_id} (from {existing.source})."
                )
            self._check_plugins(spec, [])
            checked = self._check(spec, {})
            rec = TargetRecord(id=target_id, **_columns(spec), settings=checked.settings)
            rec.secret_refs = self._store(target_id, checked, {})
            async with self._db.session() as s:
                s.add(rec)
                await s.commit()
            await self._load_own()
        await self._audit.record(
            "target.created",
            target_id,
            kind=spec.kind,
            address=spec.address,
            **_host_key_checking({}, checked.settings),
        )
        return self._own[target_id]

    async def update(self, target_id: str, spec: TargetSpec) -> Target:
        """Replace everything but the id. Secrets that are left out stay."""
        async with self._changing:
            self._check_own(target_id)
            if spec.id not in (None, target_id):
                raise TargetError("The id of a target cannot change.")
            async with self._db.session() as s:
                rec = await s.get(TargetRecord, target_id)
                if rec is None:
                    raise TargetNotFoundError(f"There is no target {target_id}.")
                self._check_plugins(spec, rec.plugins)
                # Another kind's password is for something else: ask for a new one.
                saved = rec.secret_refs if rec.kind == spec.kind else {}
                checked = self._check(spec, saved)
                columns = _columns(spec)
                changed = [c for c, v in columns.items() if getattr(rec, c) != v]
                old = rec.settings
                names = {**old, **checked.settings}
                changed += [n for n in names if old.get(n) != checked.settings.get(n)]
                changed += checked.new_secrets
                old_refs = rec.secret_refs
                for column, value in columns.items():
                    setattr(rec, column, value)
                rec.settings = checked.settings
                rec.secret_refs = self._store(target_id, checked, saved)
                await s.commit()
            self._forget(set(old_refs.values()) - set(rec.secret_refs.values()))
            await self._load_own()
        if changed:
            await self._audit.record(
                "target.updated",
                target_id,
                changed_settings=changed,
                **_host_key_checking(old, checked.settings),
            )
        return self._own[target_id]

    async def set_account(self, target_id: str, address: str, settings: dict[str, Any]) -> Target:
        """Save the login of a new account, if the target is still the same machine."""
        self._check_own(target_id)
        t = self._own[target_id]
        if t.connection.address != address:
            raise TargetConflictError("The target's address has changed.")
        spec = TargetSpec(
            id=target_id,
            name=t.name,
            address=address,
            kind=t.kind,
            ping=t.ping,
            tags=t.tags,
            plugins=t.plugins,
            settings=settings,
        )
        return await self.update(target_id, spec)

    def needs_credentials(self, target: Target) -> bool:
        return self.is_own(target.id) and needs_credentials(self.kinds.get(target.kind), target)

    async def delete(self, target_id: str) -> None:
        async with self._changing:
            self._check_own(target_id)
            async with self._db.session() as s:
                rec = await s.get(TargetRecord, target_id)
                if rec is not None:
                    await s.delete(rec)
                    await s.commit()
                    self._forget(set(rec.secret_refs.values()))
            await self._load_own()
        await self._audit.record("target.deleted", target_id)

    def _check_own(self, target_id: str) -> None:
        target = self.get(target_id)
        if target is None:
            raise TargetNotFoundError(f"There is no target {target_id}.")
        if target_id not in self._own:
            raise TargetConflictError(f"{target_id} comes from {target.source}. Change it there.")

    def _check_plugins(self, spec: TargetSpec, saved: list[str]) -> None:
        # One that is not loaded now may stay chosen.
        unknown = set(spec.plugins) - self._plugins.target_users().keys() - set(saved)
        if unknown:
            names = ", ".join(sorted(unknown))[:100]
            raise TargetError(f"Used by: no loaded plugin that uses targets is called {names}.")

    # ------------------------------------------------------------------ secrets
    def _check(self, spec: TargetSpec, saved: dict[str, str]) -> Checked:
        kind = self.kinds.get(spec.kind)
        if kind is None:
            raise TargetError("Kind: choose one from the list.")
        later = spec.credentials_later
        if later and kind.id not in ACCOUNT_KINDS:
            raise TargetError(f"Majakka cannot create an account on {kind.label} targets.")
        checked = check(kind, spec.settings, saved, credentials_later=later)
        labels = {f.name: f.label for f in kind.fields}
        for name, value in checked.new_secrets.items():
            if value.startswith(REFERENCE):
                ref = value.removeprefix(REFERENCE).strip()
                try:
                    check_reference(ref)
                    if not self._secrets.exists(ref):
                        raise ValueError("there is no secret with this name")
                except ValueError as exc:
                    checked.errors.append(f"{labels[name]}: {exc}")
        if checked.errors:
            raise TargetError(*checked.errors)
        return checked

    @property
    def _vault(self) -> SecretVault:
        if self._secrets.vault is None:
            raise TargetError("The secret vault is not available.")
        return self._secrets.vault

    def _store(self, target_id: str, checked: Checked, saved: dict[str, str]) -> dict[str, str]:
        """Encrypt the new secrets. Returns the reference of every secret."""
        refs = {name: saved[name] for name in checked.kept_secrets}
        for name, value in checked.new_secrets.items():
            if value.startswith(REFERENCE):
                refs[name] = value.removeprefix(REFERENCE).strip()
            else:
                refs[name] = f"{TARGET_PREFIX}{target_id}.{name}"
                self._vault.put(refs[name], value)
        return refs

    def _forget(self, refs: set[str]) -> None:
        for ref in refs:
            if ref.startswith(TARGET_PREFIX):
                self._vault.delete(ref)

    # ------------------------------------------------------------------ queries
    def all(self) -> list[Target]:
        # Majakka's own definition wins over a plugin's with the same id.
        return list({**self._discovered, **self._own}.values())

    def get(self, target_id: str) -> Target | None:
        return self._own.get(target_id) or self._discovered.get(target_id)

    def is_own(self, target_id: str) -> bool:
        """Defined in Majakka, so it can be changed here."""
        return target_id in self._own

    def select(
        self,
        *,
        ids: list[str] | None = None,
        tags: list[str] | None = None,
        groups: list[str] | None = None,
        name_glob: str | None = None,
    ) -> list[Target]:
        """Select targets: all given criteria must match (AND)."""
        out = []
        for t in self.all():
            if ids and t.id not in ids:
                continue
            if tags and not set(tags) <= set(t.tags):
                continue
            if groups and not set(groups) & set(t.groups):
                continue
            if name_glob and not fnmatch.fnmatch(t.name, name_glob):
                continue
            out.append(t)
        return out


def _id_from(name: str) -> str:
    made = re.sub(r"[^a-z0-9_.-]+", "-", name.lower())[:64].strip("-._")
    if not made:
        raise TargetError("Name: use at least one letter from a to z, or a digit.")
    return made


def _columns(spec: TargetSpec) -> dict[str, Any]:
    return spec.model_dump(exclude={"id", "settings", "credentials_later"})


def _host_key_checking(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """For the audit log: turning this off matters more than other settings."""
    skip = bool(new.get("skip_host_key_check"))
    if skip == bool(old.get("skip_host_key_check")):
        return {}
    return {"host_key_checking": "off" if skip else "on"}
