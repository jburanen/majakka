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

from majakka.core.db import (
    MIGRATIONS,
    ActivityRecord,
    AuditRecord,
    Base,
    Database,
    HostRecord,
    JobRecord,
    LayoutRecord,
)
from majakka.core.secrets import SecretVault, move_old_vault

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


def _back(conn: Connection, revision: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    config.attributes["connection"] = conn
    command.downgrade(config, revision)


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

    async with db.engine.begin() as conn:
        await conn.run_sync(_back, "0005")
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
        found = {t.id: t for t in (await s.scalars(select(HostRecord))).all()}
    web = found["web"]
    assert (web.os_type, web.address, web.ping, web.tags) == (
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
    assert (found["win"].os_type, found["win"].secret_refs) == ("windows", {})
    async with db.engine.begin() as conn:
        await conn.run_sync(_back, "0005")
        row = await conn.scalar(text("SELECT connection FROM targets WHERE id = 'web'"))
    assert json.loads(row) == {**old["web"][1], "port": 22}
    await db.close()


async def test_layouts_of_dashboards_and_pages_in_one_table(tmp_path: Path) -> None:
    """0015 and back."""
    db = _db(tmp_path)
    await db.init()
    jobs = {"panel": "_core/jobs", "width": 4, "height": 5}

    async def rows(conn: Any, table: str) -> list[Any]:
        return [tuple(r) for r in (await conn.execute(text(f"SELECT * FROM {table}"))).all()]

    async with db.engine.begin() as conn:
        await conn.run_sync(_back, "0014")
        await conn.execute(
            text("INSERT INTO dashboards VALUES ('local/a', :panels, '2026-01-01 00:00:00')"),
            {"panels": json.dumps([jobs])},
        )
        await conn.execute(
            text("INSERT INTO panel_orders VALUES ('local/a', 'apt', :panels)"),
            {"panels": json.dumps(["apt/pending", "apt/types"])},
        )
        for owner, panel in (
            *(("local/a", "apt/types"), ("local/a", "apt/host")),
            *(("local/b", "apt/pending"), ("local/b", "apt/types")),  # without an order
        ):
            await conn.execute(
                text("INSERT INTO panel_sizes VALUES (:owner, :panel, 6, 3)"),
                {"owner": owner, "panel": panel},
            )
        before = {t: sorted(await rows(conn, t)) for t in ("dashboards", "panel_sizes")}
    await db.init()
    async with db.session() as s:
        found = {(r.owner, r.page): r for r in (await s.scalars(select(LayoutRecord))).all()}
    size = {"width": 6, "height": 3}
    assert {k: r.panels for k, r in found.items()} == {
        ("local/a", "_dashboard"): [jobs],
        ("local/a", "apt"): [{"panel": "apt/pending"}, {"panel": "apt/types", **size}],
        ("local/a", "apt/hosts"): [{"panel": "apt/host", **size}],
        ("local/b", "apt"): [{"panel": "apt/types", **size}, {"panel": "apt/pending", **size}],
    }
    assert all(r.removed == [] for r in found.values())
    async with db.engine.begin() as conn:
        await conn.run_sync(_back, "0014")
        after = {t: sorted(await rows(conn, t)) for t in ("dashboards", "panel_sizes")}
    assert [r[0] for r in after["dashboards"]] == ["local/a"]
    assert json.loads(after["dashboards"][0][1]) == [jobs]
    assert after["panel_sizes"] == before["panel_sizes"]
    await db.close()


async def test_targets_become_hosts(tmp_path: Path) -> None:
    """0008: names, one tag per plugin, and the split of the audit log."""
    db = _db(tmp_path)
    await db.init()
    result = {"target_id": "web", "success": True}
    audit = [
        ("auth.login_failed", "mallory", {}, "failure"),
        ("target.created", "web", {}, "success"),
        ("job.submitted", "patch.check", {"job": "j1", "targets": ["web"]}, "success"),
        ("target.bootstrapped", "web", {"account": "majakka"}, "success"),
        ("panel.action", "demo/all/restart", {"params": []}, "failure"),
        ("panel.action", "_core/targets/refresh", {"params": []}, "success"),
    ]
    settings = {
        "plugin_tags": {"apt": ["LAB", "web"], "off": []},
        "audit_retention_days": 0,  # forever: the moved entries must not be purged
    }
    async with db.engine.begin() as conn:
        await conn.run_sync(_back, "0007")

        async def insert(table: str, **values: Any) -> None:
            names = ", ".join(f'"{n}"' for n in values)
            params = ", ".join(f":{n}" for n in values)
            data = {
                k: json.dumps(v) if isinstance(v, dict | list) else v for k, v in values.items()
            }
            await conn.execute(text(f"INSERT INTO {table} ({names}) VALUES ({params})"), data)

        now = "2026-01-01 00:00:00"
        for id_, tags in (("web", ["web"]), ("lab", ["lab"]), ("other", ["x"])):
            await insert(
                "targets",
                **{"id": id_, "name": id_, "kind": "linux", "address": "192.0.2.1", "ping": False},
                **{"tags": tags, "plugins": [], "settings": {}},
                secret_refs={"ssh_key": f"target.{id_}.ssh_key", "password": "target.docker"},
                **{"created_at": now, "updated_at": now},
            )
        await insert(
            "jobs",
            **{"id": "j1", "kind": "patch.apply", "status": "succeeded", "created_at": now},
            params={"targets": ["web"], "dry_run": True},
            results={"web": {"ok": True, "result": result}, "gone": {"ok": False, "error": "x"}},
        )
        panels = [{"panel": "_core/targets", "width": 4, "height": 5}]
        await insert("dashboards", owner="local/admin", panels=panels, updated_at=now)
        for action, subject, detail, outcome in audit:
            await insert(
                "audit",
                **{"at": now, "actor": "admin", "action": action, "subject": subject},
                **{"detail": detail, "outcome": outcome},
            )
        for key, value in settings.items():
            await insert("settings", key=key, value=json.dumps(value))
    await db.init()

    async with db.session() as s:
        hosts = {h.id: h for h in (await s.scalars(select(HostRecord))).all()}
        job = (await s.scalars(select(JobRecord))).one()
        panels = (await s.scalars(select(LayoutRecord))).one().panels
        changes = (await s.scalars(select(AuditRecord).order_by(AuditRecord.id))).all()
        activity = (await s.scalars(select(ActivityRecord).order_by(ActivityRecord.id))).all()
    assert hosts["web"].os_type == "linux"
    assert hosts["web"].secret_refs == {"ssh_key": "host.web.ssh_key", "password": "target.docker"}
    # "LAB" stays the plugin's tag. The host with the other one gets the plugin ticked.
    assert await db.get_setting("plugin_tag") == {"apt": "LAB", "off": ""}
    assert {h.id: h.plugins for h in hosts.values()} == {"web": ["apt"], "lab": [], "other": []}
    assert job.params == {"hosts": ["web"], "dry_run": True}
    assert job.results["web"]["result"] == {"host_id": "web", "success": True}
    assert [p["panel"] for p in panels] == ["_core/hosts"]
    assert [(a.action, a.outcome) for a in changes] == [
        ("auth.login", "failure"),
        ("host.add", "success"),
    ]
    assert [(a.action, a.host_id, a.job_id, a.outcome) for a in activity] == [
        ("job.start", None, "j1", "success"),
        ("host.create_account", "web", None, "success"),
        ("demo.restart", None, None, "failure"),
        ("inventory.refresh", None, None, "success"),
    ]
    assert activity[0].detail == {"hosts": ["web"]}
    assert await db.get_setting("activity_retention_days") == 0

    async with db.engine.begin() as conn:
        await conn.run_sync(_back, "0007")
        refs = await conn.scalar(text("SELECT secret_refs FROM targets WHERE id = 'web'"))
        assert json.loads(refs)["ssh_key"] == "target.web.ssh_key"
        assert await conn.scalar(text("SELECT count(*) FROM audit")) == len(audit)
    await db.close()


def test_the_vault_of_hosts_is_renamed(tmp_path: Path) -> None:
    key = b"k" * 32
    old = SecretVault(tmp_path / "target-vault", key)
    old.put("target.web01.example.lan.password", "swordfish")
    move_old_vault(tmp_path)
    move_old_vault(tmp_path)  # nothing left to do
    assert not (tmp_path / "target-vault").exists()
    value = SecretVault(tmp_path / "host-vault", key).get("host.web01.example.lan.password")
    assert value is not None and value.reveal() == "swordfish"
