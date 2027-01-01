"""Panels: which ones exist, each user's layouts of them, and running their code.

The dashboard and the pages of plugins work the same: each has a layout per user.
Panels come from loaded plugins, plus a few built-in ones for core's own data.
"""

from __future__ import annotations

import asyncio
import secrets
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, ValidationError
from sqlalchemy import String, and_, cast, func, or_, select

from majakka.core.auth.models import Principal
from majakka.core.db import (
    Database,
    JobRecord,
    LayoutRecord,
)
from majakka.core.host_use import HostUse
from majakka.core.inventory import InventoryService
from majakka.core.job_results import failures, patched
from majakka.core.job_retention import JobRetention
from majakka.core.jobs import (
    PLUGIN_RUN,
    WORKFLOW_RUN,
    JobKind,
    JobStatus,
    job_plugin,
    job_title,
)
from majakka.core.links import MAX_LINKS, Link, LinkIcon, icon_tag, link_icon
from majakka.core.logbook import ActivityLog, AuditLog
from majakka.core.models import HealthStatus
from majakka.core.os_types import check_value
from majakka.core.plugins.actions import ActionSpec
from majakka.core.plugins.drawers import DrawerContent, DrawerSpec, Fields
from majakka.core.plugins.fields import FieldType, InputField
from majakka.core.plugins.manager import PluginManager
from majakka.core.plugins.panels import (
    GRID_COLUMNS,
    MAX_ROWS,
    ActionResult,
    Block,
    Button,
    Buttons,
    Cell,
    Chart,
    ChartColor,
    Form,
    GridSize,
    Group,
    PanelContent,
    PanelSpec,
    Series,
    Stat,
    Stats,
    Table,
    Text,
    UploadedFile,
    WidgetSpec,
    WidgetValue,
    chosen_keys,
)
from majakka.log import get_logger

log = get_logger(__name__)

CORE = "_core"  # not a valid plugin id, so it can never clash with one
DASHBOARD = "_dashboard"  # the page; others are in AvailablePanel.page
# A user can have several dashboards, as tabs. The first one that everybody has is DASHBOARD, the
# others are "_dashboard/<id>". Their names and order are kept as if they were the panels of a page:
# [{"id", "name"}].
DASHBOARDS = "_dashboards"
MAIN = "main"  # the id of the one that everybody has
MAX_DASHBOARDS = 12
MAX_NAME = 40
HOSTS = "_hosts"  # the Hosts page
JOBS = "_jobs"  # the Jobs page
JOB_LIMIT = 1000  # the newest jobs that the Jobs page shows and counts
FAILURE_DAYS = 7  # how far back the panel Failures goes
FAILURE_LIMIT = 50  # the newest failed jobs that it reads
PANEL_TIMEOUT = 10.0
ACTION_TIMEOUT = 30.0
UPLOAD_TIMEOUT = 300.0  # with files, which may go on to a host
MAX_PANELS = 100
ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)
UNSUCCESSFUL = (JobStatus.FAILED, JobStatus.PARTIAL)
# The times that the Jobs page shows the jobs of, as they are in its address: the table, the
# rings and the job widgets all count the jobs of the one chosen there.
JOB_RANGES: dict[str, tuple[str, timedelta | None]] = {
    "1d": ("1d", timedelta(days=1)),
    "7d": ("7d", timedelta(days=7)),
    "30d": ("30d", timedelta(days=30)),
    "120d": ("120d", timedelta(days=120)),
    "all": ("Show All", None),
}
ALL_JOBS = "all"
JOB_RANGE = "job_range"  # in each user's preferences: the time chosen on the Jobs page
JOB_STATUS = {
    JobStatus.SUCCEEDED: HealthStatus.OK,
    JobStatus.PARTIAL: HealthStatus.WARNING,
    JobStatus.FAILED: HealthStatus.CRITICAL,
}

CORE_PANELS = (
    PanelSpec(
        id="overview",
        title="Overview",
        description="Hosts, jobs and plugins at a glance.",
        min_width=320,
        width=12,
        height=2.5,  # the number and the line below it
        refresh_seconds=30,
        usual=False,
        kind="glance",  # the widgets in the title bar show the same at first
    ),
    PanelSpec(
        id="jobs",
        title="Recent jobs",
        description="The latest jobs and how they ended.",
        min_width=360,
        width=8,
        height=5,
        refresh_seconds=15,
        kind="table",
    ),
    PanelSpec(
        id="hosts",
        title="Hosts",
        description="How many hosts there are of each OS type.",
        min_width=240,
        width=4,
        height=5,
        actions=["refresh"],
    ),
    PanelSpec(
        id="last_patched",
        title="Last patched",
        description="When each host last got updates through Majakka, for each plugin that "
        "installs them, such as apt, Windows Update and Docker. The longest ago is on top.",
        min_width=360,
        width=6,
        height=5,
        refresh_seconds=60,
        usual=False,
        kind="table",
    ),
    PanelSpec(
        id="failures",
        title="Failures",
        description=f"What failed in the jobs of the last {FAILURE_DAYS} days, on which host, "
        "and why.",
        min_width=360,
        width=6,
        height=5,
        refresh_seconds=30,
        usual=False,
        kind="table",
    ),
)
# Numbers in the title bar of the dashboard, at first. See WidgetSpec.
CORE_WIDGETS = (
    WidgetSpec(id="hosts", title="Hosts", description="How many hosts there are."),
    WidgetSpec(id="active_jobs", title="Active jobs", description="Jobs queued or running."),
    WidgetSpec(
        id="done_jobs",
        title="Done jobs",
        description="Jobs that succeeded, in the time chosen on the Jobs page.",
    ),
    WidgetSpec(
        id="failed_jobs",
        title="Failed jobs",
        description="Jobs that failed, or partly failed, in the time chosen on the Jobs page.",
    ),
    WidgetSpec(id="plugins", title="Plugins", description="How many plugins are loaded."),
)
MAX_WIDGETS = 12
# A link of the user's own in the title bar: an icon, a text, or both, that go to an address. Only
# on the pages of plugins, each as often as the user likes, with what it shows kept in the layout
# of that page as {"key": LINK_WIDGET_KEY, "url", "text", "icon"}. A plugin can have
# links of its own on its pages of hosts (WidgetSpec.host_link), which a layout keeps by their key.
LINK_WIDGET = WidgetSpec(
    id="link",
    title="Link",
    description="A link of your own: an icon, a text, or both, that go to an address. Only on "
    "the pages of this plugin.",
)
LINK_WIDGET_KEY = f"{CORE}/{LINK_WIDGET.id}"
WidgetEntry = str | dict[str, str]  # the key of a widget, or a link widget with what it shows
WIDGET_TIMEOUT = 5.0
_WIDGET = "widget:"  # before the keys of widgets in LayoutRecord.removed
# Its contents are in the layout, so it is drawn with the page, see _panel_shell.html.
LINKS_PANEL = PanelSpec(
    id="links",
    title="Links",
    description="Links to other websites and tools. Add it more than once to have several lists.",
    min_width=180,
    width=3,
    height=3,
    kind="links",
)
LINKS = f"{CORE}/{LINKS_PANEL.id}"
# On the Hosts page, above the table. They can be added to the dashboard.
HOST_PANELS = (
    PanelSpec(
        id="reachable",
        title="Hosts at a glance",
        description="How many hosts there are, and how many do not answer to a ping.",
        min_width=260,
        width=8 / 3,  # with the four rings, one row
        height=2,
        refresh_seconds=30,
        kind="glance",
    ),
    PanelSpec(
        id="systems",
        title="Operating systems",
        description="A ring of the hosts by operating system and version.",
        min_width=260,
        width=7 / 3,
        height=2.5,
        refresh_seconds=60,
        kind="ring",
    ),
    PanelSpec(
        id="plugin_use",
        title="Plugin usage",
        description="A ring of the plugins by how many hosts use them. A host counts once for "
        "each of its plugins.",
        min_width=260,
        width=7 / 3,
        height=2.5,
        refresh_seconds=60,
        kind="ring",
    ),
    PanelSpec(
        id="patches",
        title="Patches available",
        description="A ring of the hosts by how many updates they have available to install, as "
        "the plugins report them.",
        min_width=260,
        width=7 / 3,
        height=2.5,
        refresh_seconds=60,
        kind="ring",
    ),
    PanelSpec(
        id="important_cves",
        title="Important CVEs",
        description="A ring of the hosts with Critical or High security updates, by how many "
        "they have of both, as the plugins report them.",
        min_width=260,
        width=7 / 3,
        height=2.5,
        refresh_seconds=60,
        kind="ring",
    ),
)
# On the Jobs page. A click on a part of a ring filters the table and the other rings.
JOB_FILTERS = ("plugin", "host", "outcome", "by")
# They follow the time of the Jobs page. At first on it, and on the main page of every plugin.
JOB_WIDGETS = ("active_jobs", "failed_jobs", "done_jobs")
JOB_RINGS = {
    "plugin": (
        "job_plugins",
        "Jobs by plugin",
        "The plugin that started each job, or Majakka Core.",
    ),
    "host": ("job_hosts", "Jobs by host", "The hosts of the jobs. A job counts for each of them."),
    "outcome": ("job_outcomes", "Outcome", "Whether the jobs succeeded."),
    "by": ("job_requesters", "Requested by", "Who or what started the jobs."),
}
JOB_PANELS = (
    *(
        PanelSpec(
            id=panel_id,
            title=title,
            description=f"{text} A click on a part filters the jobs.",
            min_width=240,
            width=3,
            height=2.5,
            refresh_seconds=30,
            shares=[*JOB_FILTERS, "range"],
            dashboard=False,
            kind="ring",
        )
        for panel_id, title, text in JOB_RINGS.values()
    ),
    PanelSpec(
        id="job_list",
        title="Jobs",
        description="The newest jobs, with search, of the last day, week, month, 120 days or all.",
        min_width=480,
        width=12,
        height=6,
        fit="window",
        refresh_seconds=10,
        shares=[*JOB_FILTERS, "range"],
        dashboard=False,
        kind="table",
    ),
)
OUTCOME_COLORS: dict[str, ChartColor] = {
    JobStatus.SUCCEEDED: "green",
    JobStatus.PARTIAL: "orange",
    JobStatus.FAILED: "red",
    JobStatus.RUNNING: "blue",
}
# For the dashboard; the Map page has the same map, without a panel. Drawn with the page, as
# Leaflet keeps its own state: map.js reads the places from /map/places, see web/map_routes.py.
MAP_PANEL = PanelSpec(
    id="map",
    title="Map",
    description="Where the hosts are, by their physical location: green if they all answer to a "
    "ping, red if one does not.",
    min_width=240,
    width=6,
    height=5,
    usual=False,
)
NO_HOST, NOT_RECORDED, MAJAKKA = "No host", "Not recorded", "Majakka Core"

# Panels of the Hosts page that are on the dashboard too until a user changes it.
DASHBOARD_TOO = (f"{CORE}/important_cves",)


class PanelSize(BaseModel):
    """In the units of PanelSpec."""

    # From a third of a column (2/6), the step of resizing: a Links panel with only icons can be
    # as narrow as one of them.
    width: GridSize = Field(ge=0.33, le=GRID_COLUMNS)
    height: GridSize = Field(ge=1, le=MAX_ROWS)
    # A user chose this size, even if it is the usual one: PanelSpec.fit does not apply.
    chosen: bool = False


# What a user changes of how a panel looks in one place, with a button of the panel.
LOOK = ("legend", "hide_tools", "collapsed")


class Placement(PanelSize):
    """One panel on a user's dashboard, or on the page of a plugin. List order is screen order.
    A panel can be there more than once if its PanelSpec says so."""

    panel: str = Field(max_length=140)  # "<plugin id>/<panel id>"
    title: str = Field(default="", max_length=80)  # in place of the panel's own
    new_row: bool = False  # starts a row, also if it would fit on the one before
    # The values of PanelSpec.settings, as text.
    settings: dict[str, Annotated[str, Field(max_length=500)]] = Field(default_factory=dict)
    # Of the rings in it: "beside", a legend to the right; "on_ring", no legend, and names and
    # numbers on the parts. Of this place only: the same panel elsewhere keeps its own.
    legend: Literal["beside", "on_ring"] = "beside"
    # Hide the row above its tables: their search, filters and buttons. Of this place only too.
    hide_tools: bool = False
    # Only its title bar is shown. Its size is kept, for when it is expanded again.
    collapsed: bool = False
    # Only of a Links panel. The browser sends the id back, but never the links.
    id: str = Field(default="", pattern=r"^[0-9a-f]{0,32}$")
    links: list[Link] = Field(default_factory=list)
    # Also only of a Links panel: below its title in place of "Majakka Core", and its icon, as
    # that of a link.
    subtitle: str = Field(default="", max_length=80)
    icon: Annotated[str, Field(max_length=100), AfterValidator(icon_tag)] = ""

    @property
    def image(self) -> LinkIcon | None:
        return link_icon(self.icon)


@dataclass(frozen=True)
class AvailablePanel:
    source: str  # plugin id, or CORE
    source_name: str
    spec: PanelSpec
    icon: str = ""  # of the plugin, see plugins/icons.py; core has its own

    @property
    def key(self) -> str:
        return f"{self.source}/{self.spec.id}"

    @property
    def multiple(self) -> bool:
        return self.spec.multiple or self.key == LINKS

    @property
    def for_dashboard(self) -> bool:
        return self.spec.dashboard and not self.spec.per_host and not self.spec.page

    @property
    def page(self) -> str | None:
        """The page that it is on. Those that a plugin has for each host count as one. None for
        one in the Host details drawer."""
        if self.spec.in_details:
            return None
        if self.source == CORE:
            return (
                HOSTS
                if self.spec in HOST_PANELS
                else JOBS
                if self.spec in JOB_PANELS
                else DASHBOARD
            )
        if self.spec.page:
            return f"{self.source}/pages/{self.spec.page}"
        return f"{self.source}/hosts" if self.spec.per_host else self.source


@dataclass(frozen=True)
class AvailableDrawer:
    source: str  # plugin id
    spec: DrawerSpec
    icon: str = ""  # of the plugin

    @property
    def key(self) -> str:
        return f"{self.source}/{self.spec.id}"


@dataclass(frozen=True)
class AvailableWidget:
    source: str  # plugin id, or CORE
    source_name: str
    spec: WidgetSpec
    icon: str = ""  # of the plugin; core has its own
    link: Link | None = None  # what a link widget in a title bar shows, see LINK_WIDGET

    @property
    def key(self) -> str:
        return f"{self.source}/{self.spec.id}"


def kind_of(content: PanelContent) -> str:
    """What the content mostly shows, from its first block that is not buttons, filters or a
    line. Empty for text, which may only be a message, such as that nothing was read yet."""
    blocks: list[Block] = []
    for part in content.blocks:
        blocks += part.blocks if part.type == "group" else [part]
    for block in blocks:
        if block.type in ("buttons", "filters", "divider"):
            continue
        if block.type == "chart":
            return "ring" if block.kind == "ring" else "chart"
        return {"stats": "glance", "table": "table", "form": "form", "diagram": "diagram"}.get(
            block.type, "diff" if block.type == "diff" else ""
        )
    return ""


@dataclass(frozen=True)
class DashboardTab:
    """One of the dashboards of a user."""

    id: str
    name: str
    first: bool = False  # it opens at /

    @property
    def page(self) -> str:
        return DASHBOARD if self.id == MAIN else f"{DASHBOARD}/{self.id}"

    @property
    def href(self) -> str:
        return "/" if self.first else f"/dashboards/{self.id}"


class PanelError(Exception):
    """A plugin's panel code failed, timed out, or returned the wrong thing."""


class NotThere(PanelError):
    """What a drawer should be about is not there: the message is for the user."""


def _as_text(value: str | int | bool | None) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else str(value)


def _checked(fields: list[InputField], given: dict[str, str]) -> dict[str, str]:
    """The values of the settings that a panel has now. Raises ValueError."""
    found = {}
    for f in fields:
        value = given.get(f.name, _as_text(f.default)).strip()
        try:
            if value or f.type is FieldType.SELECT:
                typed = value == "true" if f.type is FieldType.BOOL else value
                value = _as_text(check_value(f, typed))
            elif f.required:
                raise ValueError("enter a value")
        except ValueError as exc:
            raise ValueError(f"{f.label}: {exc}.") from None
        found[f.name] = value
    return found


def is_dashboard(page: str) -> bool:
    return page == DASHBOARD or page.startswith(f"{DASHBOARD}/")


def is_plugin_page(page: str) -> bool:
    """A page of a plugin: its main page, one of its own, or that of a host."""
    return page not in (HOSTS, JOBS) and not is_dashboard(page)


def _widget_link(entry: dict[str, str]) -> Link | None:
    """What a link widget kept in a layout shows. None if that is no longer valid."""
    try:
        return Link.model_validate({f: entry.get(f, "") for f in ("url", "text", "icon")})
    except ValidationError:
        return None


def _widget_entry(link: Link) -> dict[str, str]:
    return {"key": LINK_WIDGET_KEY, "url": link.url, "text": link.text, "icon": link.icon}


def job_since(job_range: str) -> datetime | None:
    """The start of a time of JOB_RANGES, None for all jobs."""
    length = JOB_RANGES.get(job_range, ("", None))[1]
    return datetime.now(UTC) - length if length else None


def _ring(counts: Counter[str], unit: str, empty: str) -> PanelContent:
    """The largest first. The ring shows as many as fit."""
    if not counts:
        return PanelContent(blocks=[Text(text=empty)])
    found = sorted(counts.items(), key=lambda c: (-c[1], c[0].lower()))
    chart = Chart(
        kind="ring",
        title="",
        unit=unit,
        labels=[name for name, _ in found],
        series=[Series(name=unit, values=[n for _, n in found])],
    )
    return PanelContent(blocks=[chart])


def _job_mark(status: JobStatus) -> Cell:
    """Blue and turning until the job ends. The clock is for jobs that are planned for later."""
    if status in ACTIVE:
        return Cell(text=status, symbol="spinner")
    return Cell(text=status, status=JOB_STATUS.get(status, HealthStatus.UNKNOWN), icon=True)


class DashboardService:
    def __init__(
        self,
        db: Database,
        plugins: PluginManager,
        inventory: InventoryService,
        audit: AuditLog,
        activity: ActivityLog,
        host_use: HostUse,
        jobs_kept: JobRetention,
    ) -> None:
        self._db = db
        self._jobs_kept = jobs_kept
        self._plugins = plugins
        self._inventory = inventory
        self._audit = audit
        self._activity = activity
        self._host_use = host_use
        self._changing = asyncio.Lock()  # a layout is read, changed and saved as a whole
        self._kinds: dict[str, str] = {}  # of panels without PanelSpec.kind, as last shown

    # ------------------------------------------------------------------ panels
    def available(self, principal: Principal, page: str = DASHBOARD) -> dict[str, AvailablePanel]:
        """Every panel this user can add to a page: the dashboard, or that of a plugin."""
        found = self.panels(principal).items()
        if is_dashboard(page):
            return {k: p for k, p in found if p.for_dashboard}
        return {k: p for k, p in found if p.page == page}

    def can_change(self, page: str) -> bool:
        """Always on pages of Majakka itself. The author decides about a plugin's pages."""
        if not is_plugin_page(page):
            return True
        plugin = self._plugins.get(page.split("/")[0])
        return plugin is not None and plugin.manifest.customizable

    def panels(self, principal: Principal) -> dict[str, AvailablePanel]:
        """Every panel this user can see, on any page. Plugins that are not loaded have none."""
        core = (*CORE_PANELS, LINKS_PANEL, *HOST_PANELS, *JOB_PANELS, MAP_PANEL)
        found = [AvailablePanel(CORE, MAJAKKA, s) for s in core]
        for plugin_id, loaded in self._plugins.plugins.items():
            if principal.can_read(plugin_id):
                m = loaded.instance.manifest
                found += [AvailablePanel(plugin_id, m.long_name, s, m.icon) for s in m.panels]
        return {p.key: p for p in found}

    async def content(
        self, panel: AvailablePanel, view: dict[str, str] | None = None
    ) -> PanelContent:
        defaults = {f.name: _as_text(f.default) for f in panel.spec.settings}

        async def load() -> Any:
            if panel.source == CORE:
                return await self._core_panel(panel.spec.id, view or {})
            plugin = self._plugins.plugins[panel.source].instance
            return await plugin.panel_view(panel.spec.id, defaults | (view or {}))

        content = await self._guard(panel.key, load, PanelContent, PANEL_TIMEOUT)
        shown = kind_of(content)
        if shown and panel.spec.kind is None:
            self._kinds[panel.key] = shown
        elif shown and shown != panel.spec.kind:
            log.warning("panel.other_kind", panel=panel.key, kind=panel.spec.kind, shows=shown)
        drawers = self._drawer_ids(panel.source)
        for b in content.buttons():
            # Whether the plugin may reboot it is checked when the drawer opens, and by the job.
            if b.reboot and self._inventory.get(b.reboot) is None:
                raise PanelError(f"there is no host {b.reboot!r} to reboot")
            if b.drawer and b.drawer not in drawers:
                raise PanelError(f"drawer {b.drawer!r} is not in PluginManifest.drawers")
            if b.console and not self._has_consoles(panel.source):
                raise PanelError("PluginManifest.console_action is missing")
            if b.action and b.action not in panel.spec.actions:
                raise PanelError(f"action {b.action!r} is not in PanelSpec.actions")
        blocks = [x for b in content.blocks for x in (b.blocks if isinstance(b, Group) else [b])]
        self._check_direct(
            panel.source, [f for b in blocks if isinstance(b, Form) for f in b.fields]
        )
        return content

    def _check_direct(self, source: str, fields: list[InputField]) -> None:
        loaded = self._plugins.plugins.get(source)
        settings = loaded.instance.manifest.settings if loaded else []
        if any(f.direct for f in fields) and not any(f.browser_address for f in settings):
            raise PanelError("a direct upload needs a setting with browser_address")

    # ------------------------------------------------------------------ drawers
    def _has_consoles(self, source: str) -> bool:
        loaded = self._plugins.plugins.get(source)
        return loaded is not None and loaded.instance.manifest.console_action is not None

    def _drawer_ids(self, source: str) -> set[str]:
        loaded = self._plugins.plugins.get(source)
        return {d.id for d in loaded.instance.manifest.drawers} if loaded else set()

    def drawers(self, principal: Principal) -> dict[str, AvailableDrawer]:
        """Every drawer this user can open: they all change something."""
        found = []
        for plugin_id, loaded in self._plugins.plugins.items():
            m = loaded.instance.manifest
            for d in m.drawers:
                may = principal.can_administer if d.admin_only else principal.can_write
                if may(plugin_id):
                    found.append(AvailableDrawer(plugin_id, d, m.icon))
        return {d.key: d for d in found}

    def page_drawers(self, principal: Principal, page: str) -> list[AvailableDrawer]:
        """Those with a button in the title bar of this page of a plugin."""
        return [
            d
            for d in self.drawers(principal).values()
            if d.spec.button
            and page == (f"{d.source}/pages/{d.spec.page}" if d.spec.page else d.source)
        ]

    def host_details(
        self, principal: Principal, plugin_id: str
    ) -> tuple[list[AvailablePanel], AvailableDrawer | None]:
        """What the plugin has for this user in the Host details drawer: its panels, and its
        settings for a host, if the user may change them."""
        panels = [p for p in self.panels(principal).values() if p.source == plugin_id]
        drawers = [d for d in self.drawers(principal).values() if d.source == plugin_id]
        settings = next((d for d in drawers if d.spec.host_settings), None)
        return [p for p in panels if p.spec.in_details], settings

    async def drawer(self, drawer: AvailableDrawer, view: dict[str, str]) -> DrawerContent:
        """Raises NotThere with a message for the user, or PanelError."""

        async def load() -> Any:
            plugin = self._plugins.plugins[drawer.source].instance
            try:
                return await plugin.drawer_view(drawer.spec.id, view)
            except ValidationError:
                raise  # a mistake of the plugin, though it is a ValueError too
            except ValueError as exc:
                raise NotThere(str(exc)) from exc

        content = await self._guard(drawer.key, load, DrawerContent, PANEL_TIMEOUT)
        for b in content.buttons():
            if b.action not in drawer.spec.actions:
                raise PanelError(f"action {b.action!r} is not in DrawerSpec.actions")
        parts = [p for p in content.parts if isinstance(p, Fields)]
        self._check_direct(drawer.source, [f for p in parts for f in p.fields])
        return content

    async def run_drawer(
        self,
        drawer: AvailableDrawer,
        action: str,
        params: dict[str, str],
        files: Sequence[UploadedFile] = (),
    ) -> ActionResult:
        async def run() -> Any:
            if files:
                return await plugin.drawer_upload(drawer.spec.id, action, params, files)
            return await plugin.drawer_action(drawer.spec.id, action, params)

        plugin = self._plugins.plugins[drawer.source].instance
        label = plugin.manifest.log_name(action)
        detail: dict[str, Any] = {"panel": drawer.spec.title}
        try:
            result = await self._guard(
                drawer.key,
                run,
                ActionResult,
                UPLOAD_TIMEOUT if files else ACTION_TIMEOUT,
            )
        except PanelError:
            await self._activity.record(label, success=False, detail=detail)
            raise
        # Nothing was done after a question, or if the fields have to be corrected first.
        if not (result.job_id or result.ask or result.errors):
            detail["params"] = sorted(params)
            if files:
                detail["files"] = len(files)
            await self._activity.record(label, success=result.ok, detail=detail)
        return result

    def kinds(self, available: dict[str, AvailablePanel]) -> dict[str, str]:
        """What each panel shows, for its icon: as its PanelSpec says, or as it was last shown."""
        found = {k: p.spec.kind or self._kinds.get(k, "") for k, p in available.items()}
        return {k: kind for k, kind in found.items() if kind}

    async def run_action(
        self,
        panel: AvailablePanel,
        action: str,
        params: dict[str, str],
        files: Sequence[UploadedFile] = (),
    ) -> ActionResult:
        async def run() -> Any:
            if panel.source == CORE:
                return await self._core_action()
            plugin = self._plugins.plugins[panel.source].instance
            if files:
                return await plugin.panel_upload(panel.spec.id, action, params, files)
            return await plugin.panel_action(panel.spec.id, action, params)

        label = "inventory.refresh"
        if panel.source != CORE:
            m = self._plugins.plugins[panel.source].instance.manifest
            label = m.log_name(action)
        try:
            limit = UPLOAD_TIMEOUT if files else ACTION_TIMEOUT
            result = await self._guard(panel.key, run, ActionResult, limit)
        except PanelError:
            await self._activity.record(label, success=False, detail={"panel": panel.spec.title})
            raise
        if result.job_id or result.ask:
            return result  # the job has its own entries, with the hosts; a question did nothing
        # Values stay out of the log: core can't know whether one is sensitive.
        detail: dict[str, Any] = {"panel": panel.spec.title}
        if params:
            detail["params"] = sorted(params)
        if files:
            detail["files"] = len(files)
        await self._activity.record(label, success=result.ok, detail=detail)
        return result

    @staticmethod
    async def _guard[T](
        key: str, call: Callable[[], Awaitable[Any]], expected: type[T], limit: float
    ) -> T:
        """One broken panel must not take the dashboard down. ``key``: of the panel or drawer."""
        try:
            async with asyncio.timeout(limit):
                result = await call()
        except NotThere:
            raise
        except Exception as exc:
            log.error("panel.failed", panel=key, error=repr(exc))
            raise PanelError(repr(exc)) from exc
        if not isinstance(result, expected):
            raise PanelError(f"returned {type(result).__name__}, not {expected.__name__}")
        return result

    # ------------------------------------------------------------------ widgets
    def widgets_available(
        self, principal: Principal, page: str = DASHBOARD
    ) -> dict[str, AvailableWidget]:
        """Every widget this user can add to the title bar of a page. The link widget only on
        the pages of plugins."""
        found = [AvailableWidget(CORE, MAJAKKA, w) for w in CORE_WIDGETS]
        if is_plugin_page(page):
            found.append(AvailableWidget(CORE, MAJAKKA, LINK_WIDGET))
        for plugin_id, loaded in self._plugins.plugins.items():
            if principal.can_read(plugin_id):
                m = loaded.instance.manifest
                found += [
                    AvailableWidget(plugin_id, m.long_name, w, m.icon)
                    for w in m.widgets
                    # A widget about one of its pages only there, where it knows what about.
                    if (w.page is None or page == f"{plugin_id}/pages/{w.page}")
                    and (not w.host_link or page == f"{plugin_id}/hosts")
                ]
        return {w.key: w for w in found}

    def _usual_widgets(self, page: str, available: dict[str, AvailableWidget]) -> list[str]:
        if is_dashboard(page):
            return [k for k, w in available.items() if w.source == CORE]
        jobs = [f"{CORE}/{w}" for w in JOB_WIDGETS if f"{CORE}/{w}" in available]
        if page == JOBS:
            return jobs
        own = [
            k
            for k, w in available.items()
            if w.spec.usual
            and (
                page == f"{w.source}/hosts"
                if w.spec.host_link
                else page == w.source
                if w.spec.page is None
                else page == f"{w.source}/pages/{w.spec.page}"
            )
        ]
        # The main page of a plugin: its own, and how its jobs went (see widget_value()).
        return own + jobs if page in self._plugins.plugins else own

    async def with_host_links(
        self, available: dict[str, AvailableWidget], host: str
    ) -> dict[str, AvailableWidget]:
        """The same widgets, those with WidgetSpec.host_link with their link for this host."""
        return {
            k: replace(w, link=await self._host_link(w, host)) if w.spec.host_link else w
            for k, w in available.items()
        }

    async def _host_link(self, widget: AvailableWidget, host: str) -> Link | None:
        """None if the plugin failed: the page then shows only the title of the widget."""
        try:
            async with asyncio.timeout(WIDGET_TIMEOUT):
                got = await self._plugins.plugins[widget.source].instance.host_link(
                    widget.spec.id, host
                )
            return Link(url=got.href, text=got.text, icon=got.icon)
        except Exception as exc:  # noqa: BLE001 - a plugin must not break the page
            log.error("widget.failed", widget=widget.key, error=repr(exc))
            return None

    async def widgets(
        self,
        principal: Principal,
        page: str = DASHBOARD,
        available: dict[str, AvailableWidget] | None = None,
    ) -> list[AvailableWidget]:
        """The widgets in the title bar of a page, in order. A link widget has what it shows.
        ``available``: those there are, if the caller has them already."""
        if available is None:
            available = self.widgets_available(principal, page)
        saved = await self._saved(principal, page) if self.can_change(page) else None
        entries = saved.widgets if saved and saved.widgets is not None else None
        if entries is None:
            entries = list(self._usual_widgets(page, available))
        elif saved is not None:  # links that the plugin got since then, unless they were removed
            new = [
                k
                for k in self._usual_links(page, available)
                if k not in entries and _WIDGET + k not in saved.removed
            ]
            entries = [*entries, *new][:MAX_WIDGETS]
        found = []
        for entry in entries:
            if isinstance(entry, str):
                if entry in available and entry != LINK_WIDGET_KEY:
                    found.append(available[entry])
            elif LINK_WIDGET_KEY in available and (link := _widget_link(entry)):
                found.append(replace(available[LINK_WIDGET_KEY], link=link))
        return found

    def _usual_links(self, page: str, available: dict[str, AvailableWidget]) -> list[str]:
        return [k for k in self._usual_widgets(page, available) if available[k].spec.host_link]

    async def widget_value(
        self,
        widget: AvailableWidget,
        job_range: str = "",
        plugin: str = "",
        view: dict[str, str] | None = None,
    ) -> WidgetValue:
        """``job_range``: the time chosen on the Jobs page, a key of JOB_RANGES, or "" for active
        jobs elsewhere, which count whenever they started. ``plugin``: on the page of a plugin, its
        id. The job widgets of core count the jobs of that time, and of that plugin."""

        async def load() -> Any:
            if widget.source == CORE:
                return await self._core_widget(widget.spec.id, job_range, plugin)
            instance = self._plugins.plugins[widget.source].instance
            if widget.spec.page is not None:  # what follows "?" in the address of its page
                return await instance.widget_view(widget.spec.id, dict(view or {}))
            return await instance.widget_value(widget.spec.id)

        try:
            async with asyncio.timeout(WIDGET_TIMEOUT):
                result = await load()
        except Exception as exc:
            log.error("widget.failed", widget=widget.key, error=repr(exc))
            raise PanelError(repr(exc)) from exc
        if not isinstance(result, WidgetValue):
            raise PanelError(f"returned {type(result).__name__}, not WidgetValue")
        return result

    async def _core_widget(
        self, widget_id: str, job_range: str = "", plugin: str = ""
    ) -> WidgetValue:
        if widget_id == "hosts":
            return WidgetValue(value=len(self._inventory.all()), href="/hosts")
        if widget_id in JOB_WIDGETS:
            statuses = {
                "active_jobs": ACTIVE,
                "done_jobs": (JobStatus.SUCCEEDED,),
                "failed_jobs": UNSUCCESSFUL,
            }[widget_id]
            where: list[Any] = [JobRecord.status.in_(statuses)]
            if (since := job_since(job_range)) is not None:
                where.append(JobRecord.created_at >= since)
            if plugin:
                count = await self._count_plugin_jobs(plugin, *where)
            else:
                count = await self._count_jobs(*where)
            # Of which time it is, such as "/ 7d": not for what is active now.
            unit = f"/ {job_range}" if job_range and widget_id != "active_jobs" else ""
            return WidgetValue(value=count, href="/jobs", unit=unit)
        if widget_id == "plugins":
            return WidgetValue(value=len(self._plugins.plugins), href="/plugins")
        raise PanelError(f"no such widget: {widget_id}")

    def _check_widgets(
        self, principal: Principal, entries: list[WidgetEntry], page: str
    ) -> list[WidgetEntry]:
        """The keys of widgets, and link widgets with what they show, as they are kept."""
        available = self.widgets_available(principal, page)
        if len(entries) > MAX_WIDGETS:
            raise ValueError(f"There can be up to {MAX_WIDGETS} widgets.")
        keys = [e for e in entries if isinstance(e, str)]
        if unknown := [k for k in keys if k not in available or k == LINK_WIDGET_KEY]:
            raise ValueError(f"These widgets are not available: {', '.join(unknown)}")
        if len(set(keys)) != len(keys):
            raise ValueError("Each widget can be in the title bar once.")
        checked: list[WidgetEntry] = []
        for entry in entries:
            if isinstance(entry, str):
                checked.append(entry)
                continue
            if entry.get("key") != LINK_WIDGET_KEY or LINK_WIDGET_KEY not in available:
                raise ValueError("Link widgets are only on the pages of plugins.")
            try:
                link = Link.model_validate({f: entry.get(f, "") for f in ("url", "text", "icon")})
            except ValidationError as exc:
                message = exc.errors()[0]["msg"].removeprefix("Value error, ")
                raise ValueError(f"Link widget: {message}.") from None
            checked.append(_widget_entry(link))
        return checked

    # ------------------------------------------------------------------ layouts
    @staticmethod
    def _default(page: str, available: dict[str, AvailablePanel]) -> list[Placement]:
        """The page's own panels, but not those that are not there at first (PanelSpec.usual):
        on the dashboard, the built-in ones, without links. Other dashboards have none at first."""
        specs = [
            (k, p.spec)
            for k, p in available.items()
            if p.page == page and k != LINKS and p.spec.usual
        ]
        if page == DASHBOARD:
            specs += [(k, available[k].spec) for k in DASHBOARD_TOO if k in available]
        return [
            Placement(panel=k, width=s.width, height=s.height, hide_tools=s.hide_tools)
            for k, s in specs
        ]

    async def _saved(self, principal: Principal, page: str) -> LayoutRecord | None:
        async with self._db.session() as s:
            return await s.get(LayoutRecord, (principal.key, page))

    async def layout(self, principal: Principal, page: str = DASHBOARD) -> list[Placement]:
        """The user's panels on a page that are available now, in order."""
        available = self.available(principal, page)
        usual = self._default(page, available)
        saved = await self._saved(principal, page) if self.can_change(page) else None
        if saved is None:
            return usual
        sizes = {k: {"width": p.spec.width, "height": p.spec.height} for k, p in available.items()}
        chosen = [
            Placement.model_validate(sizes[p["panel"]] | p)
            for p in saved.panels
            if p["panel"] in available
        ]
        if is_dashboard(page):
            return chosen
        # A panel that the plugin got since then goes after the one it usually follows.
        place = 0
        for new in usual:
            at = [n for n, p in enumerate(chosen) if p.panel == new.panel]
            if at:
                place = at[-1] + 1
            elif new.panel not in saved.removed:
                chosen.insert(place, new)
                place += 1
        return chosen

    def _check_page(self, page: str) -> None:
        if not self.can_change(page):
            raise ValueError("The panels on this page cannot be changed.")

    # ------------------------------------------------------------------ dashboards
    async def dashboards(self, principal: Principal) -> list[DashboardTab]:
        """The user's dashboards in order: one, until they add others."""
        saved = await self._saved(principal, DASHBOARDS)
        entries = saved.panels if saved else [{"id": MAIN, "name": "Dashboard"}]
        return [DashboardTab(e["id"], e["name"], n == 0) for n, e in enumerate(entries)]

    async def save_dashboards(
        self, principal: Principal, wanted: list[tuple[str, str]]
    ) -> list[DashboardTab]:
        """The ids and names of all that are to be there, in order. An empty id is a new one. Those
        that are left out are deleted, with their panels. Returns the new ones."""
        names = [" ".join(name.split()) for _, name in wanted]
        if not wanted:
            raise ValueError("Keep at least one dashboard.")
        if len(wanted) > MAX_DASHBOARDS:
            raise ValueError(f"There can be up to {MAX_DASHBOARDS} dashboards.")
        if any(not n for n in names):
            raise ValueError("Every dashboard needs a name.")
        if any(len(n) > MAX_NAME for n in names):
            raise ValueError(f"A name has up to {MAX_NAME} characters.")
        if len({n.casefold() for n in names}) != len(names):
            raise ValueError("Two dashboards have the same name.")
        async with self._changing:
            now = {t.id: t for t in await self.dashboards(principal)}
            ids = [i for i, _ in wanted if i]
            if len(set(ids)) != len(ids) or any(i not in now for i in ids):
                raise ValueError("The dashboards were changed meanwhile. Open this again.")
            entries = [
                {"id": i or secrets.token_hex(4), "name": n}
                for (i, _), n in zip(wanted, names, strict=True)
            ]
            async with self._db.session() as s, s.begin():
                for i, tab in now.items():
                    if i not in ids and (
                        rec := await s.get(LayoutRecord, (principal.key, tab.page))
                    ):
                        await s.delete(rec)
                await s.merge(
                    LayoutRecord(owner=principal.key, page=DASHBOARDS, panels=entries, removed=[])
                )
        await self._audit.record("dashboard.edit", dashboards=", ".join(names))
        return [t for t in await self.dashboards(principal) if t.id not in now]

    async def _log(self, page: str, **detail: Any) -> None:
        if page != DASHBOARD:
            detail["page"] = page
        await self._audit.record("dashboard.edit", **detail)

    async def save_layout(
        self,
        principal: Principal,
        placements: list[Placement],
        page: str = DASHBOARD,
        widgets: list[WidgetEntry] | None = None,
    ) -> None:
        """``widgets``: the keys of those in the title bar, in order, and link widgets with what
        they show. None: as they are."""
        self._check_page(page)
        if widgets is not None:
            widgets = self._check_widgets(principal, widgets, page)
        available = self.available(principal, page)
        if len(placements) > MAX_PANELS:
            raise ValueError(f"There can be up to {MAX_PANELS} panels.")
        counts = Counter(p.panel for p in placements)
        if unknown := [k for k in counts if k not in available]:
            raise ValueError(f"These panels are not available: {', '.join(unknown)}")
        if twice := [available[k] for k, n in counts.items() if n > 1]:
            if once := [p.spec.title for p in twice if not p.multiple]:
                raise ValueError(f"These panels can only be added once: {', '.join(once)}")
        for p in placements:
            spec = available[p.panel].spec
            p.title = " ".join(p.title.split())
            try:
                p.settings = _checked(spec.settings, p.settings)
            except ValueError as exc:
                raise ValueError(f"{p.title or spec.title}: {exc}") from None
        async with self._changing:
            # The browser sends neither the links nor the subtitle and icon of a Links panel.
            known = {p.id: p for p in await self.layout(principal, page) if p.id}
            for p in placements:
                was = known.pop(p.id, None)
                p.links = was.links if was else []
                p.subtitle, p.icon = (was.subtitle, was.icon) if was else ("", "")
            await self._store(principal, placements, page, widgets)
        await self._log(page, panels=len(placements))

    async def links_panel(self, principal: Principal, panel_id: str) -> Placement | None:
        found = await self._links(principal, panel_id)
        return found[2] if found else None

    async def links_tab(self, principal: Principal, panel_id: str) -> DashboardTab | None:
        """The dashboard that a Links panel is on."""
        found = await self._links(principal, panel_id)
        return found[0] if found else None

    async def _links(
        self, principal: Principal, panel_id: str
    ) -> tuple[DashboardTab, list[Placement], Placement] | None:
        for tab in await self.dashboards(principal):
            layout = await self.layout(principal, tab.page)
            for p in layout:
                if p.panel == LINKS and p.id == panel_id:
                    return tab, layout, p
        return None

    async def save_links(
        self,
        principal: Principal,
        panel_id: str,
        title: str,
        links: list[Link],
        subtitle: str = "",
        icon: str = "",
    ) -> None:
        if len(links) > MAX_LINKS:
            raise ValueError(f"A panel has up to {MAX_LINKS} links.")
        async with self._changing:
            found = await self._links(principal, panel_id)
            if found is None:
                raise ValueError("This panel is not on your dashboard any more.")
            tab, layout, panel = found
            panel.title, panel.links = " ".join(title.split()), links
            panel.subtitle, panel.icon = " ".join(subtitle.split()), icon_tag(icon)
            await self._store(principal, layout, tab.page)
        await self._log(tab.page, panel=panel.title or LINKS_PANEL.title, links=len(links))

    async def add(self, principal: Principal, key: str, page: str = DASHBOARD) -> AvailablePanel:
        """Put a panel at the end of a dashboard, with its usual size and settings."""
        panel = self.available(principal).get(key)
        if panel is None:
            raise ValueError("This panel is not available for the dashboard.")
        spec = panel.spec
        try:
            settings = _checked(spec.settings, {})
        except ValueError:
            raise ValueError(
                f"{spec.title} needs settings. Add it with Customize on the dashboard."
            ) from None
        async with self._changing:
            layout = await self.layout(principal, page)
            if not panel.multiple and any(p.panel == key for p in layout):
                raise ValueError(f"{spec.title} is already on this dashboard.")
            if len(layout) >= MAX_PANELS:
                raise ValueError(f"A dashboard has up to {MAX_PANELS} panels.")
            new = Placement(
                panel=key,
                width=spec.width,
                height=spec.height,
                settings=settings,
                hide_tools=spec.hide_tools,
            )
            await self._store(principal, [*layout, new], page)
        await self._log(page, panels=len(layout) + 1)
        return panel

    async def resize(
        self, principal: Principal, place: int, panel: str, size: PanelSize, page: str = DASHBOARD
    ) -> None:
        """Change the size of the panel at ``place``, from 0. Not logged: it happens all the
        time."""
        self._check_page(page)
        async with self._changing:
            layout = await self.layout(principal, page)
            if not 0 <= place < len(layout) or layout[place].panel != panel:
                raise ValueError("The panels were changed meanwhile.")
            layout[place].width, layout[place].height = size.width, size.height
            layout[place].chosen = size.chosen
            await self._store(principal, layout, page)

    async def set_look(
        self,
        principal: Principal,
        place: int,
        panel: str,
        look: dict[str, str],
        page: str = DASHBOARD,
    ) -> None:
        """How the panel at ``place``, from 0, looks there: the values of LOOK, as text.
        Not logged, see resize()."""
        self._check_page(page)
        if not look or set(look) - set(LOOK):
            raise ValueError(f"Only {', '.join(LOOK)} can be changed here.")
        async with self._changing:
            layout = await self.layout(principal, page)
            if not 0 <= place < len(layout) or layout[place].panel != panel:
                raise ValueError("The panels were changed meanwhile.")
            layout[place] = Placement.model_validate(layout[place].model_dump() | look)
            await self._store(principal, layout, page)

    async def reorder(
        self,
        principal: Principal,
        places: list[int],
        panels: list[str],
        new_rows: list[int],
        page: str = DASHBOARD,
    ) -> None:
        """Move the panels. ``places``: where each one was, from 0, in the new order.
        ``panels``: their keys, in the new order too. ``new_rows``: the new places of those
        that start a row. Not logged, see resize()."""
        self._check_page(page)
        async with self._changing:
            layout = await self.layout(principal, page)
            if sorted(places) != list(range(len(layout))):
                raise ValueError("The panels were changed meanwhile.")
            moved = [layout[i] for i in places]
            if [p.panel for p in moved] != panels:
                raise ValueError("The panels were changed meanwhile.")
            for place, p in enumerate(moved):
                p.new_row = place in new_rows
            await self._store(principal, moved, page)

    async def _store(
        self,
        principal: Principal,
        placements: list[Placement],
        page: str = DASHBOARD,
        widgets: list[WidgetEntry] | None = None,
    ) -> None:
        """``widgets``: None keeps those there are."""
        ids: set[str] = set()
        for p in placements:
            if p.panel != LINKS:
                p.id, p.links = "", []
            elif not p.id or p.id in ids:
                p.id = secrets.token_hex(8)
            ids.add(p.id)
        available = self.available(principal, page)
        saved = await self._saved(principal, page)
        # Panels of a plugin that is off right now come back with it.
        hidden = [p for p in (saved.panels if saved else []) if p["panel"] not in available]
        panels = [*(p.model_dump() for p in placements), *hidden][:MAX_PANELS]
        there = {p.panel for p in placements}
        removed = [p.panel for p in self._default(page, available) if p.panel not in there]
        if widgets is None:
            removed += [k for k in (saved.removed if saved else []) if k.startswith(_WIDGET)]
        else:
            links = self._usual_links(page, self.widgets_available(principal, page))
            removed += [_WIDGET + k for k in links if k not in widgets]
        if widgets is None and saved is not None:
            widgets = saved.widgets
        elif widgets is not None and saved is not None and saved.widgets:
            # Those of a plugin that is off right now come back with it.
            known = self.widgets_available(principal, page)
            off = [k for k in saved.widgets if isinstance(k, str) and k not in known]
            widgets = [*widgets, *off][:MAX_WIDGETS]
        rec = LayoutRecord(
            owner=principal.key, page=page, panels=panels, removed=removed, widgets=widgets
        )
        async with self._db.session() as s:
            await s.merge(rec)
            await s.commit()

    async def forget_icon(self, tag: str) -> int:
        """Take an icon that is deleted off the Links panels of all users, which then show their
        usual icon. A link that was only that icon gets its address as its text. How many panels
        had it."""

        def without(link: dict[str, Any]) -> dict[str, Any]:
            if link.get("icon") != tag:
                return link
            url = str(link.get("url", ""))
            text = link.get("text") or urlsplit(url).hostname or url
            return {**link, "icon": "", "text": text}

        changed = 0
        async with self._changing, self._db.session() as s, s.begin():
            for rec in (await s.scalars(select(LayoutRecord))).all():
                if rec.widgets and any(isinstance(w, dict) for w in rec.widgets):
                    kept = [without(w) if isinstance(w, dict) else w for w in rec.widgets]
                    if kept != rec.widgets:
                        changed += sum(a != b for a, b in zip(kept, rec.widgets, strict=True))
                        rec.widgets = kept
                panels, hit = [], False
                for p in rec.panels:
                    links = [without(link) for link in p.get("links") or []]
                    new = {**p, "links": links} if "links" in p else dict(p)
                    if new.get("icon") == tag:
                        new["icon"] = ""
                    hit = hit or new != p
                    changed += new != p
                    panels.append(new)
                if hit:
                    rec.panels = panels
        return changed

    async def reset_layout(self, principal: Principal, page: str = DASHBOARD) -> None:
        self._check_page(page)
        async with self._db.session() as s:
            rec = await s.get(LayoutRecord, (principal.key, page))
            if rec is None:
                return
            await s.delete(rec)
            await s.commit()
        await self._log(page, reset=True)

    # ------------------------------------------------------------------ built-in panels
    async def _core_panel(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        if panel_id.startswith("job_"):
            return await self._job_panel(panel_id, view)
        if panel_id == "overview":
            return await self._overview()
        if panel_id == "jobs":
            return await self._recent_jobs()
        if panel_id == "last_patched":
            return await self._last_patched()
        if panel_id == "failures":
            return await self._failures()
        if panel_id in (LINKS_PANEL.id, MAP_PANEL.id):
            return PanelContent(blocks=[])  # drawn with the page
        if panel_id == "reachable":
            return self._reachable()
        if panel_id == "systems":
            found = Counter(h.facts.get("os") or "Not known" for h in self._inventory.all())
            return _ring(found, "hosts", "No hosts yet.")
        if panel_id == "plugin_use":
            return self._plugin_use()
        if panel_id == "important_cves":
            return self._important_cves()
        if panel_id == "patches":
            return self._patches()
        types = Counter(self._inventory.os_types.label(t.os_type) for t in self._inventory.all())
        refresh = Button(action="refresh", label="Refresh inventory", icon="refresh")
        return PanelContent(
            blocks=[
                Table(
                    columns=["OS type", "Hosts"],
                    rows=[[k, n] for k, n in types.most_common()],
                    empty="No hosts yet. Add some on the Hosts page.",
                ),
                *([Buttons(items=[refresh])] if self._inventory.has_sources() else []),
            ]
        )

    def _reachable(self) -> PanelContent:
        hosts = self._inventory.all()
        pings = Counter(h.facts.get("ping") for h in hosts)
        down, unknown = pings["down"], pings[None]
        note = "no answer to a ping"
        if unknown:  # ping is off for them, or there is no result yet
            note += f", {unknown} not checked"
        status = HealthStatus.CRITICAL if down else None  # only a mark if something is wrong
        return PanelContent(
            blocks=[
                Stats(
                    items=[
                        Stat(label="Hosts", value=len(hosts), note="in total"),
                        Stat(label="Unreachable", value=down, note=note, status=status),
                    ]
                )
            ]
        )

    def _important_cves(self) -> PanelContent:
        """From the data points that plugins report, see host_data.py."""
        hosts = self._inventory.all()
        sums = [(h.name, h.facts.get("data") or {}) for h in hosts]
        if not any(k.startswith("security.") for _, data in sums for k in data):
            return PanelContent(blocks=[Text(text="No plugin reports security updates yet.")])
        found: Counter[str] = Counter()
        for name, data in sums:
            if n := data.get("security.critical", 0) + data.get("security.high", 0):
                found[name] += n
        return _ring(found, "updates", "No host has Critical or High security updates.")

    def _patches(self) -> PanelContent:
        """The data point "updates" that plugins report, as in the column Patches of the Hosts
        page: see host_data.py."""
        sums = [(h.name, h.facts.get("data") or {}) for h in self._inventory.all()]
        if not any("updates" in data for _, data in sums):
            return PanelContent(blocks=[Text(text="No plugin reports updates yet.")])
        found = Counter({name: n for name, data in sums if (n := data.get("updates", 0))})
        return _ring(found, "updates", "No host has updates available.")

    # ------------------------------------------------------------------ the Jobs page
    async def _job_panel(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        job_range = view.get("range", "")
        job_range = job_range if job_range in JOB_RANGES else ALL_JOBS
        query = select(JobRecord).order_by(JobRecord.created_at.desc()).limit(JOB_LIMIT)
        if (since := job_since(job_range)) is not None:
            query = query.where(JobRecord.created_at >= since)
        async with self._db.session() as s:
            jobs = [(j, self._job_parts(j)) for j in (await s.execute(query)).scalars()]
        everything = {name: {v for _, parts in jobs for v in parts[name]} for name in JOB_FILTERS}
        chosen = {
            name: keys
            for name in JOB_FILTERS
            if (keys := chosen_keys(view.get(name, ""), everything[name])) is not None
        }

        def shown(skip: str = "") -> list[tuple[JobRecord, dict[str, list[str]]]]:
            return [
                (j, parts)
                for j, parts in jobs
                if all(set(parts[n]) & keys for n, keys in chosen.items() if n != skip)
            ]

        if panel_id == "job_list":
            return await self._job_list([j for j, _ in shown()], len(jobs), job_range)
        name = next(n for n, (i, _, _) in JOB_RINGS.items() if i == panel_id)
        counts = Counter(v for _, parts in shown(skip=name) for v in parts[name])
        if not counts:
            return PanelContent(blocks=[Text(text="No jobs.")])
        found = sorted(counts.items(), key=lambda c: (-c[1], c[0].lower()))
        labels = [label for label, _ in found]
        colors: list[ChartColor] = (
            [OUTCOME_COLORS.get(label, "grey") for label in labels] if name == "outcome" else []
        )
        chart = Chart(
            kind="ring",
            title="",
            unit="jobs",
            labels=labels,
            series=[Series(name="jobs", values=[n for _, n in found])],
            keys=labels,
            filter=name,
            colors=colors,
        )
        return PanelContent(blocks=[chart])

    def _job_parts(self, job: JobRecord) -> dict[str, list[str]]:
        """What a job counts as in each ring."""
        hosts = [
            host.name if (host := self._inventory.get(h)) else str(h)
            for h in job.params.get("hosts", [])
        ]
        return {
            "plugin": [self._plugin_name(job)],
            "host": hosts or [NO_HOST],
            "outcome": [job.status],
            "by": [job.requested_by or NOT_RECORDED],
        }

    def _plugin_name(self, job: JobRecord) -> str:
        plugin_id = job_plugin(job)
        if plugin_id is None:
            return MAJAKKA
        loaded = self._plugins.plugins.get(plugin_id)
        return loaded.instance.manifest.long_name if loaded else plugin_id

    async def _job_list(self, jobs: list[JobRecord], total: int, job_range: str) -> PanelContent:
        days = await self._jobs_kept.retention_days()
        kept = f"Jobs are kept for {days} days." if days else "Jobs are kept forever."
        note = f"The newest {JOB_LIMIT} are here." if total == JOB_LIMIT else ""
        ranges = InputField(
            name="range",
            label="Jobs of",
            type=FieldType.SELECT,
            choices={key: label for key, (label, _) in JOB_RANGES.items()},
            default=job_range,
            buttons=True,
        )
        rows = [
            [
                _job_mark(JobStatus(j.status)),
                Cell(text=job_title(j), href=f"/jobs/{j.id}", hint=j.id[:8]),
                self._plugin_name(j),
                self._hosts_of(j),
                j.requested_by or NOT_RECORDED,
                j.created_at,
                j.finished_at,
            ]
            for j in jobs
        ]
        return PanelContent(
            blocks=[
                Table(
                    columns=[
                        "Status",
                        "Job",
                        "Plugin",
                        "Hosts",
                        "Requested by",
                        "Created",
                        "Finished",
                    ],
                    fixed=["Status", "Hosts", "Created", "Finished"],
                    rows=rows,
                    keys=[j.id for j in jobs],
                    search=True,
                    filters=[ranges],
                    note=note,
                    page_size=50,
                    empty="No jobs match."
                    if total
                    else "No jobs in this time."
                    if job_range != ALL_JOBS
                    else "No jobs yet. Run a workflow to start one.",
                )
            ],
            subtitle=kept,
        )

    def _plugin_use(self) -> PanelContent:
        loaded = self._plugins.host_users()
        used = Counter(i for h in self._inventory.all() for i in self._host_use.plugins_for(h))
        names = Counter({loaded[i].long_name: n for i, n in used.items()})
        return _ring(names, "uses", "No host is used by a plugin yet.")

    async def _core_action(self) -> ActionResult:
        await self._inventory.refresh()
        return ActionResult(message=f"Inventory refreshed: {len(self._inventory.all())} host(s).")

    async def _count_plugin_jobs(self, plugin: str, *where: Any) -> int:
        """Of the jobs that fit, those that the plugin started: see job_plugin()."""
        async with self._db.session() as s:
            query = select(JobRecord).where(JobRecord.kind == PLUGIN_RUN, *where)
            return sum(job_plugin(j) == plugin for j in (await s.execute(query)).scalars())

    async def _count_jobs(self, *where: Any) -> int:
        async with self._db.session() as s:
            query = select(func.count()).select_from(JobRecord).where(*where)
            return int((await s.execute(query)).scalar_one())

    async def _overview(self) -> PanelContent:
        day_ago = datetime.now(UTC) - timedelta(hours=24)
        active = await self._count_jobs(JobRecord.status.in_(ACTIVE))
        failed = await self._count_jobs(
            JobRecord.status.in_(UNSUCCESSFUL), JobRecord.created_at >= day_ago
        )
        errors = len(self._plugins.errors)
        bad = HealthStatus.CRITICAL
        items = [
            Stat(
                label="Hosts",
                value=len(self._inventory.all()),
                note="in inventory",
                href="/hosts",
            ),
            Stat(label="Active jobs", value=active, note="queued or running", href="/jobs"),
            Stat(
                label="Unsuccessful jobs",
                value=failed,
                note="failed or partial, last 24 h",
                status=bad if failed else None,
                href="/jobs",
            ),
            Stat(
                label="Plugins",
                value=len(self._plugins.plugins),
                note=f"{errors} failed to load" if errors else "loaded, no errors",
                status=bad if errors else None,
                href="/plugins",
            ),
        ]
        return PanelContent(blocks=[Stats(items=items)])

    def _hosts_of(self, job: JobRecord) -> str | int:
        """The name of the host, or how many there are."""
        hosts = job.params.get("hosts", [])
        if len(hosts) != 1:
            return len(hosts)
        host = self._inventory.get(hosts[0])
        return host.name if host else str(hosts[0])

    def _action(self, plugin_id: str, action: str) -> ActionSpec | None:
        plugin = self._plugins.get(plugin_id)
        return plugin.manifest.action(action) if plugin else None

    async def _last_patched(self) -> PanelContent:
        """From the jobs that are kept, for each host and each of its plugins that installs
        updates (ActionSpec.patches)."""
        actions = {
            i: names
            for i, loaded in self._plugins.plugins.items()
            if (names := [a.short_name for a in loaded.instance.manifest.actions if a.patches])
        }
        hosts = {h.id: h for h in self._inventory.all()}
        missing = {
            (h.id, i) for h in hosts.values() for i in self._host_use.plugins_for(h) if i in actions
        }
        if not missing:
            return PanelContent(
                blocks=[Text(text="No host is used by a plugin that installs updates yet.")]
            )
        # Most jobs only read. The database leaves out those that name none of the actions.
        params = cast(JobRecord.params, String)
        named = {f'"{name}"' for names in actions.values() for name in names}
        query = (
            select(JobRecord)
            .where(
                JobRecord.status.in_((JobStatus.SUCCEEDED, JobStatus.PARTIAL)),
                or_(
                    JobRecord.kind == JobKind.PATCH_APPLY,
                    and_(
                        JobRecord.kind.in_((PLUGIN_RUN, WORKFLOW_RUN)),
                        or_(*(params.contains(n, autoescape=True) for n in sorted(named))),
                    ),
                ),
            )
            .order_by(JobRecord.finished_at.desc())
            .limit(JOB_LIMIT)
        )
        rows: list[tuple[float, str, list[Any]]] = []

        def add(host_id: str, plugin_id: str, at: datetime | None, update: Cell) -> None:
            name = hosts[host_id].name
            plugin = self._plugins.plugins[plugin_id].instance.manifest.long_name
            rows.append((at.timestamp() if at else 0, name.lower(), [name, plugin, at, update]))

        async with self._db.session() as s:
            # The newest first, until each has one.
            async for job in await s.stream_scalars(query.execution_options(yield_per=50)):
                for host_id, plugin_id, what in patched(job, self._action):
                    if (host_id, plugin_id) in missing:
                        missing.remove((host_id, plugin_id))
                        cell = Cell(text=what, href=f"/jobs/{job.id}?from=/")
                        add(host_id, plugin_id, job.finished_at, cell)
                if not missing:
                    break
        for host_id, plugin_id in missing:
            add(host_id, plugin_id, None, Cell(text="No job on record", muted=True))
        return PanelContent(
            blocks=[
                Table(
                    columns=["Host", "Plugin", "Last patched", "Job"],
                    fixed=["Last patched"],
                    rows=[row for *_, row in sorted(rows, key=lambda r: r[:2])],
                )
            ]
        )

    async def _failures(self) -> PanelContent:
        since = datetime.now(UTC) - timedelta(days=FAILURE_DAYS)
        query = (
            select(JobRecord)
            .where(JobRecord.status.in_(UNSUCCESSFUL), JobRecord.created_at >= since)
            .order_by(JobRecord.created_at.desc())
            .limit(FAILURE_LIMIT)
        )
        async with self._db.session() as s:
            jobs = list((await s.execute(query)).scalars())
        rows = []
        for job in jobs:
            for host_id, plugin_id, what, reason in failures(job):
                host = self._inventory.get(host_id) if host_id else None
                loaded = self._plugins.plugins.get(plugin_id or "")
                rows.append(
                    [
                        host.name if host else host_id or self._hosts_of(job) or NO_HOST,
                        Cell(text=what, href=f"/jobs/{job.id}?from=/"),
                        loaded.instance.manifest.long_name
                        if loaded
                        else plugin_id or self._plugin_name(job),
                        reason or None,
                        job.finished_at,
                    ]
                )
        return PanelContent(
            blocks=[
                Table(
                    columns=["Host", "Job", "Plugin", "Reason", "Finished"],
                    fixed=["Host", "Finished"],
                    rows=rows,
                    empty=f"Nothing failed in the last {FAILURE_DAYS} days.",
                )
            ]
        )

    async def _recent_jobs(self) -> PanelContent:
        async with self._db.session() as s:
            query = select(JobRecord).order_by(JobRecord.created_at.desc()).limit(10)
            jobs = list((await s.execute(query)).scalars())
        return PanelContent(
            blocks=[
                Table(
                    columns=["Job", "Status", "Hosts", "Requested by", "Created"],
                    rows=[
                        [
                            Cell(text=job_title(j), href=f"/jobs/{j.id}?from=/"),
                            _job_mark(JobStatus(j.status))
                            if j.status in ACTIVE
                            else Cell(
                                text=j.status,
                                status=JOB_STATUS.get(JobStatus(j.status), HealthStatus.UNKNOWN),
                            ),
                            self._hosts_of(j),
                            j.requested_by,
                            j.created_at,
                        ]
                        for j in jobs
                    ],
                    empty="No jobs yet. Run a workflow to start one.",
                )
            ]
        )
