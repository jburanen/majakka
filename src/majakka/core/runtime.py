"""Wires core services together. One Runtime per running process."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any
from urllib.parse import urlencode

from majakka.config import Settings
from majakka.core.access import AccessMonitor
from majakka.core.auth.models import Principal
from majakka.core.auth.service import AuthService
from majakka.core.bootstrap import BootstrapService
from majakka.core.dashboard import DashboardService
from majakka.core.db import Database
from majakka.core.direct_uploads import DirectUploads
from majakka.core.doc_site import DocSite
from majakka.core.domain_accounts import DomainAccounts
from majakka.core.events import EventBus, PluginEvents
from majakka.core.facts import known_facts
from majakka.core.host_data import HostData
from majakka.core.host_keys import HostKeyService, endpoint
from majakka.core.host_status import HostStatus, overall
from majakka.core.host_use import HostUse
from majakka.core.impact import ImpactService
from majakka.core.inventory import InventoryService
from majakka.core.job_retention import JobRetention
from majakka.core.jobs import JobEngine
from majakka.core.live import LiveUpdates
from majakka.core.logbook import ActivityLog, AuditLog, ExceptionLog, current_actor
from majakka.core.maintenance import Maintenance, MaintenanceWatch
from majakka.core.models import Event, Host
from majakka.core.my_icons import MyIcons
from majakka.core.notifications import Notifications
from majakka.core.organization import Organization
from majakka.core.os_releases import OsReleases
from majakka.core.ping import PingMonitor, PluginPings
from majakka.core.plugin_cache import DatabaseCache, DatabaseStore, purge
from majakka.core.plugin_icons import PluginIcons
from majakka.core.plugin_import import IMPORT_DIR, PluginImport
from majakka.core.plugin_options import PluginOptions
from majakka.core.plugin_refresh import PluginRefresh
from majakka.core.plugin_switch import PluginSwitch
from majakka.core.plugin_updates import PluginUpdates
from majakka.core.plugins.base import PluginContext
from majakka.core.plugins.data import DataPoint
from majakka.core.plugins.manager import PluginManager
from majakka.core.profiles import Profiles
from majakka.core.proxies import ProxyService
from majakka.core.reboot import Reboots
from majakka.core.refresh_after import RefreshAfter
from majakka.core.schedule import HostRefresh
from majakka.core.secrets import (
    HOST_VAULT,
    PLUGIN_VAULT,
    PluginSecrets,
    SecretStore,
    SecretVault,
    load_master_key,
    move_old_vault,
)
from majakka.core.syslog import SyslogExport
from majakka.core.system import SystemSettings
from majakka.core.tls import TLS_VAULT, TlsService
from majakka.core.toasts import ToastService
from majakka.core.transport import TransportFactory
from majakka.core.workflow_triggers import WorkflowTriggers
from majakka.core.workflows import WorkflowService
from majakka.log import get_logger


@dataclass
class Runtime:
    settings: Settings
    db: Database
    audit: AuditLog
    activity: ActivityLog
    exceptions: ExceptionLog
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
    access: AccessMonitor
    host_use: HostUse
    bootstrap: BootstrapService
    workflows: WorkflowService
    plugin_switch: PluginSwitch
    host_refresh: HostRefresh
    plugin_refresh: PluginRefresh
    domains: DomainAccounts
    plugin_options: PluginOptions
    plugin_icons: PluginIcons
    host_data: HostData
    jobs_kept: JobRetention
    my_icons: MyIcons
    profiles: Profiles
    organization: Organization
    notifications: Notifications
    live: LiveUpdates
    maintenance: Maintenance
    syslog: SyslogExport
    tls: TlsService
    impact: ImpactService
    os_releases: OsReleases
    docs: DocSite
    reboots: Reboots
    workflow_triggers: WorkflowTriggers
    maintenance_watch: MaintenanceWatch
    plugin_import: PluginImport
    refresh_after: RefreshAfter
    direct_uploads: DirectUploads
    plugin_updates: PluginUpdates

    def overall_status(self, host: Host, trusted: bool) -> HostStatus:
        """``trusted``: there is a trusted key for the host's address."""
        return overall(
            host,
            self.pings.status(host),
            self.access.status(host),
            self.access.sudo_status(host),
            self.access.host_key_status(host, trusted),
            self.host_data.values(host),
        )

    @classmethod
    def build(cls, settings: Settings) -> Runtime:
        db = Database(settings.database_url)
        audit = AuditLog(db)
        activity = ActivityLog(db, audit)
        exceptions = ExceptionLog(db, audit)
        events = EventBus()
        toasts = ToastService()
        live = LiveUpdates(events)
        toasts.on_change = live.toasts_changed
        master_key = load_master_key(settings.secrets_dir, settings.data_dir)
        vault = SecretVault(settings.data_dir / "vault", master_key)
        # Plugins and transports get the credentials of hosts. The vault with
        # those of login methods is reserved for the auth service.
        host_vault = SecretVault(settings.data_dir / HOST_VAULT, master_key)
        secrets = SecretStore(settings.secrets_dir, host_vault)
        auth_secrets = SecretStore(settings.secrets_dir, vault)
        host_keys = HostKeyService(db, audit, activity, settings.ssh_known_hosts)
        transports = TransportFactory(secrets, host_keys)
        plugin_vaults: dict[str, PluginSecrets] = {}

        def plugin_vault(plugin_id: str) -> PluginSecrets:
            """Each plugin's own secret settings. Nothing else reads that directory."""
            if plugin_id not in plugin_vaults:
                directory = settings.data_dir / PLUGIN_VAULT
                plugin_vaults[plugin_id] = PluginSecrets(directory, master_key, plugin_id)
            return plugin_vaults[plugin_id]

        async def record(
            plugin_id: str,
            action: str,
            host: Host | None = None,
            *,
            success: bool = True,
            by_user: bool = False,
            **detail: Any,
        ) -> None:
            m = plugins.plugins[plugin_id].instance.manifest
            if m.action(action) is None:
                raise ValueError(f"{action!r} is not in the plugin's actions")
            # Not the user of the request this may run in, unless the plugin says that it was
            # them: it may act by itself.
            actor = current_actor() if by_user else "system"
            await activity.record(
                m.log_name(action), host, actor=actor, success=success, detail=detail
            )

        async def record_exception(
            plugin_id: str,
            host: Host,
            issues: Sequence[str],
            *,
            accepted: bool = True,
            reason: str = "",
        ) -> None:
            m = plugins.plugins[plugin_id].instance.manifest
            for issue in issues:
                await exceptions.record(m.short_name, host, issue, accepted=accepted, reason=reason)
            if not issues:
                return
            who, what = current_actor(), "accepted" if accepted else "no longer accepts"
            number = "an issue" if len(issues) == 1 else f"{len(issues)} issues"
            body = "\n".join([*issues[:20], *([f"Reason: {reason}"] if reason else [])])
            await events.publish(
                Event(
                    type="exception.accepted" if accepted else "exception.withdrawn",
                    source="core",
                    host_id=host.id,
                    data={
                        "title": f"{m.long_name}: {who} {what} {number} on {host.name}",
                        "body": body,
                        "link": f"/logs?{urlencode({'log': 'exceptions', 'q': host.name})}",
                        "plugins": [plugin_id],
                        "by": who,
                    },
                )
            )

        async def save_secret(plugin_id: str, host: Host, name: str, value: str) -> Host:
            if host.os_type not in host_use.own_types(plugin_id):
                raise ValueError("a plugin can only save secrets on hosts with its own OS types")
            return await inventory.set_secret(host, name, value)

        plugin_pings = PluginPings()

        async def _enrich(plugin_id: str, host: Host, values: Mapping[DataPoint, int]) -> None:
            await host_data.report(plugin_id, host, values)  # made further on

        def context_factory(plugin_id: str, config: dict[str, Any]) -> PluginContext:
            return PluginContext(
                plugin_id=plugin_id,
                config=config,
                secrets=secrets,
                events=PluginEvents(events, plugin_id),
                transports=transports,
                logger=get_logger(f"majakka.plugin.{plugin_id}"),
                toast=partial(toasts.add, plugin_id),
                hosts=lambda: host_use.hosts_for(plugin_id),
                record=partial(record, plugin_id),
                record_exception=partial(record_exception, plugin_id),
                save_secret=partial(save_secret, plugin_id),
                # A function: the job engine does not exist yet here.
                start_job=lambda *args, **kwargs: jobs.start_action(plugin_id, *args, **kwargs),
                cache=DatabaseCache(db, plugin_id),
                store=DatabaseStore(db, plugin_id),
                settings=lambda: options.values(plugin_id),
                host_setting=lambda name: inventory.get(options.host_id(plugin_id, name)),
                # Bound to this plugin id: a plugin cannot name another one.
                save_settings=lambda values: options.update(plugin_id, values),
                secret=lambda name: options.secret(plugin_id, name),
                save_setting_secret=lambda name, value: options.save_secret(plugin_id, name, value),
                ping=plugin_pings.ping,
                enrich=partial(_enrich, plugin_id),
                current_user=current_actor,
                time_zone=lambda: system.time_zone,  # made further on
                may_reboot=lambda host: maintenance.may_reboot(host),
                impact=lambda host: impact.of(host),
                host_of=lambda item: impact.host_of(item),
                linked_host=lambda item: impact.linked_host(item),
                place_of=lambda place: impact.place_of(place),
            )

        plugins = PluginManager(
            context_factory,
            plugin_config=settings.plugins.config,
            enabled=settings.plugins.enabled,
            disabled=settings.plugins.disabled,
            directory=settings.plugins.directory,
            imported=settings.data_dir / IMPORT_DIR,
        )
        options = PluginOptions(db, audit, plugins, plugin_vault)
        inventory = InventoryService(plugins, db, audit, secrets)
        pings = PingMonitor(inventory, interval=lambda: system.ping_interval, events=events)
        host_use = HostUse(db, audit, plugins, inventory)
        impact = ImpactService(
            host_use.plugins_for, plugins.get, inventory.all, lambda: list(plugins.plugins)
        )
        access = AccessMonitor(db, inventory, transports, activity)
        host_data = HostData(
            db,
            audit,
            lambda plugin_id: (
                list(found.manifest.enriches) if (found := plugins.found.get(plugin_id)) else []
            ),
            host_use.plugins_for,
        )
        inventory.facts = partial(known_facts, access=access, pings=pings, data=host_data)
        inventory.on_deleted = host_data.forget
        host_data.linked_backups = impact.backups

        def hosts_changed() -> None:
            pings.check_soon()
            host_data.look_soon()

        inventory.on_change = hosts_changed
        transports.observe = access.observe
        inventory.on_login_change = access.forget
        inventory.on_password_change = access.password_changed
        host_keys.on_change = access.keys_changed

        async def forget_keys(old: Host) -> None:
            """Its key must be confirmed again if it is added again."""
            if old.connection.transport != "ssh":
                return
            at = endpoint(old)
            in_use = (endpoint(h) for h in inventory.all() if h.connection.transport == "ssh")
            if at not in in_use:
                await host_keys.forget(*at)

        inventory.on_moved = forget_keys
        maintenance = Maintenance(inventory.get, lambda: system.time_zone)
        jobs = JobEngine(
            db,
            events,
            inventory,
            plugins,
            host_use,
            activity,
            maintenance,
            impact,
            lambda host: reboots.reboot(host),  # made further on
            settings.max_concurrency,
        )
        jobs.on_busy_change = live.busy_changed

        def work_done(plugin_id: str) -> None:
            live.plugin_done(plugin_id)
            host_data.look_soon()

        jobs.on_work_done = work_done
        system = SystemSettings(db, audit, settings)
        host_refresh = HostRefresh(system, access)
        system.on_reschedule = host_refresh.rescheduled
        system.on_ping_change = pings.check_soon
        plugin_refresh = PluginRefresh(
            db, audit, plugins, host_use, inventory, jobs, system, impact.residents
        )
        host_refresh.after = plugin_refresh.with_hosts
        refresh_after = RefreshAfter(plugin_refresh, access, inventory)
        jobs.on_changed = refresh_after.changed
        domains = DomainAccounts(inventory, access, transports, secrets)
        bootstrap = BootstrapService(inventory, transports, host_keys, activity, access, domains)

        reboots = Reboots(transports, access, bootstrap)

        async def first_read(host: Host) -> None:
            await access.read_facts(host)  # first: plugins get these with the host
            await plugin_refresh.read_now(host)

        bootstrap.on_created = first_read
        auth = AuthService(db, auth_secrets, audit, settings.base_url, system)
        profiles = Profiles(db, audit)
        organization = Organization(db, audit, lambda: auth.base_url)
        notifications = Notifications(
            db, events, plugins, audit, organization, lambda: auth.base_url
        )
        audit.observers.append(notifications.audited)

        async def signed_in(principal: Principal) -> None:
            await profiles.learn(principal)
            await notifications.signed_in(principal)

        auth.on_login = signed_in
        jobs_kept = JobRetention(db, audit)
        workflows = WorkflowService(db, audit, plugins, inventory, host_use)
        workflows.events = lambda: {
            e.spec.type: e.spec.label for e in notifications.catalog() if not e.spec.admin_only
        }
        workflow_triggers = WorkflowTriggers(
            workflows,
            jobs,
            events,
            lambda: system.time_zone,
            inventory.get,
            host_use.plugins_for,
        )
        switch = PluginSwitch(db, audit, plugins, inventory, jobs, settings.plugins)
        imports = PluginImport(
            settings.data_dir / IMPORT_DIR, db, audit, plugins, switch, options, inventory, jobs
        )
        return cls(
            settings,
            db,
            audit,
            activity,
            exceptions,
            events,
            secrets,
            transports,
            plugins,
            inventory,
            host_keys,
            jobs,
            auth,
            DashboardService(db, plugins, inventory, audit, activity, host_use, jobs_kept),
            toasts,
            ProxyService(db, audit),
            system,
            master_key,
            pings,
            access,
            host_use,
            bootstrap,
            workflows,
            switch,
            host_refresh,
            plugin_refresh,
            domains,
            options,
            PluginIcons(db, audit, plugins),
            host_data,
            jobs_kept,
            MyIcons(db, audit),
            profiles,
            organization,
            notifications,
            live,
            maintenance,
            SyslogExport(db, audit, activity, exceptions),
            TlsService(
                db, audit, SecretVault(settings.data_dir / TLS_VAULT, master_key, "tls"), settings
            ),
            impact,
            OsReleases(
                db, lambda: [access.os(h) for h in inventory.all()], lambda: system.os_releases
            ),
            DocSite(),
            reboots,
            workflow_triggers,
            MaintenanceWatch(inventory.all, lambda: system.time_zone, events),
            imports,
            refresh_after,
            DirectUploads(plugins, options, activity),
            PluginUpdates(imports, plugins, lambda: system.plugin_updates),
        )

    async def start(self) -> None:
        await self.db.init()
        move_old_vault(self.settings.data_dir)
        await self.system.load()
        await self.syslog.load()
        self.syslog.start()
        await self.proxies.load()
        await self.tls.load()
        await self.auth.init()
        await self.organization.load()
        await self.notifications.load()
        await self.host_use.load()
        await self.plugin_refresh.load()
        await self.plugin_options.load()
        await self.my_icons.load()  # before the icons of plugins, which may be some of them
        self.my_icons.users = [self.plugin_icons.forget, self.dashboard.forget_icon]
        await self.plugin_icons.load()
        await purge(self.db)
        await self.jobs.fail_interrupted()
        await self.plugin_import.load()  # first: it undoes an import that was interrupted
        await self.plugin_switch.load()
        await self.plugins.load_all()
        await self.access.load()
        await self.host_data.load()
        await self.os_releases.load()
        await self.inventory.refresh()
        self.host_data.start()
        self.audit.start()
        self.activity.start()
        self.exceptions.start()
        self.jobs_kept.start()
        self.pings.start()
        self.host_refresh.start()
        self.plugin_refresh.start()
        await self.workflow_triggers.start()
        self.maintenance_watch.start()  # after those that it starts
        self.tls.start()
        self.os_releases.start()
        self.plugin_updates.start()

    async def stop(self) -> None:
        self.live.close()
        await self.plugin_updates.stop()
        await self.os_releases.stop()
        await self.tls.stop()
        await self.maintenance_watch.stop()
        await self.workflow_triggers.stop()
        await self.refresh_after.stop()
        await self.plugin_refresh.stop()
        await self.host_refresh.stop()
        await self.pings.stop()
        await self.activity.stop()
        await self.exceptions.stop()
        await self.jobs_kept.stop()
        await self.audit.stop()
        await self.notifications.stop()
        await self.plugins.unload_all()
        await self.access.stop()
        await self.host_data.stop()
        await self.syslog.stop()  # late: what the others log on their way out is sent too
        await self.db.close()
