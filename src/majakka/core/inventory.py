"""Inventory service: the hosts Majakka knows.

Hosts are defined in the web UI or API and kept in the database, with their
credentials in an encrypted vault. InventorySource plugins (a YAML file, hypervisor
APIs, ...) can supply more; those are read-only here, held in memory and read again
on every refresh.
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Annotated, Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import select

from majakka.core.db import Database, HostRecord
from majakka.core.location import check_location
from majakka.core.logbook import AuditLog
from majakka.core.models import Host, MaintenanceWindow
from majakka.core.os_types import (
    Checked,
    OSTypeRegistry,
    check,
    connection_for,
    needs_credentials,
    same_login,
)
from majakka.core.plugins.capabilities import Capability, InventorySource
from majakka.core.plugins.manager import PluginManager
from majakka.core.secrets import HOST_PREFIX, SecretStore, SecretVault, check_reference
from majakka.log import get_logger

log = get_logger(__name__)

OWN_SOURCE = "majakka"  # Host.source of hosts defined in Majakka itself
REFERENCE = "secret:"  # "secret:<name>" uses a Docker secret instead of a typed value
_ADDRESS_RE = re.compile(r"[A-Za-z0-9:\[][^\s/@]{0,252}")

ENTER_AGAIN = (
    "The address, the port or the checks of this host changed. Majakka does not send saved "
    "credentials to another place: enter them again."
)

Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^,]*$")
]


class HostError(ValueError):
    """The change is not possible. The messages are for the user."""

    def __init__(self, *messages: str) -> None:
        super().__init__(" ".join(messages))
        self.messages = list(messages)


class HostNotFoundError(HostError):
    pass


class HostConflictError(HostError):
    pass


class HostSpec(BaseModel):
    """What a user enters to define a host."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # Permanent: job history refers to it. Made from the name if left out.
    id: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    name: str = Field(min_length=1, max_length=128)
    address: str
    os_type: str = Field(max_length=32)
    ping: bool
    tags: list[Label] = Field(default_factory=list)
    plugins: list[str] = Field(default_factory=list)  # ids of plugins that are to use it
    location: str = ""  # free text, see location.py
    maintenance: MaintenanceWindow | None = None  # see maintenance.py
    # The settings of the OS type, secrets included. A saved secret may be left out.
    settings: dict[str, str | int | bool | None] = Field(default_factory=dict)
    # Allow missing credentials: Majakka creates an account afterwards.
    credentials_later: bool = False

    @field_validator("address")
    @classmethod
    def _address(cls, value: str) -> str:
        if not _ADDRESS_RE.fullmatch(value):
            raise ValueError("enter a hostname or IP address")
        return value

    @field_validator("location")
    @classmethod
    def _location(cls, value: str) -> str:
        return check_location(value)

    @field_validator("tags", "plugins")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        return sorted(set(value))


class TagChange(BaseModel):
    """Tags to add to several hosts and to remove from them. The case of a tag does not matter,
    as for the tags of plugins."""

    model_config = ConfigDict(extra="forbid")

    hosts: list[str] = Field(min_length=1)  # ids
    add: list[Label] = Field(default_factory=list)
    remove: list[Label] = Field(default_factory=list)

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not self.add and not self.remove:
            raise ValueError("enter a tag")
        if both := {t.casefold() for t in self.add} & {t.casefold() for t in self.remove}:
            raise ValueError(f"cannot both add and remove {', '.join(sorted(both))}")
        return self

    def apply(self, tags: list[str]) -> list[str]:
        gone = {t.casefold() for t in self.remove}
        out = {t.casefold(): t for t in tags if t.casefold() not in gone}
        for tag in self.add:
            out.setdefault(tag.casefold(), tag)
        return sorted(out.values())


class InventoryService:
    def __init__(
        self, plugins: PluginManager, db: Database, audit: AuditLog, secrets: SecretStore
    ) -> None:
        self.os_types = OSTypeRegistry(plugins)
        self.on_change: Callable[[], None] = lambda: None
        # With the id of a host whose login or address changed, or that was deleted.
        self.on_login_change: Callable[[str], None] = lambda _: None
        # With the id of a host that has another password for the same account.
        self.on_password_change: Callable[[str], None] = lambda _: None
        # With a host as it was, if its address or port changed, or it was deleted.
        self.on_moved: Callable[[Host], Awaitable[None]] = _nothing
        # With the id of a host that was deleted.
        self.on_deleted: Callable[[str], Awaitable[None]] = _nothing_by_id
        # What is known about a host now, for Host.facts.
        self.facts: Callable[[Host], dict[str, Any]] = lambda _: {}
        self._plugins = plugins
        self._db = db
        self._audit = audit
        self._secrets = secrets
        self._changing = asyncio.Lock()
        self._own: dict[str, Host] = {}
        self._discovered: dict[str, Host] = {}

    async def refresh(self) -> None:
        hosts: dict[str, Host] = {}
        for plugin in self._plugins.with_capability(Capability.MAJAKKA_HOSTS):
            assert isinstance(plugin, InventorySource)
            try:
                for t in await plugin.discover():
                    if t.id in hosts:
                        log.warning("inventory.duplicate", host=t.id, source=t.source)
                    hosts[t.id] = t
            except Exception as exc:  # noqa: BLE001
                log.error("inventory.source_failed", plugin=plugin.manifest.id, error=repr(exc))
        self._discovered = hosts
        await self._load_own()
        for host_id in self._own.keys() & hosts.keys():
            log.warning("inventory.duplicate", host=host_id, source=hosts[host_id].source)
        log.info("inventory.refreshed", count=len(self.all()))

    async def _load_own(self) -> None:
        async with self._db.session() as s:
            records = (await s.execute(select(HostRecord))).scalars()
            self._own = {r.id: self._to_host(r) for r in records}
        self.on_change()

    def _to_host(self, r: HostRecord) -> Host:
        return Host(
            id=r.id,
            name=r.name,
            os_type=r.os_type,
            connection=connection_for(
                self.os_types.get(r.os_type), r.address, r.settings, r.secret_refs
            ),
            ping=r.ping,
            tags=r.tags,
            plugins=r.plugins,
            location=r.location or "",
            maintenance=MaintenanceWindow.model_validate(r.maintenance) if r.maintenance else None,
            settings=r.settings,
            secret_refs=r.secret_refs,
            source=OWN_SOURCE,
        )

    # ------------------------------------------------------------------ changes
    async def create(
        self, spec: HostSpec, *, any_secret: bool = False, references: Collection[str] = ()
    ) -> Host:
        """``any_secret``: whether the user may choose any Docker secret as a credential, which is
        for administrators. ``references``: the names of those that they may use anyway."""
        host_id = spec.id or _id_from(spec.name)
        async with self._changing:
            existing = self.get(host_id)
            if existing is not None:
                raise HostConflictError(
                    f"There is already a host with the id {host_id} (from {existing.source})."
                )
            self._check_plugins(spec, [])
            checked = self._check(spec, {}, None if any_secret else references)
            rec = HostRecord(id=host_id, **_columns(spec), settings=checked.settings)
            rec.secret_refs = self._store(host_id, checked, {})
            async with self._db.session() as s:
                s.add(rec)
                await s.commit()
            await self._load_own()
        await self._audit.record(
            "host.add",
            host_id,
            os_type=spec.os_type,
            address=spec.address,
            **_host_key_checking({}, checked.settings),
        )
        return self._own[host_id]

    async def update(
        self,
        host_id: str,
        spec: HostSpec,
        *,
        any_secret: bool = False,
        references: Collection[str] = (),
    ) -> Host:
        """Replace everything but the id. Secrets that are left out stay, but only for the same
        place: they were entered for that machine, and must not be sent to another one. The other
        arguments are as for create()."""
        async with self._changing:
            self._check_own(host_id)
            if spec.id not in (None, host_id):
                raise HostError("The id of a host cannot change.")
            async with self._db.session() as s:
                rec = await s.get(HostRecord, host_id)
                if rec is None:
                    raise HostNotFoundError(f"There is no host {host_id}.")
                self._check_plugins(spec, rec.plugins)
                # Another OS type's password is for something else: ask for a new one.
                types = self.os_types
                same = same_login(types.get(rec.os_type), types.get(spec.os_type))
                saved = rec.secret_refs if same or rec.os_type == spec.os_type else {}
                known = {*references, *saved.values()}
                checked = self._check(spec, saved, None if any_secret else known)
                if _elsewhere(rec.address, rec.settings, spec.address, checked.settings):
                    saved, kept = {}, checked.kept_secrets
                    try:
                        checked = self._check(spec, saved, None if any_secret else references)
                    except HostError as exc:
                        raise HostError(*([ENTER_AGAIN] if kept else []), *exc.messages) from None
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
                rec.secret_refs = self._store(host_id, checked, saved)
                await s.commit()
            self._forget(set(old_refs.values()) - set(rec.secret_refs.values()))
            if set(changed) - {"name", "ping", "tags", "plugins", "location", "maintenance"}:
                self.on_login_change(host_id)
            before = self._own[host_id]
            await self._load_own()
            if set(changed) & {"address", "port", "os_type"}:
                await self.on_moved(before)
        if changed:
            await self._audit.record(
                "host.edit",
                host_id,
                changed_settings=changed,
                **_host_key_checking(old, checked.settings),
            )
        return self._own[host_id]

    async def change_tags(self, change: TagChange) -> list[Host]:
        """All of the hosts, or none if one cannot be changed. Returns those that changed."""
        ids = list(dict.fromkeys(change.hosts))
        changed = []
        async with self._changing:
            for host_id in ids:
                self._check_own(host_id)
            async with self._db.session() as s:
                for host_id in ids:
                    rec = await s.get(HostRecord, host_id)
                    if rec is None:
                        raise HostNotFoundError(f"There is no host {host_id}.")
                    tags = change.apply(rec.tags)
                    if set(tags) != set(rec.tags):
                        rec.tags = tags
                        changed.append(host_id)
                await s.commit()
            if changed:
                await self._load_own()
            hosts = [self._own[host_id] for host_id in changed]
        for host_id in changed:
            await self._audit.record("host.edit", host_id, changed_settings=["tags"])
        return hosts

    async def set_account(
        self,
        host_id: str,
        address: str,
        settings: dict[str, Any],
        *,
        references: Collection[str] = (),
    ) -> Host:
        """Save the login of a new account, if the host is still the same machine. ``references``
        is as for create()."""
        self._check_own(host_id)
        t = self._own[host_id]
        if t.connection.address != address:
            raise HostConflictError("The host's address has changed.")
        spec = HostSpec(
            id=host_id,
            name=t.name,
            address=address,
            os_type=t.os_type,
            ping=t.ping,
            tags=t.tags,
            plugins=t.plugins,
            location=t.location,
            maintenance=t.maintenance,
            settings=settings,
        )
        return await self.update(host_id, spec, references=references)

    async def set_password(self, hosts: list[Host], value: str) -> list[Host]:
        """A new password for the account that all of these use. Returns those that have it now:
        not the ones that got another login meanwhile."""
        saved = []
        async with self._changing:
            for h in hosts:
                now, ref = self._own.get(h.id), f"{HOST_PREFIX}{h.id}.password"
                if (
                    now
                    and now.connection == h.connection
                    and now.secret_refs.get("password") == ref
                ):
                    self._vault.put(ref, value)
                    self.on_password_change(h.id)
                    saved.append(now)
        for h in saved:
            await self._audit.record("host.edit", h.id, changed_settings=["password"])
        return saved

    async def set_secret(self, host: Host, name: str, value: str) -> Host:
        """Save a secret that a plugin made on the host, such as an API token. Not for the
        login itself: that is up to the user, and set_account()."""
        async with self._changing:
            self._check_own(host.id)
            now = self._own[host.id]
            if (now.os_type, now.connection.address) != (host.os_type, host.connection.address):
                raise HostConflictError("The host was changed meanwhile.")
            os_type = self.os_types.get(host.os_type)
            fields = {f.name: f for f in os_type.fields} if os_type else {}
            if name not in fields or not fields[name].is_secret or fields[name].required:
                raise HostError(f"{name} is not an optional secret of this OS type.")
            ref = f"{HOST_PREFIX}{host.id}.{name}"
            self._vault.put(ref, value)
            async with self._db.session() as s:
                rec = await s.get(HostRecord, host.id)
                if rec is None:
                    raise HostNotFoundError(f"There is no host {host.id}.")
                rec.secret_refs = {**rec.secret_refs, name: ref}
                await s.commit()
            await self._load_own()
        await self._audit.record("host.edit", host.id, changed_settings=[name])
        return self._own[host.id]

    def needs_credentials(self, host: Host) -> bool:
        return self.is_own(host.id) and needs_credentials(self.os_types.get(host.os_type), host)

    async def delete(self, host_id: str) -> None:
        async with self._changing:
            self._check_own(host_id)
            async with self._db.session() as s:
                rec = await s.get(HostRecord, host_id)
                if rec is not None:
                    await s.delete(rec)
                    await s.commit()
                    self._forget(set(rec.secret_refs.values()))
                    self.on_login_change(host_id)
            before = self._own[host_id]
            await self._load_own()
            await self.on_moved(before)
            await self.on_deleted(host_id)
        await self._audit.record("host.delete", host_id)

    def _check_own(self, host_id: str) -> None:
        host = self.get(host_id)
        if host is None:
            raise HostNotFoundError(f"There is no host {host_id}.")
        if host_id not in self._own:
            raise HostConflictError(f"{host_id} comes from {host.source}. Change it there.")

    def _check_plugins(self, spec: HostSpec, saved: list[str]) -> None:
        # One that is not loaded now may stay chosen.
        unknown = set(spec.plugins) - self._plugins.host_users().keys() - set(saved)
        if unknown:
            names = ", ".join(sorted(unknown))[:100]
            raise HostError(f"Plugins: no enabled plugin that uses hosts is called {names}.")

    # ------------------------------------------------------------------ secrets
    def _check(
        self, spec: HostSpec, saved: dict[str, str], references: Collection[str] | None
    ) -> Checked:
        """``references``: the only Docker secrets that may be chosen. None: any."""
        os_type = self.os_types.get(spec.os_type)
        if os_type is None:
            raise HostError("OS type: choose one from the list.")
        later = spec.credentials_later
        if later and os_type.service_account is None:
            raise HostError(f"Majakka cannot create an account on {os_type.label} hosts.")
        checked = check(
            os_type.fields, os_type.label, spec.settings, saved, credentials_later=later
        )
        labels = {f.name: f.label for f in os_type.fields}
        for name, value in checked.new_secrets.items():
            if value.startswith(REFERENCE):
                ref = value.removeprefix(REFERENCE).strip()
                try:
                    check_reference(ref)
                    if references is not None and ref not in references:
                        raise ValueError("only an administrator can choose a Docker secret")
                    if not self._secrets.exists(ref):
                        raise ValueError("there is no secret with this name")
                except ValueError as exc:
                    checked.errors.append(f"{labels[name]}: {exc}")
        if checked.errors:
            raise HostError(*checked.errors)
        return checked

    @property
    def _vault(self) -> SecretVault:
        if self._secrets.vault is None:
            raise HostError("The secret vault is not available.")
        return self._secrets.vault

    def _store(self, host_id: str, checked: Checked, saved: dict[str, str]) -> dict[str, str]:
        """Encrypt the new secrets. Returns the reference of every secret."""
        refs = {name: saved[name] for name in checked.kept_secrets}
        for name, value in checked.new_secrets.items():
            if value.startswith(REFERENCE):
                refs[name] = value.removeprefix(REFERENCE).strip()
            else:
                refs[name] = f"{HOST_PREFIX}{host_id}.{name}"
                self._vault.put(refs[name], value)
        return refs

    def _forget(self, refs: set[str]) -> None:
        for ref in refs:
            if ref.startswith(HOST_PREFIX):
                self._vault.delete(ref)

    # ------------------------------------------------------------------ queries
    def has_sources(self) -> bool:
        """Whether a plugin provides hosts: without one there is nothing to refresh."""
        return bool(self._plugins.with_capability(Capability.MAJAKKA_HOSTS))

    def all(self) -> list[Host]:
        # Majakka's own definition wins over a plugin's with the same id.
        return [self._with_facts(h) for h in {**self._discovered, **self._own}.values()]

    def get(self, host_id: str) -> Host | None:
        host = self._own.get(host_id) or self._discovered.get(host_id)
        return self._with_facts(host) if host else None

    def os_logo(self, host_id: str) -> str:
        """The shapes of the logo of its OS, "" if there is none."""
        host = self.get(host_id)
        return self.os_types.logo(host.os_type, str(host.facts.get("os", ""))) if host else ""

    def _with_facts(self, host: Host) -> Host:
        # A copy: what is known changes, and must not stay after it is not known any more.
        return host.model_copy(update={"facts": {**host.facts, **self.facts(host)}})

    def is_own(self, host_id: str) -> bool:
        """Defined in Majakka, so it can be changed here."""
        return host_id in self._own

    def select(
        self,
        *,
        ids: list[str] | None = None,
        tags: list[str] | None = None,
        groups: list[str] | None = None,
        name_glob: str | None = None,
    ) -> list[Host]:
        """Select hosts: all given criteria must match (AND)."""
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


async def _nothing(_: Host) -> None: ...


async def _nothing_by_id(_: str) -> None: ...


def _elsewhere(
    old_address: str, old: Mapping[str, Any], address: str, new: Mapping[str, Any]
) -> bool:
    """Whether the credentials would go to another place than before, or to one that is checked
    less."""
    if address.lower() != old_address.lower():
        return True
    if old.get("port") != new.get("port"):
        return True
    # Of an API. Another OS type may bring or take one: then nothing saved goes there.
    if any(old[n] != new[n] for n in old.keys() & new.keys() if n.endswith("_port")):
        return True
    if new.get("skip_host_key_check") and not old.get("skip_host_key_check"):
        return True
    # Of WinRM: only "https" checks who answers.
    return old.get("protocol") != new.get("protocol") and new.get("protocol") != "https"


def _id_from(name: str) -> str:
    made = re.sub(r"[^a-z0-9_.-]+", "-", name.lower())[:64].strip("-._")
    if not made:
        raise HostError("Name: use at least one letter from a to z, or a digit.")
    return made


def _columns(spec: HostSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json", exclude={"id", "settings", "credentials_later"})


def _host_key_checking(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """For the audit log: turning this off matters more than other settings."""
    skip = bool(new.get("skip_host_key_check"))
    if skip == bool(old.get("skip_host_key_check")):
        return {}
    return {"host_key_checking": "off" if skip else "on"}
