"""Wires core services together. One Runtime per running process."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from majakka.config import Settings
from majakka.core.auth.service import AuthService
from majakka.core.db import Database
from majakka.core.events import EventBus
from majakka.core.inventory import InventoryService
from majakka.core.jobs import JobEngine
from majakka.core.plugins.base import PluginContext
from majakka.core.plugins.manager import PluginManager
from majakka.core.secrets import SecretStore, SecretVault, load_master_key
from majakka.core.transport import TransportFactory
from majakka.log import get_logger


@dataclass
class Runtime:
    settings: Settings
    db: Database
    events: EventBus
    secrets: SecretStore
    transports: TransportFactory
    plugins: PluginManager
    inventory: InventoryService
    jobs: JobEngine
    auth: AuthService
    master_key: bytes

    @classmethod
    def build(cls, settings: Settings) -> Runtime:
        db = Database(settings.database_url)
        events = EventBus()
        master_key = load_master_key(settings.secrets_dir, settings.data_dir)
        vault = SecretVault(settings.data_dir / "vault", master_key)
        # Plugins and transports see Docker/env secrets only; the vault (which
        # holds login-method credentials) is reserved for the auth service.
        secrets = SecretStore(settings.secrets_dir)
        auth_secrets = SecretStore(settings.secrets_dir, vault)
        known_hosts = str(settings.ssh_known_hosts) if settings.ssh_known_hosts.is_file() else None
        transports = TransportFactory(secrets, known_hosts)

        def context_factory(plugin_id: str, config: dict[str, Any]) -> PluginContext:
            return PluginContext(
                plugin_id=plugin_id,
                config=config,
                secrets=secrets,
                events=events,
                transports=transports,
                logger=get_logger(f"majakka.plugin.{plugin_id}"),
            )

        plugins = PluginManager(
            context_factory,
            plugin_config=settings.plugins.config,
            enabled=settings.plugins.enabled,
            disabled=settings.plugins.disabled,
            directory=settings.plugins.directory,
        )
        inventory = InventoryService(plugins)
        jobs = JobEngine(db, events, inventory, plugins, settings.max_concurrency)
        auth = AuthService(db, auth_secrets, settings.base_url, settings.session_hours)
        return cls(
            settings, db, events, secrets, transports, plugins, inventory, jobs, auth, master_key
        )

    async def start(self) -> None:
        await self.db.init()
        await self.auth.init()
        await self.plugins.load_all()
        await self.inventory.refresh()

    async def stop(self) -> None:
        await self.plugins.unload_all()
        await self.db.close()
