"""Plugin base class and manifest.

A plugin is a Python class subclassing :class:`Plugin`, registered through the
``majakka.plugins`` entry-point group (or dropped into the plugins directory).
It declares a :class:`PluginManifest` and implements one or more capability
interfaces from :mod:`majakka.core.plugins.capabilities`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from pydantic import BaseModel, Field, field_validator, model_validator

from majakka.core.models import Host, ToastLevel
from majakka.core.plugins.actions import ActionSpec, ListSpec, Suggestion
from majakka.core.plugins.cache import MemoryCache, PluginCache, PluginStore
from majakka.core.plugins.capabilities import Capability
from majakka.core.plugins.certificates import CertificateSource
from majakka.core.plugins.console import Console, NativeConsole
from majakka.core.plugins.data import DataPoint, Enricher, _no_data
from majakka.core.plugins.drawers import DrawerContent, DrawerSpec
from majakka.core.plugins.fields import FieldType, InputField, check_fields
from majakka.core.plugins.icons import Icon
from majakka.core.plugins.linked import (
    Impact,
    LinkedHost,
    LinkedInterface,
    LinkedItem,
    Place,
    Placed,
    _no_host,
    _no_impact,
    _no_linked_host,
    _no_place,
)
from majakka.core.plugins.notify import EventSpec, NotifierSpec
from majakka.core.plugins.os_types import OSTypeSpec
from majakka.core.plugins.panels import (
    ActionResult,
    PageSpec,
    PanelContent,
    PanelSpec,
    UploadedFile,
    WidgetLink,
    WidgetSpec,
    WidgetValue,
)
from majakka.core.plugins.ping import PingReply
from majakka.core.plugins.uploads import DirectUpload, UploadProblem, UploadTicket
from majakka.core.schedule import check_cron

if TYPE_CHECKING:
    from fastapi import APIRouter

    from majakka.core.events import EventBus
    from majakka.core.secrets import SecretStore, SecretValue
    from majakka.core.transport import TransportFactory

# Bump the major number on any breaking change to the plugin-facing API
# (this package except manager.py, core/models.py, and PluginContext),
# and the minor number when something is added.
PLUGIN_API_VERSION = "9.18"
_WEB = r"^https?://[^\s/]+(/\S*)?$"


class PluginTier(StrEnum):
    """Core plugins ship with Majakka: they can be disabled, but not removed.
    Modular plugins are optional. Those from elsewhere are always modular."""

    CORE = "core"
    MODULAR = "modular"


class RefreshSpec(BaseModel):
    """How core keeps the plugin's data up to date: it runs this action as a job, on the hosts of
    the plugin if it uses any, so the action should only read."""

    # The short name of an action that needs no inputs. It has uses_hosts if the plugin does. One
    # that uses no hosts reads what it is connected to (since plugin API 8.11).
    action: str
    # Until the user sets another: "" runs along with the regular refresh of the hosts, and
    # a crontab expression, such as "0 */6 * * *", on its own.
    schedule: str = ""

    @field_validator("schedule")
    @classmethod
    def _valid(cls, value: str) -> str:
        return check_cron(value) if value.strip() else ""


class PluginManifest(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    # For the logs, and the sidebar if the long name does not fit. Lower case letters and hyphens.
    short_name: str = Field(pattern=r"^[a-z]+(-[a-z]+)*$", max_length=24)
    long_name: str = Field(min_length=1, max_length=80)  # everywhere else; may be the same
    # SVG shapes on a 24x24 grid, see icons.py. Stands for the plugin where space is short.
    icon: Icon
    version: str
    description: str = ""
    # What the plugin is for (since 8.0): at least one, see capabilities.py.
    capabilities: list[Capability] = Field(min_length=1)
    tier: PluginTier = PluginTier.MODULAR
    # Major.minor of PLUGIN_API_VERSION this plugin was written against.
    api_version: str = PLUGIN_API_VERSION
    # Who made it, as the Plugins page shows it.
    author: str = Field(min_length=1, max_length=80)
    # What it works with, for users who want to know more: the website of the tool, its repository
    # or its documentation. Not that of the plugin itself. Required since 9.0.
    homepage: str = Field(pattern=_WEB, max_length=500)
    # Where the source and its README are, for the link on the Plugins page.
    source_url: str | None = Field(default=None, pattern=_WEB)
    # Other plugin ids that must be loaded first.
    requires: list[str] = Field(default_factory=list)
    # Pydantic model describing the plugin's config block (optional).
    config_schema: dict[str, Any] | None = None
    # Settings of the whole plugin, on its settings page. It reads them with ctx.settings(), and
    # the secrets among them, such as an API key, with ctx.secret(). Those are kept encrypted, and
    # only this plugin can read them. They cannot be SSH keys.
    settings: list[InputField] = Field(default_factory=list)
    # What each group of settings is for, by its title (since 7.23): shown below the title.
    group_help: dict[str, str] = Field(default_factory=dict)
    # Dashboard panels this plugin offers; leave empty for none.
    panels: list[PanelSpec] = Field(default_factory=list)
    # Numbers for the title bar of pages, see WidgetSpec; leave empty for none.
    widgets: list[WidgetSpec] = Field(default_factory=list)
    # More pages of the plugin, next to the one in the sidebar and those of its hosts.
    pages: list[PageSpec] = Field(default_factory=list)
    # Forms that slide in over a page, to add or edit one thing (since 9.1). See DrawerSpec.
    drawers: list[DrawerSpec] = Field(default_factory=list)
    # Everything the plugin can do, also what its panel buttons do.
    actions: list[ActionSpec] = Field(default_factory=list)
    # The short name of the action that opening a console is in the activity log, if the plugin has
    # consoles: see Plugin.open_console() (since 9.14).
    console_action: str | None = None
    # Lists that variables of workflows can take their choices from (since 9.9). See ListSpec.
    lists: list[ListSpec] = Field(default_factory=list)
    # True: the plugin gets an entry in the sidebar, for a page with its panels.
    sidebar: bool = False
    # Whether users can customize that page, and those of its hosts, as they can always do with
    # their dashboard: move, resize, remove and add panels.
    customizable: bool = True
    # OS types this plugin adds, next to Linux and Windows. With uses_hosts, the plugin uses
    # every host that has one of these.
    os_types: list[OSTypeSpec] = Field(default_factory=list)
    # True: the plugin works with hosts, so users can choose it on a host or set the
    # tag that claims hosts for it. Required for patch providers and health checkers.
    uses_hosts: bool = False
    # Set it to read the hosts again regularly. Users can change when, on the settings page.
    refresh: RefreshSpec | None = None
    # The data points that the plugin reports about hosts with ctx.enrich, see data.py.
    enriches: list[DataPoint] = Field(default_factory=list)
    # The tag that claims hosts for this plugin, until the user sets another.
    default_tag: str | None = Field(default=None, pattern=r"^[^,\s]{1,64}$")
    # The events that the plugin publishes and users can be notified of (since 7.25). Their
    # types start with the short name and a dot, as "apt.updates".
    events: list[EventSpec] = Field(default_factory=list)
    # For a plugin that delivers notifications, implementing Notifier (since 7.25).
    notifier: NotifierSpec | None = None

    @model_validator(mode="after")
    def _consistent(self) -> PluginManifest:
        if self.author.strip().casefold() in ("", "core"):
            raise ValueError("author needs a name, and 'core' is for plugins of Majakka itself")
        if len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError("capabilities: name each one once")
        check_fields(self.settings, settings=True)
        if any(f.type is FieldType.SSH_KEY for f in self.settings):
            raise ValueError("settings cannot be SSH keys: use the credentials of the host")
        if any(f.when for f in self.settings):
            raise ValueError("settings cannot use 'when'")
        if sum(f.browser_address for f in self.settings) > 1:
            raise ValueError("a plugin has one setting with browser_address")
        groups = {f.group or f.category or "General" for f in self.settings}
        if unknown := set(self.group_help) - groups:
            raise ValueError(f"group_help has groups that no setting is in: {sorted(unknown)}")
        if any(len(text) > 300 for text in self.group_help.values()):
            raise ValueError("group_help: at most 300 characters for each group")
        if len({p.id for p in self.panels}) != len(self.panels):
            raise ValueError("panel ids must be unique within a plugin")
        if len({w.id for w in self.widgets}) != len(self.widgets):
            raise ValueError("widget ids must be unique within a plugin")
        if len({x.id for x in self.lists}) != len(self.lists):
            raise ValueError("list ids must be unique within a plugin")
        pages = {p.id for p in self.pages}
        if any(w.page and w.page not in pages for w in self.widgets):
            raise ValueError("a widget's page must be one of the plugin's pages")
        if len({k.id for k in self.os_types}) != len(self.os_types):
            raise ValueError("OS type ids must be unique within a plugin")
        if set(self.enriches) - {DataPoint.BACKUPS} and not self.uses_hosts:
            raise ValueError("enriches needs uses_hosts, except for the backups of other_items()")
        # Not checked for DataPoint.BACKUPS: plugins from before 8.7 may declare all data points.
        if Capability.BACKUP not in self.capabilities and any(a.backs_up for a in self.actions):
            raise ValueError("actions with backs_up need the capability backup")
        if self.default_tag and not self.uses_hosts:
            raise ValueError("default_tag needs uses_hosts")
        actions = {a.short_name for a in self.actions}
        if len(actions) != len(self.actions):
            raise ValueError("action short names must be unique within a plugin")
        if any(a.uses_hosts for a in self.actions) and not self.uses_hosts:
            raise ValueError("actions with uses_hosts need uses_hosts on the plugin too")
        if self.refresh:
            spec = self.action(self.refresh.action)
            if spec is None or spec.uses_hosts != self.uses_hosts:
                raise ValueError("refresh needs an action, with uses_hosts if the plugin has it")
            if any(f.required and f.default is None for f in spec.inputs):
                raise ValueError("the action for refresh cannot have inputs that are required")
        if self.console_action is not None:
            if self.console_action not in actions:
                raise ValueError("console_action must be one of the plugin's actions")
            if not self.uses_hosts:
                raise ValueError("consoles are on hosts: they need uses_hosts")
        undeclared = {a for p in self.panels for a in p.actions} - actions
        if undeclared:
            raise ValueError(f"panel actions missing from actions: {sorted(undeclared)}")
        if undeclared := {a for d in self.drawers for a in d.actions} - actions:
            raise ValueError(f"drawer actions missing from actions: {sorted(undeclared)}")
        if len({d.id for d in self.drawers}) != len(self.drawers):
            raise ValueError("drawer ids must be unique within a plugin")
        if any(d.page and d.page not in pages for d in self.drawers):
            raise ValueError("a drawer's page must be one of the plugin's pages")
        if settings := [d for d in self.drawers if d.host_settings]:
            if len(settings) > 1:
                raise ValueError("a plugin has one drawer with host_settings")
            if not self.uses_hosts:
                raise ValueError("a drawer with host_settings needs uses_hosts")
        if self.drawers and not self.sidebar:
            raise ValueError("drawers need sidebar")
        if not self.sidebar and any(not p.dashboard for p in self.panels):
            raise ValueError("panels that are not for the dashboard need sidebar")
        pages = {p.id for p in self.pages}
        if len(pages) != len(self.pages):
            raise ValueError("page ids must be unique within a plugin")
        if pages != {p.page for p in self.panels if p.page}:
            raise ValueError("every page needs a panel, and every PanelSpec.page must be in pages")
        if pages and not self.sidebar:
            raise ValueError("pages need sidebar")
        if self.sidebar and all(p.per_host or p.page for p in self.panels):
            raise ValueError("sidebar needs panels: they are what its page shows")
        if any(w.host_link for w in self.widgets) and not any(
            p.per_host and not p.in_details for p in self.panels
        ):
            raise ValueError("widgets with host_link need a panel with per_host")
        if any(p.per_host for p in self.panels) and not (self.sidebar and self.uses_hosts):
            raise ValueError("panels with per_host need sidebar and uses_hosts")
        types = [e.type for e in self.events]
        if len(set(types)) != len(types):
            raise ValueError("event types must be unique within a plugin")
        if wrong := [t for t in types if t.partition(".")[0] != self.short_name]:
            raise ValueError(f"event types must start with the short name and a dot: {wrong}")
        return self

    def action(self, short_name: str) -> ActionSpec | None:
        return next((a for a in self.actions if a.short_name == short_name), None)

    def log_name(self, action: str) -> str:
        """The name of an action in the logs, such as "apt.check"."""
        return f"{self.short_name}.{action}"


class ActivityRecorder(Protocol):
    async def __call__(
        self,
        action: str,
        host: Host | None = None,
        *,
        success: bool = True,
        by_user: bool = False,
        **detail: Any,
    ) -> None: ...


async def _no_record(
    action: str,
    host: Host | None = None,
    *,
    success: bool = True,
    by_user: bool = False,
    **detail: Any,
) -> None:
    """Used where there is no activity log, such as in a plugin's own tests."""


class ExceptionRecorder(Protocol):
    async def __call__(
        self, host: Host, issues: Sequence[str], *, accepted: bool = True, reason: str = ""
    ) -> None: ...


async def _no_exceptions(
    host: Host, issues: Sequence[str], *, accepted: bool = True, reason: str = ""
) -> None:
    """The same, for the exception log."""


class ToastSender(Protocol):
    def __call__(
        self, message: str, *, level: ToastLevel = ToastLevel.INFO, persistent: bool = False
    ) -> object: ...


class JobStarter(Protocol):
    async def __call__(
        self,
        action: str,
        hosts: Iterable[Host] = (),
        inputs: dict[str, Any] | None = None,
    ) -> str: ...


async def _no_jobs(
    action: str, hosts: Iterable[Host] = (), inputs: dict[str, Any] | None = None
) -> str:
    """Used where there is no job engine, such as in a plugin's own tests."""
    raise RuntimeError("there is no job engine here")


class SecretSaver(Protocol):
    async def __call__(self, host: Host, name: str, value: str) -> Host: ...


async def _no_vault(host: Host, name: str, value: str) -> Host:
    """Used where there is no vault, such as in a plugin's own tests."""
    raise RuntimeError("there is no vault here")


class Pinger(Protocol):
    async def __call__(self, address: str) -> PingReply: ...


async def _no_ping(address: str) -> PingReply:
    """Used where there is no network, such as in a plugin's own tests."""
    return PingReply(ok=None, message="There is no ping here")


def _no_host_setting(name: str) -> Host | None:
    """Used where there are no hosts, such as in a plugin's own tests."""
    return None


def _no_secret(name: str) -> SecretValue | None:
    """Used where there is no vault, such as in a plugin's own tests."""
    return None


class SettingSecretSaver(Protocol):
    async def __call__(self, name: str, value: str) -> None: ...


async def _no_setting_vault(name: str, value: str) -> None:
    """Used where there is no vault, such as in a plugin's own tests."""
    raise RuntimeError("there is no vault here")


class SettingsSaver(Protocol):
    async def __call__(self, values: dict[str, Any]) -> None: ...


async def _no_settings(values: dict[str, Any]) -> None:
    """Used where there are no settings, such as in a plugin's own tests."""
    raise RuntimeError("there are no settings here")


def _no_toast(
    message: str, *, level: ToastLevel = ToastLevel.INFO, persistent: bool = False
) -> None:
    """Used where there is no web UI, such as in a plugin's own tests."""


@dataclass(slots=True)
class PluginContext:
    """Services core hands to each plugin. This is the plugin's whole view of
    the platform: plugins must not import core internals directly."""

    plugin_id: str
    config: dict[str, Any]
    secrets: SecretStore
    events: EventBus
    transports: TransportFactory
    logger: Any
    # Show a short message to every signed-in user who can see this plugin.
    toast: ToastSender = _no_toast
    # The hosts this plugin is to use now. Still empty during setup().
    hosts: Callable[[], list[Host]] = list
    # Add an action the plugin started by itself to the activity log. Core already
    # records jobs, workflow steps and panel buttons. ``by_user`` (since plugin API 8.9): the
    # signed-in user of the request did it, such as with a button, and not the plugin by itself.
    record: ActivityRecorder = _no_record
    # Since plugin API 8.9. Someone accepted issues that the plugin found on the host, which it
    # then no longer reports, or (``accepted=False``) stopped accepting them. Each goes in the
    # exception log, in words, with who did it, and users can be notified. The plugin itself keeps
    # which ones they are, in ``store``.
    record_exception: ExceptionRecorder = _no_exceptions
    # Run one of the plugin's own actions as a job, and return the id of the job. Core
    # calls run_action() for each host, and keeps the results and output.
    start_job: JobStarter = _no_jobs
    # Save a secret that the plugin made on a host, such as an API token, encrypted. ``name`` is
    # that of a secret field that is not required, in one of the plugin's own OS types. Returns
    # the host with the new entry in secret_refs. Raises ValueError if it cannot be saved.
    save_secret: SecretSaver = _no_vault
    # Keeps data across restarts that the plugin can read again. See cache.py.
    cache: PluginCache = field(default_factory=MemoryCache)
    # Keeps the little that cannot be read again, such as what users chose on the pages of the
    # plugin. See cache.py too.
    store: PluginStore = field(default_factory=MemoryCache)
    # The values of PluginManifest.settings now, by name. One without a value or default is
    # left out. Users can change them at any time: do not keep them.
    settings: Callable[[], dict[str, Any]] = dict
    # The host that a setting of the type HOST names now, or None if none is chosen or it no longer
    # exists. An administrator chose it, so the plugin may connect to it. Raises ValueError for a
    # name that is not one of these settings. Since plugin API 8.11.
    host_setting: Callable[[str], Host | None] = _no_host_setting
    # Change some of those settings, such as from a form on a page of the plugin, and leave the
    # others. Not the secrets. Raises ValueError with a message for the user.
    save_settings: SettingsSaver = _no_settings
    # A secret setting of this plugin, or None if it has none. Raises ValueError for a name that
    # is not one of its secret settings. Only this plugin can read them.
    secret: Callable[[str], SecretValue | None] = _no_secret
    # Save a secret setting of this plugin, such as from a Form with a SECRET field. Raises
    # ValueError with a message for the user, which never repeats the value.
    save_setting_secret: SettingSecretSaver = _no_setting_vault
    # Whether an address or name answers to ping, tried a few times: that takes up to about ten
    # seconds. Many at once are fine, core limits them.
    ping: Pinger = _no_ping
    # Report the data points in the manifest's enriches for a host: all of them each time, as
    # those left out are no longer known. Raises ValueError for one that is not there.
    enrich: Enricher = _no_data
    # The time zone of Majakka, from its settings, such as "Europe/Helsinki": read crontab
    # expressions in it, with next_run(cron, ctx.time_zone(), after).
    time_zone: Callable[[], str] = lambda: "UTC"
    # Whether the host may be restarted now, by its maintenance window: ask right before
    # restarting it, as the window can close while a job runs. Since plugin API 8.1.
    may_reboot: Callable[[Host], bool] = lambda host: True
    # What else stops when the host restarts, as far as the plugins that use it know: to say so
    # before or after a restart. See linked.py. Since plugin API 8.4.
    impact: Callable[[Host], Awaitable[Impact]] = _no_impact
    # The name of the host in Majakka that an item is itself, by its addresses and names, also in
    # DNS, or "" if there is none. See linked.py. Since plugin API 8.6.
    host_of: Callable[[LinkedItem], Awaitable[str]] = _no_host
    # The same with its id, such as for Button.reboot, or None. Since plugin API 9.6.
    linked_host: Callable[[LinkedItem], Awaitable[LinkedHost | None]] = _no_linked_host
    # The host, and the item on it, such as a container, that something runs in, or None if that is
    # not certain. For what the plugin gives as LinkedItem.at. Since plugin API 9.12.
    place_of: Callable[[Place], Awaitable[Placed | None]] = _no_place
    # The username of who asked for what runs now: who pressed the button or Save, or started the
    # job or workflow. "system" if no user did, such as for a schedule, an event or setup(). Only
    # to name them in the logs of other systems: never decide by it what someone may do. Since
    # plugin API 9.17.
    current_user: Callable[[], str] = lambda: "system"


class Plugin:
    """Base class for all plugins.

    Subclasses set ``manifest`` and implement any capability protocols. All
    lifecycle hooks are optional.
    """

    manifest: ClassVar[PluginManifest]

    def __init__(self, ctx: PluginContext) -> None:
        self.ctx = ctx

    async def setup(self) -> None:
        """Called once after load. Validate config, open clients, subscribe to events."""

    async def teardown(self) -> None:
        """Called on shutdown. Close connections, flush state."""

    def router(self) -> APIRouter | None:
        """Optional FastAPI router, mounted at ``/api/plugins/<id>``."""
        return None

    async def panel(self, panel_id: str) -> PanelContent:
        """Content of one of the dashboard panels declared in the manifest.

        Called each time a user's dashboard loads the panel, so return quickly:
        show data the plugin already has rather than contacting hosts.
        """
        raise NotImplementedError

    async def widget_value(self, widget_id: str) -> WidgetValue:
        """The number of one of the widgets declared in the manifest. Called when a page with it
        loads, and every WidgetSpec.refresh_seconds: return quickly, from what the plugin has."""
        raise NotImplementedError

    async def widget_view(self, widget_id: str, view: dict[str, str]) -> WidgetValue:
        """Like widget_value(), for a widget with WidgetSpec.page: implement this one instead.
        ``view`` is what follows "?" in the address of the page, such as which project it is
        about. It comes from the browser: check it. Since plugin API 7.22."""
        return await self.widget_value(widget_id)

    async def host_link(self, widget_id: str, host_id: str) -> WidgetLink:
        """Where a widget with WidgetSpec.host_link goes on the page of this host. Called each time
        the page loads: return quickly, from what the plugin has. Since plugin API 8.9."""
        raise NotImplementedError

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        """Like panel(), for panels with ``Filters``: implement this one instead.

        ``view`` has the values of the filters by name, as text. It is empty at first,
        and comes from the browser: check it.
        """
        return await self.panel(panel_id)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """An operator or administrator pressed a button in a panel.

        ``action`` is one the panel declared. ``params`` comes from the
        browser: check it. Start long work in the background and return.
        """
        raise NotImplementedError

    async def panel_upload(
        self, panel_id: str, action: str, params: dict[str, str], files: Sequence[UploadedFile]
    ) -> ActionResult:
        """Like panel_action(), for a Form with a FILES field, if the user chose files. Everything
        comes from the browser, also the names of the files: check it. It has five minutes. Since
        plugin API 8.12."""
        raise NotImplementedError

    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        """What is in one of the drawers of the manifest. ``view`` says what it is about, from the
        browser: check it. Raise ValueError with a message for the user if there is no such thing.
        Return quickly, from what the plugin has. Since plugin API 9.1."""
        raise NotImplementedError

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """Like panel_action(), for a button in a drawer. If the result is not ok, the drawer stays
        open and shows its message, and ``errors`` at the fields. Otherwise it closes, and the
        panels of the plugin load again. Since plugin API 9.1."""
        raise NotImplementedError

    async def drawer_upload(
        self, drawer_id: str, action: str, params: dict[str, str], files: Sequence[UploadedFile]
    ) -> ActionResult:
        """Like drawer_action(), for a drawer with a FILES field, if the user chose files. As for
        panel_upload(), check everything. Since plugin API 9.1."""
        raise NotImplementedError

    async def upload_ticket(self, upload: DirectUpload) -> UploadTicket:
        """For a FILES field with ``direct``: where the browser sends this one file, and the ticket
        for it, which the plugin got from its server. Called for each file, after core checked that
        the user may use the panel or drawer. Check ``upload.place`` and ``upload.action`` too.
        Raise ValueError with a message for the user to refuse the file. Since plugin API 9.18."""
        raise NotImplementedError

    async def upload_done(self, upload: DirectUpload) -> ActionResult:
        """The browser says that the server took the file. That is only what it says: ask the
        server whether the file is there and complete. What follows is as for panel_action() or
        drawer_action(), without a question. Since plugin API 9.18."""
        raise NotImplementedError

    async def upload_failed(self, upload: DirectUpload, problem: UploadProblem) -> None:
        """The browser did not send the file, or not all of it: clean up on the server if that is
        needed. The user was told why. Neither this nor upload_done() is called if the browser
        crashed or Majakka restarted, so a ticket has to expire too. Since plugin API 9.18."""

    def open_console(self, view: dict[str, str]) -> AbstractAsyncContextManager[Console]:
        """For a plugin with PluginManifest.console_action: connect to a console, and close it at
        the end. Write it with ``@asynccontextmanager``. ``view`` has the params of the
        Button.console that was pressed. Core checked that the user is an operator or
        administrator, and that the plugin uses the host ``view["host"]``. The rest comes from the
        browser: check it. Raise ValueError with a message for the user if it cannot be opened.
        Since plugin API 9.14."""
        raise NotImplementedError

    async def native_console(self, view: dict[str, str]) -> NativeConsole | None:
        """If the web interface of the host itself is to show this console, to the account that the
        user has there: where. None: open_console() does it, and otherwise core never calls that.
        ``view`` is as for open_console(), and so is ValueError. Since plugin API 9.15."""
        return None

    async def console_sign_in(self, view: dict[str, str]) -> str:
        """For a NativeConsole with ``sign_in_lasts``: the address where the user signs in to the
        web interface, such as that of an identity provider, which sends them back there. Called
        each time that someone goes there. Since plugin API 9.15."""
        raise NotImplementedError

    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        """Run an action: as a step of a workflow, or in a job from ``ctx.start_job()``.

        Called once per host, or once with ``host=None`` if the action does not use
        hosts. ``inputs`` was checked against the action's input fields; optional
        ones without a value are left out. Raise, or return ``ok=False``, if it failed.
        """
        raise NotImplementedError

    async def suggestions(self, action: str, field: str, hosts: Sequence[Host]) -> list[Suggestion]:
        """Values for an input with ``suggest=Suggest.PLUGIN``, such as the containers there are.
        ``hosts``: those of the step, or all that the plugin uses while none are chosen. Called
        while someone edits a workflow or starts one: return quickly, from what the plugin has.
        Since plugin API 9.7."""
        return []

    async def list_values(self, list_id: str) -> list[Suggestion]:
        """What is in one of the lists of PluginManifest.lists now. Called while someone edits a
        workflow, and when one starts: return quickly, from what the plugin has. Raise an exception
        if it is not known. Since plugin API 9.9."""
        return []

    async def linked_items(self, host: Host) -> list[LinkedItem]:
        """What the plugin knows to run on the host, such as virtual machines or containers, also
        what is stopped. Called when pages load: return quickly, from what the plugin has. Since
        plugin API 8.4."""
        return []

    async def interfaces(self, host: Host) -> list[LinkedInterface]:
        """The network interfaces of the host that the plugin knows, for the Topology page. What is
        on them says so with LinkedItem.networks. Return quickly, from what the plugin has. Since
        plugin API 9.10."""
        return []

    async def other_items(self) -> list[LinkedItem]:
        """What the plugin looks after that runs on none of its hosts, such as switches whose
        configuration a server backs up. If one is a host in Majakka, its ``backups`` count there.
        One with ``at`` does run on a host, and core finds it (since plugin API 9.12).
        Return quickly, from what the plugin has. Since plugin API 8.11."""
        return []

    def can_refresh(self) -> bool:
        """For PluginManifest.refresh without hosts: False while the plugin has nothing to read,
        such as before an administrator entered its server. Since plugin API 8.11."""
        return True

    async def certificate_source(self, field: str, values: dict[str, Any]) -> CertificateSource:
        """For a setting with ``fetch_certificate``: the server whose certificate it is for.
        ``values`` are the settings as in the form, also if they are not saved yet. Raise
        ValueError with a message for the user. Since plugin API 8.1."""
        raise NotImplementedError

    async def health(self) -> dict[str, Any]:
        """Plugin self-health, surfaced at ``/api/plugins``."""
        return {"status": "ok"}
