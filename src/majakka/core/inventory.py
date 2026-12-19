"""Inventory service: the targets Majakka knows.

Targets are defined in the web UI or API and kept in the database. InventorySource
plugins (a YAML file, hypervisor APIs, ...) can supply more; those are read-only
here, held in memory and read again on every refresh.
"""

from __future__ import annotations

import fnmatch
import re
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from majakka.core.audit import AuditLog
from majakka.core.db import Database, TargetRecord
from majakka.core.models import Connection, Target, TargetKind
from majakka.core.plugins.capabilities import Capability, InventorySource
from majakka.core.plugins.manager import PluginManager
from majakka.core.secrets import check_reference
from majakka.log import get_logger

log = get_logger(__name__)

OWN_SOURCE = "majakka"  # Target.source of targets defined in Majakka itself
_ADDRESS_RE = re.compile(r"[A-Za-z0-9:\[][^\s/@]{0,252}")
_SECRET_OPTION_RE = re.compile(r"passw|secret|token|private.?key|api.?key", re.IGNORECASE)

Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^,]*$")
]


class TargetError(ValueError):
    """The change is not possible. The message is for the user."""


class TargetNotFoundError(TargetError):
    pass


class TargetConflictError(TargetError):
    pass


class ConnectionSpec(Connection):
    """Connection settings from a user. An unknown field, such as a password, is
    an error, so that nobody believes it was saved."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    transport: str = Field("ssh", pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    port: int | None = Field(None, ge=1, le=65535)
    username: str | None = Field(None, max_length=128)

    @field_validator("address")
    @classmethod
    def _address(cls, value: str) -> str:
        if not _ADDRESS_RE.fullmatch(value):
            raise ValueError("enter a hostname or IP address")
        return value

    @field_validator("credential_ref")
    @classmethod
    def _credential_ref(cls, value: str | None) -> str | None:
        if value:
            check_reference(value)
        return value or None

    @field_validator("options")
    @classmethod
    def _options(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key, v in value.items():
            if _SECRET_OPTION_RE.search(key):
                raise ValueError("secrets are not allowed here: use credential_ref")
            if not isinstance(v, str | int | float | bool):
                raise ValueError(f"{key} must be text, a number or true/false")
        return value


class TargetSpec(BaseModel):
    """What a user enters to define a target."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Permanent: job history refers to it. Made from the name if left out.
    id: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    name: str = Field(min_length=1, max_length=128)
    kind: TargetKind = TargetKind.HOST
    connection: ConnectionSpec
    tags: list[Label] = Field(default_factory=list)
    groups: list[Label] = Field(default_factory=list)

    @field_validator("tags", "groups")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        return sorted(set(value))


class InventoryService:
    def __init__(self, plugins: PluginManager, db: Database, audit: AuditLog) -> None:
        self._plugins = plugins
        self._db = db
        self._audit = audit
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
            self._own = {r.id: _to_target(r) for r in records}

    # ------------------------------------------------------------------ changes
    async def create(self, spec: TargetSpec) -> Target:
        target_id = spec.id or _id_from(spec.name)
        existing = self.get(target_id)
        if existing is not None:
            raise TargetConflictError(
                f"There is already a target with the id {target_id} (from {existing.source})."
            )
        async with self._db.session() as s:
            s.add(TargetRecord(id=target_id, **_columns(spec)))
            try:
                await s.commit()
            except IntegrityError as exc:
                raise TargetConflictError(
                    f"There is already a target with the id {target_id}."
                ) from exc
        await self._load_own()
        detail: dict[str, Any] = (
            {} if spec.connection.verify_host_key else {"host_key_checking": "off"}
        )
        await self._audit.record(
            "target.created", target_id, address=spec.connection.address, **detail
        )
        return self._own[target_id]

    async def update(self, target_id: str, spec: TargetSpec) -> Target:
        """Replace everything but the id."""
        self._check_own(target_id)
        if spec.id not in (None, target_id):
            raise TargetError("The id of a target cannot change.")
        async with self._db.session() as s:
            rec = await s.get(TargetRecord, target_id)
            if rec is None:
                raise TargetNotFoundError(f"There is no target {target_id}.")
            changed = []
            detail: dict[str, Any] = {}
            verify = spec.connection.verify_host_key
            if rec.connection.get("verify_host_key", True) != verify:
                detail["host_key_checking"] = "on" if verify else "off"
            for column, value in _columns(spec).items():
                if getattr(rec, column) != value:
                    changed.append(column)
                    setattr(rec, column, value)
            await s.commit()
        await self._load_own()
        if changed:
            await self._audit.record(
                "target.updated", target_id, changed_settings=changed, **detail
            )
        return self._own[target_id]

    async def delete(self, target_id: str) -> None:
        self._check_own(target_id)
        async with self._db.session() as s:
            rec = await s.get(TargetRecord, target_id)
            if rec is not None:
                await s.delete(rec)
                await s.commit()
        await self._load_own()
        await self._audit.record("target.deleted", target_id)

    def _check_own(self, target_id: str) -> None:
        target = self.get(target_id)
        if target is None:
            raise TargetNotFoundError(f"There is no target {target_id}.")
        if target_id not in self._own:
            raise TargetConflictError(f"{target_id} comes from {target.source}. Change it there.")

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
        raise TargetError("No id can be made from this name. Enter one.")
    return made


def _columns(spec: TargetSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json", exclude={"id"})


def _to_target(r: TargetRecord) -> Target:
    return Target(
        id=r.id,
        name=r.name,
        kind=TargetKind(r.kind),
        connection=Connection.model_validate(r.connection),
        tags=r.tags,
        groups=r.groups,
        source=OWN_SOURCE,
    )
