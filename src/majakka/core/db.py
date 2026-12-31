"""Persistence for operational state: job history, audit and activity log, last-seen
check results, and the platform's own settings (hosts, workflows, SSH host keys,
login methods, local users).

Majakka does not store packages, code, or the hosts that plugins discover.
Secret values are never written here: records hold secret *references*
(see :mod:`majakka.core.secrets`). Local-user passwords are stored only as
Argon2id hashes.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import (
    JSON,
    Boolean,
    Connection,
    DateTime,
    Float,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from majakka.log import get_logger

log = get_logger(__name__)
MIGRATIONS = Path(__file__).parent / "migrations"


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class JobRecord(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # "patch.check", "patch.apply" or "workflow.run", see jobs.py
    kind: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), index=True)
    requested_by: Mapped[str | None] = mapped_column(String(128))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    results: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LogRecord(Base):
    """The columns that the logs have in common."""

    __abstract__ = True

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    actor: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(128))  # "<area>.<action>", see logbook.py
    subject: Mapped[str | None] = mapped_column(String(128))  # what was acted on
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    client: Mapped[str | None] = mapped_column(String(64))  # network address
    outcome: Mapped[str] = mapped_column(String(16), default="success", server_default="success")


class AuditRecord(LogRecord):
    """A change to Majakka's configuration, or a sign-in."""

    __tablename__ = "audit"


class ActivityRecord(LogRecord):
    """An action on a host, or the start of a job or workflow."""

    __tablename__ = "activity"

    host_id: Mapped[str | None] = mapped_column(String(128), index=True)
    job_id: Mapped[str | None] = mapped_column(String(36))


class ExceptionRecord(LogRecord):
    """An issue that a plugin found on a host and that someone accepted, or no longer accepts."""

    __tablename__ = "exceptions"

    host_id: Mapped[str | None] = mapped_column(String(128), index=True)


class AuthProviderRecord(Base):
    """A configured external login method (LDAP, OIDC or SAML)."""

    __tablename__ = "auth_providers"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(16))  # ldap | oidc | saml
    name: Mapped[str] = mapped_column(String(128))
    preset: Mapped[str | None] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Non-secret settings; secret fields hold a secret reference name.
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    role_mapping: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
    sessions_since: Mapped[float] = mapped_column(Float, default=time.time)  # as for local users


class EndedSessionRecord(Base):
    """A session that someone signed out of. Its cookie would work until it expires."""

    __tablename__ = "ended_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    until: Mapped[float] = mapped_column(Float)  # it has expired by then, in Unix time


class LocalUserRecord(Base):
    __tablename__ = "local_users"

    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[int] = mapped_column(Integer)
    # Break-glass accounts can still sign in when local login is restricted.
    break_glass: Mapped[bool] = mapped_column(Boolean, default=False)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Sessions from before this do not count, in Unix time: such as before a new password.
    sessions_since: Mapped[float] = mapped_column(Float, default=time.time)


class HostRecord(Base):
    """A host defined in the web UI or API. Those from plugins are not stored."""

    __tablename__ = "hosts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    os_type: Mapped[str] = mapped_column(String(32))
    address: Mapped[str] = mapped_column(String(253))
    ping: Mapped[bool] = mapped_column(Boolean)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    plugins: Mapped[list[str]] = mapped_column(JSON, default=list)
    location: Mapped[str] = mapped_column(String(200), default="", server_default="")
    # A models.MaintenanceWindow.
    maintenance: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Field name -> secret reference name. Never a secret.
    secret_refs: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class WorkflowRecord(Base):
    """Actions of plugins, with the conditions between them."""

    __tablename__ = "workflows"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    # See workflow_spec.py for these. They never hold secrets.
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    variables: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, server_default="[]")
    triggers: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class HostKeyRecord(Base):
    """An SSH host key trusted in the web UI or API, for one address and port."""

    __tablename__ = "host_keys"
    __table_args__ = (UniqueConstraint("host", "port", "fingerprint", name="uq_host_keys"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    host: Mapped[str] = mapped_column(String(255))  # lower case, as in the host
    port: Mapped[int] = mapped_column(Integer)
    algorithm: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))
    public_key: Mapped[str] = mapped_column(Text)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class HostAccessRecord(Base):
    """What is known about Majakka's account on a host, also one from a plugin."""

    __tablename__ = "host_access"

    host_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    known: Mapped[dict[str, Any]] = mapped_column(JSON)  # see access.Known. Never a secret.


class HostDataRecord(Base):
    """What one plugin last reported about a host, see host_data.py. Numbers only."""

    __tablename__ = "host_data"

    host_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    values: Mapped[dict[str, int]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LayoutRecord(Base):
    """The panels one user has on a page: which ones, in what order and size. Of the page
    "_dashboards", the panels are the dashboards themselves: see DASHBOARDS in dashboard.py."""

    __tablename__ = "layouts"

    # "<provider>/<username>": the same name at two login methods is two people.
    owner: Mapped[str] = mapped_column(String(320), primary_key=True)
    page: Mapped[str] = mapped_column(String(140), primary_key=True)  # DASHBOARD, or of a plugin
    panels: Mapped[list[dict[str, Any]]] = mapped_column(JSON)  # see Placement
    # Keys of the usual panels that the user removed, to tell them from those that are new, and
    # of link widgets of the plugin, after "widget:".
    removed: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Keys of the widgets in its title bar, in order, and link widgets as {"key", "url", "text",
    # "icon"}: see LINK_WIDGET in dashboard.py. None: the usual ones.
    widgets: Mapped[list[str | dict[str, str]] | None] = mapped_column(
        JSON, nullable=True, default=None
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )


class TableColumnsRecord(Base):
    """What one user changed about the columns of a table, and how they sorted it."""

    __tablename__ = "table_columns"

    owner: Mapped[str] = mapped_column(String(320), primary_key=True)  # as in LayoutRecord
    table_id: Mapped[str] = mapped_column(String(200), primary_key=True)  # see _tables.html
    columns: Mapped[dict[str, bool]] = mapped_column(JSON)  # title -> whether it is shown
    sequence: Mapped[list[str]] = mapped_column(JSON, default=list)  # titles; empty: the usual
    # The title of a column after "+" or "-", as in web/tables.py. Empty: the usual.
    sort: Mapped[str] = mapped_column(String(201), default="")
    # The keys of the rows they marked with a star: they stay at the top, whatever the sort.
    favorites: Mapped[list[str]] = mapped_column(JSON, default=list)


class SidebarRecord(Base):
    """The order one user chose for the sidebar, and what they hid. See web/nav.py."""

    __tablename__ = "sidebars"

    owner: Mapped[str] = mapped_column(String(320), primary_key=True)  # as in LayoutRecord
    entries: Mapped[dict[str, list[str]]] = mapped_column(JSON)  # section or "hidden" -> addresses


class PreferenceRecord(Base):
    """What one user chose for themselves only, such as dark or light. See core/system.py."""

    __tablename__ = "preferences"

    owner: Mapped[str] = mapped_column(String(320), primary_key=True)  # as in LayoutRecord
    values: Mapped[dict[str, Any]] = mapped_column(JSON)  # name -> value


class ProfileRecord(Base):
    """What one user tells about themselves, and what their login method told at sign-in. See
    core/profiles.py. The user sees and can delete all of it on their own settings pages."""

    __tablename__ = "profiles"

    owner: Mapped[str] = mapped_column(String(320), primary_key=True)  # as in LayoutRecord
    display_name: Mapped[str] = mapped_column(String(128), default="")  # "": as learned
    email: Mapped[str] = mapped_column(String(254), default="")  # "": as learned
    # Kept from the last sign-in: {"display_name", "email", "at"}. Empty if the user said not to.
    learned: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    keep_learned: Mapped[bool] = mapped_column(Boolean, default=True)
    # Read only where it is shown, see Profiles.avatar(): pages load the rest of the row.
    avatar: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    avatar_type: Mapped[str] = mapped_column(String(32), default="")  # image/png, ...
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PluginEntry(Base):
    """One value that a plugin keeps."""

    __abstract__ = True

    plugin_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    size: Mapped[int] = mapped_column(Integer)  # of the value, in bytes as JSON
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PluginCacheRecord(PluginEntry):
    """What plugins keep to show it quickly. They can always read it again."""

    __tablename__ = "plugin_cache"


class PluginStoreRecord(PluginEntry):
    """What plugins keep and cannot read again. Never deleted by Majakka itself."""

    __tablename__ = "plugin_store"


class SettingRecord(Base):
    """Small key/value store for platform settings edited in the web UI."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


def migrate(connection: Connection) -> None:
    """Bring the database schema up to date, keeping its data."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    cfg.attributes["connection"] = connection
    logging.getLogger("alembic").setLevel(logging.WARNING)
    scripts = ScriptDirectory.from_config(cfg)
    before = MigrationContext.configure(connection).get_current_revision()
    if before is not None and before not in {s.revision for s in scripts.walk_revisions()}:
        raise RuntimeError(
            f"The database is at schema {before}, which this version of Majakka does not know. "
            "It was used by a newer version: upgrade Majakka, or restore an older database."
        )
    if before != scripts.get_current_head():
        command.upgrade(cfg, "head")
        log.info("db.migrated", before=before, after=scripts.get_current_head())


class Database:
    def __init__(self, url: str) -> None:
        self.engine: AsyncEngine = create_async_engine(url)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(migrate)

    async def get_setting(self, key: str, default: Any = None) -> Any:
        async with self.session() as s:
            rec = await s.get(SettingRecord, key)
        return default if rec is None else rec.value

    async def set_setting(self, key: str, value: Any) -> None:
        async with self.session() as s:
            rec = await s.get(SettingRecord, key)
            if rec is None:
                s.add(SettingRecord(key=key, value=value))
            else:
                rec.value = value
            await s.commit()

    async def scalar_int(self, sql: str) -> int:
        async with self.engine.connect() as conn:
            return int(await conn.scalar(text(sql)) or 0)

    async def size(self) -> int:
        """Bytes the whole database takes on disk."""
        if self.engine.dialect.name == "postgresql":
            return await self.scalar_int("SELECT pg_database_size(current_database())")
        return await self.scalar_int(
            "SELECT page_count * page_size FROM pragma_page_count(), pragma_page_size()"
        )

    async def close(self) -> None:
        await self.engine.dispose()
