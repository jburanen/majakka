from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from majakka.config import PluginSettings, Settings
from majakka.main import create_app


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("MAJAKKA_CONFIG_FILE", str(tmp_path / "missing.yaml"))
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text(
        """
defaults:
  connection: {transport: ssh, username: tester}
targets:
  - id: t1
    name: t1.example.lan
    connection: {address: 192.0.2.1}
    tags: [apt]
""",
        encoding="utf-8",
    )
    return Settings(
        env="development",
        data_dir=tmp_path,
        secrets_dir=tmp_path / "secrets",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        ssh_known_hosts=tmp_path / "known_hosts",
        plugins=PluginSettings(
            directory=None,
            config={"static_inventory": {"path": str(inventory)}},
        ),
    )


@pytest.fixture
def client(settings: Settings) -> TestClient:
    with TestClient(create_app(settings)) as c:
        yield c  # type: ignore[misc]
