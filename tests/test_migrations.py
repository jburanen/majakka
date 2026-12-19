"""Database migrations: fresh installs, databases from before migrations, newer ones."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, inspect, select, text

from majakka.core.db import MIGRATIONS, Base, Database, TargetRecord

# What Majakka's create_all() made before there were migrations (an excerpt).
OLD_SCHEMA = (
    "CREATE TABLE audit (id INTEGER NOT NULL PRIMARY KEY, at DATETIME NOT NULL, "
    "actor VARCHAR(128) NOT NULL, action VARCHAR(128) NOT NULL, target_id VARCHAR(128), "
    "detail JSON NOT NULL)",
    "CREATE INDEX ix_audit_at ON audit (at)",
    'CREATE TABLE settings ("key" VARCHAR(64) NOT NULL PRIMARY KEY, value JSON NOT NULL)',
    "INSERT INTO audit VALUES (1, '2026-01-01 00:00:00', 'alice', 'x.y', 't1', '{}')",
    "INSERT INTO settings VALUES ('setup_complete', 'true')",
)


def _db(tmp_path: Path) -> Database:
    return Database(f"sqlite+aiosqlite:///{(tmp_path / 'm.db').as_posix()}")


def _differences(connection: Connection) -> list[Any]:
    return list(compare_metadata(MigrationContext.configure(connection), Base.metadata))


async def test_migrations_match_the_models(tmp_path: Path) -> None:
    db = _db(tmp_path)
    await db.init()
    await db.init()  # a second start changes nothing
    async with db.engine.connect() as conn:
        assert await conn.run_sync(_differences) == [], "a model change needs a migration"
    await db.close()


async def test_database_from_before_migrations_keeps_its_data(tmp_path: Path) -> None:
    db = _db(tmp_path)
    async with db.engine.begin() as conn:
        for statement in OLD_SCHEMA:
            await conn.execute(text(statement))
    await db.init()
    assert await db.get_setting("setup_complete") is True
    async with db.engine.connect() as conn:
        row = (await conn.execute(text("SELECT actor, subject, outcome FROM audit"))).one()
        assert tuple(row) == ("alice", "t1", "success")
        assert await conn.run_sync(_differences) == []
        indexes = await conn.run_sync(lambda c: inspect(c).get_indexes("audit"))
        assert [i["name"] for i in indexes] == ["ix_audit_at"]
    await db.close()


async def test_newer_database_is_refused(tmp_path: Path) -> None:
    db = _db(tmp_path)
    await db.init()
    async with db.engine.begin() as conn:
        await conn.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    with pytest.raises(RuntimeError, match="newer version"):
        await db.init()
    await db.close()


async def test_targets_from_before_kinds_had_settings(tmp_path: Path) -> None:
    """0006 and back: connections become settings, and groups become tags."""
    old = {
        "web": (
            "host",
            {
                "transport": "ssh",
                "address": "192.0.2.10",
                "port": None,
                "username": "majakka",
                "credential_ref": "lab_password",
                "verify_host_key": False,
                "options": {"auth": "password"},
            },
        ),
        "key": ("hypervisor", {"address": "192.0.2.11", "credential_ref": "ssh_key_lab"}),
        "win": ("host", {"transport": "winrm", "address": "192.0.2.12"}),
    }
    db = _db(tmp_path)
    await db.init()

    def back(conn: Connection) -> None:
        config = Config()
        config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
        config.attributes["connection"] = conn
        command.downgrade(config, "0005")

    async with db.engine.begin() as conn:
        await conn.run_sync(back)
        for id_, (kind, connection) in old.items():
            await conn.execute(
                text(
                    "INSERT INTO targets (id, name, kind, connection, tags, groups, "
                    "created_at, updated_at) VALUES (:id, :id, :kind, :connection, "
                    """'["apt"]', '["web"]', '2026-01-01', '2026-01-01')"""
                ),
                {"id": id_, "kind": kind, "connection": json.dumps(connection)},
            )
    await db.init()
    async with db.session() as s:
        found = {t.id: t for t in (await s.scalars(select(TargetRecord))).all()}
    web = found["web"]
    assert (web.kind, web.address, web.ping, web.tags) == (
        "linux",
        "192.0.2.10",
        False,
        ["apt", "web"],
    )
    assert web.settings == {
        "username": "majakka",
        "auth": "password",
        "port": 22,
        "skip_host_key_check": True,
    }
    assert web.secret_refs == {"password": "lab_password"}
    assert found["key"].secret_refs == {"ssh_key": "ssh_key_lab"}
    assert (found["win"].kind, found["win"].secret_refs) == ("windows", {})
    async with db.engine.begin() as conn:
        await conn.run_sync(back)
        row = await conn.scalar(text("SELECT connection FROM targets WHERE id = 'web'"))
    assert json.loads(row) == {**old["web"][1], "port": 22}
    await db.close()
