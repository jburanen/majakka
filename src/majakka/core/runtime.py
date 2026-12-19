"""Wires core services together. One Runtime per running process."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any

from majakka.config import Settings
from majakka.core.audit import AuditLog
from majakka.core.auth.service import AuthService
from majakka.core.bootstrap import BootstrapService
from majakka.core.dashboard import DashboardService
from majakka.core.db import Database
from majakka.core.events import EventBus
from majakka.core.host_keys import HostKeyService
from majakka.core.inventory import InventoryService
from majakka.core.jobs import JobEngine
from majakka.core.ping import PingMonitor
from majakka.core.plugins.base import PluginContext
from majakka.core.plugins.manager import PluginManager
from majakka.core.proxies import ProxyService
from majakka.core.secrets import SecretStore, SecretVault, load_master_key
from majakka.core.system import SystemSettings
from majakka.core.target_use import TargetUse
from majakka.core.toasts import ToastService
from majakka.core.transport import TransportFactory
from majakka.log import get_logger


@dataclass
class Runtime:
    settings: Settings
    db: Database
    audit: AuditLog
    events: EventBus
    secrets: SecretStore
    transports: TransportFactory
    plugins: PluginManager
    inventory: InventoryService
    host_keys: HostKeyService
    jobs: JobEngine
    auth: AuthService
    dashboard: DashboardService
    toasts: ToastService
    proxies: ProxyService
    system: SystemSettings
    master_key: bytes
    pings: PingMonitor
    target_use: TargetUse
    bootstrap: BootstrapService

    @classmethod
    def build(cls, settings: Settings) -> Runtime:
        db = Database(settings.database_url)
        audit = AuditLog(db)
        events = EventBus()
        toasts = ToastService()
        master_key = load_master_key(settings.secrets_dir, settings.data_dir)
        vault = SecretVault(settings.data_dir / "vault", master_key)
        # Plugins and transports get the credentials of targets. The vault with
        # those of login methods is reserved for the auth service.
        target_vault = SecretVault(settings.data_dir / "target-vault", master_key)
        secrets = SecretStore(settings.secrets_dir, target_vault)
        auth_secrets = SecretStore(settings.secrets_dir, vault)
        host_keys = HostKeyService(db, audit, settings.ssh_known_hosts)
        transports = TransportFactory(secrets, host_keys)

        def context_factory(plugin_id: str, config: dict[str, Any]) -> PluginContext:
            return PluginContext(
                plugin_id=plugin_id,
                config=config,
                secrets=secrets,
                events=events,
                transports=transports,
                logger=get_logger(f"majakka.plugin.{plugin_id}"),
                toast=partial(toasts.add, plugin_id),
                targets=lambda: target_use.targets_for(plugin_id),
            )

        plugins = PluginManager(
            context_factory,
            plugin_config=settings.plugins.config,
            enabled=settings.plugins.enabled,
            disabled=settings.plugins.disabled,
            directory=settings.plugins.directory,
        )
        inventory = InventoryService(plugins, db, audit, secrets)
        pings = PingMonitor(inventory)
        target_use = TargetUse(db, audit, plugins, inventory)
        inventory.on_change = pings.check_soon
        jobs = JobEngine(
            db, events, inventory, plugins, target_use, audit, settings.max_concurrency
        )
        system = SystemSettings(db, audit, settings)
        auth = AuthService(db, auth_secrets, audit, settings.base_url, system)
        return cls(
            settings,
            db,
            audit,
            events,
            secrets,
            transports,
            plugins,
            inventory,
            host_keys,
            jobs,
            auth,
            DashboardService(db, plugins, inventory, audit),
            toasts,
            ProxyService(db, audit),
            system,
            master_key,
            pings,
            target_use,
            BootstrapService(inventory, transports, host_keys, audit),
        )

    async def start(self) -> None:
        await self.db.init()
        await self.system.load()
        await self.proxies.load()
        await self.auth.init()
        await self.target_use.load()
        await self.plugins.load_all()
        await self.inventory.refresh()
        self.audit.start()
        self.pings.start()

    async def stop(self) -> None:
        await self.pings.stop()
        await self.audit.stop()
        await self.plugins.unload_all()
        await self.db.close()
