"""Data points that plugins report about hosts, and their sums in Host.facts."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from majakka.core.db import Database
from majakka.core.host_data import HostData
from majakka.core.impact import ItemBackups
from majakka.core.logbook import AuditLog
from majakka.core.models import Connection, Host
from majakka.core.plugins import DataPoint, PluginManifest

U, CRIT, LOW = DataPoint.UPDATES, DataPoint.SECURITY_CRITICAL, DataPoint.SECURITY_LOW
HOST = Host(id="h1", name="h1.example.lan", connection=Connection(address="192.0.2.1"))


def _service(db: Database, users: list[str]) -> HostData:
    declared = {"apt": [U, CRIT, LOW], "winupdate": [U, CRIT], "other": []}
    return HostData(db, AuditLog(db), lambda p: declared.get(p, []), lambda _: users)


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    found = Database(f"sqlite+aiosqlite:///{tmp_path / 'd.db'}")
    await found.init()
    return found


async def test_sums_of_the_plugins_that_use_a_host(db: Database) -> None:
    data = _service(db, ["apt", "winupdate"])
    await data.report("apt", HOST, {U: 5, CRIT: 1, LOW: 2})
    await data.report("winupdate", HOST, {U: 3, CRIT: 2})
    assert data.values(HOST) == {"updates": 8, "security.critical": 3, "security.low": 2}
    assert data.of_plugin("apt", [HOST]) == {U: (1, 5), CRIT: (1, 1), LOW: (1, 2)}
    # One that no longer uses the host does not count.
    assert _service(db, ["apt"]).values(HOST) == {}  # nothing loaded yet
    data._users = lambda _: ["apt"]
    assert data.values(HOST) == {"updates": 5, "security.critical": 1, "security.low": 2}
    # A report replaces the one before: what it leaves out is no longer known.
    await data.report("apt", HOST, {U: 4})
    assert data.values(HOST) == {"updates": 4}

    # Kept across a restart.
    await data.stop()
    again = _service(db, ["apt", "winupdate"])
    await again.load()
    assert again.values(HOST) == {"updates": 7, "security.critical": 2}
    await again.forget(HOST.id)
    assert again.values(HOST) == {}
    third = _service(db, ["apt", "winupdate"])
    await third.load()
    assert third.values(HOST) == {}


async def test_turned_off(db: Database) -> None:
    data = _service(db, ["apt", "winupdate"])
    await data.report("apt", HOST, {U: 5, CRIT: 1, LOW: 2})
    await data.report("winupdate", HOST, {U: 3, CRIT: 2})
    await data.save_used("apt", True, {U, LOW})
    assert data.used("apt") == (True, {U, LOW})
    assert data.values(HOST) == {"updates": 8, "security.critical": 2, "security.low": 2}
    await data.save_used("winupdate", False, {U, CRIT})
    assert data.used("winupdate") == (False, {U, CRIT})  # the choice of each stays
    assert data.values(HOST) == {"updates": 5, "security.low": 2}
    await data.stop()  # the reports are saved in the background
    again = _service(db, ["apt", "winupdate"])
    await again.load()
    assert again.used("winupdate") == (False, {U, CRIT})
    assert again.values(HOST) == {"updates": 5, "security.low": 2}
    await again.save_used("winupdate", True, {U, CRIT})
    assert again.values(HOST) == {"updates": 8, "security.critical": 2, "security.low": 2}


async def test_only_what_the_manifest_says(db: Database) -> None:
    data = _service(db, ["apt"])
    with pytest.raises(ValueError, match="enriches"):
        await data.report("winupdate", HOST, {LOW: 1})
    for wrong in (-1, 1.5, True):
        with pytest.raises(ValueError, match="whole number"):
            await data.report("apt", HOST, {U: wrong})  # type: ignore[dict-item]
    with pytest.raises(ValueError, match="uses_hosts"):
        PluginManifest(
            id="x_y",
            short_name="x",
            long_name="X",
            icon="<path d='M1 1h1'/>",
            capabilities=["networking"],
            version="1",
            author="A",
            homepage="https://example.com",
            enriches=[U],
        )


def test_on_the_settings_page(client: TestClient) -> None:
    page = client.get("/plugins/apt/settings").text
    assert "<h2>Actions Available</h2>" in page and "<h2>Data Enrichment</h2>" in page
    assert "<code>security.critical</code>" in page
    assert "This plugin adds no data to hosts." in client.get("/plugins/msft_dns/settings").text


async def test_backups_of_items_that_are_hosts(db: Database) -> None:
    node = Host(id="node", name="node", connection=Connection(address="192.0.2.9"))
    users = {"h1": ["restic"], "node": ["vms", "other"]}
    declared = {"vms": [DataPoint.BACKUPS], "restic": [DataPoint.BACKUPS]}
    data = HostData(db, AuditLog(db), lambda p: declared.get(p, []), lambda h: users[h.id])

    async def linked() -> list[ItemBackups]:
        return [ItemBackups("vms", node, "h1", 2), ItemBackups("other", node, "h1", 5)]

    data.linked_backups = linked
    await data.report("restic", HOST, {DataPoint.BACKUPS: 0})
    assert data.values(HOST) == {"backups": 0}
    await data.look()
    # Added to those of the plugins that use the host. "other" does not say that it reports them.
    assert data.values(HOST) == {"backups": 2} and data.values(node) == {}
    assert [(p, v) for _, p, v, _ in data.reports(HOST)] == [("restic", 0), ("vms", 2)]
    assert data.of_plugin("vms", [node]) == {DataPoint.BACKUPS: (1, 2)}
    users["node"] = []  # the plugin was disabled, or no longer uses the hypervisor
    assert data.values(HOST) == {"backups": 0}
    users["node"] = ["vms"]
    await data.forget("node")
    assert data.values(HOST) == {"backups": 0}
    await data.stop()
