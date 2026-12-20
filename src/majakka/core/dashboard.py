"""Panels: which ones exist, each user's layouts of them, and running their code.

The dashboard and the pages of plugins work the same: each has a layout per user.
Panels come from loaded plugins, plus a few built-in ones for core's own data.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from majakka.core.auth.models import Principal
from majakka.core.db import (
    Database,
    JobRecord,
    LayoutRecord,
)
from majakka.core.inventory import InventoryService
from majakka.core.jobs import JobStatus, job_title
from majakka.core.logbook import ActivityLog, AuditLog
from majakka.core.models import HealthStatus
from majakka.core.os_types import check_value
from majakka.core.plugins.fields import FieldType, InputField
from majakka.core.plugins.manager import PluginManager
from majakka.core.plugins.panels import (
    GRID_COLUMNS,
    MAX_ROWS,
    ActionResult,
    Button,
    Buttons,
    Cell,
    PanelContent,
    PanelSpec,
    Stat,
    Stats,
    Table,
)
from majakka.log import get_logger

log = get_logger(__name__)

CORE = "_core"  # not a valid plugin id, so it can never clash with one
DASHBOARD = "_dashboard"  # the page; others are in AvailablePanel.page
PANEL_TIMEOUT = 10.0
ACTION_TIMEOUT = 30.0
MAX_PANELS = 100
ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING)
UNSUCCESSFUL = (JobStatus.FAILED, JobStatus.PARTIAL)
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
        height=2,
        refresh_seconds=30,
    ),
    PanelSpec(
        id="jobs",
        title="Recent jobs",
        description="The latest jobs and how they ended.",
        min_width=360,
        width=8,
        height=5,
        refresh_seconds=15,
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
)


class PanelSize(BaseModel):
    """In the units of PanelSpec, but users can also choose halves."""

    width: float = Field(ge=1, le=GRID_COLUMNS, multiple_of=0.5)
    height: float = Field(ge=1, le=MAX_ROWS, multiple_of=0.5)


class Placement(PanelSize):
    """One panel on a user's dashboard, or on the page of a plugin. List order is screen order.
    A panel can be there more than once if its PanelSpec says so."""

    panel: str = Field(max_length=140)  # "<plugin id>/<panel id>"
    title: str = Field(default="", max_length=80)  # in place of the panel's own
    new_row: bool = False  # starts a row, also if it would fit on the one before
    # The values of PanelSpec.settings, as text.
    settings: dict[str, Annotated[str, Field(max_length=500)]] = Field(default_factory=dict)


@dataclass(frozen=True)
class AvailablePanel:
    source: str  # plugin id, or CORE
    source_name: str
    spec: PanelSpec

    @property
    def key(self) -> str:
        return f"{self.source}/{self.spec.id}"

    @property
    def for_dashboard(self) -> bool:
        return self.spec.dashboard and not self.spec.per_host

    @property
    def page(self) -> str:
        """The page of the plugin that it is on. Those of all hosts count as one."""
        return f"{self.source}/hosts" if self.spec.per_host else self.source


class PanelError(Exception):
    """A plugin's panel code failed, timed out, or returned the wrong thing."""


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


class DashboardService:
    def __init__(
        self,
        db: Database,
        plugins: PluginManager,
        inventory: InventoryService,
        audit: AuditLog,
        activity: ActivityLog,
    ) -> None:
        self._db = db
        self._plugins = plugins
        self._inventory = inventory
        self._audit = audit
        self._activity = activity
        self._changing = asyncio.Lock()  # a layout is read, changed and saved as a whole

    # ------------------------------------------------------------------ panels
    def available(self, principal: Principal, page: str = DASHBOARD) -> dict[str, AvailablePanel]:
        """Every panel this user can add to a page: the dashboard, or that of a plugin."""
        found = self.panels(principal).items()
        if page == DASHBOARD:
            return {k: p for k, p in found if p.for_dashboard}
        return {k: p for k, p in found if p.source != CORE and p.page == page}

    def can_change(self, page: str) -> bool:
        """Users can always change their dashboard. The author decides about a plugin's pages."""
        if page == DASHBOARD:
            return True
        plugin = self._plugins.get(page.split("/")[0])
        return plugin is not None and plugin.manifest.customizable

    def panels(self, principal: Principal) -> dict[str, AvailablePanel]:
        """Every panel this user can see, on any page. Plugins that are not loaded have none."""
        found = [AvailablePanel(CORE, "Majakka", s) for s in CORE_PANELS]
        for plugin_id, loaded in self._plugins.plugins.items():
            if principal.can_read(plugin_id):
                m = loaded.instance.manifest
                found += [AvailablePanel(plugin_id, m.long_name, s) for s in m.panels]
        return {p.key: p for p in found}

    async def content(
        self, panel: AvailablePanel, view: dict[str, str] | None = None
    ) -> PanelContent:
        defaults = {f.name: _as_text(f.default) for f in panel.spec.settings}

        async def load() -> Any:
            if panel.source == CORE:
                return await self._core_panel(panel.spec.id)
            plugin = self._plugins.plugins[panel.source].instance
            return await plugin.panel_view(panel.spec.id, defaults | (view or {}))

        content = await self._guard(panel, load, PanelContent, PANEL_TIMEOUT)
        for b in content.buttons():
            if b.action not in panel.spec.actions:
                raise PanelError(f"action {b.action!r} is not in PanelSpec.actions")
        return content

    async def run_action(
        self, panel: AvailablePanel, action: str, params: dict[str, str]
    ) -> ActionResult:
        async def run() -> Any:
            if panel.source == CORE:
                return await self._core_action()
            plugin = self._plugins.plugins[panel.source].instance
            return await plugin.panel_action(panel.spec.id, action, params)

        label = "inventory.refresh"
        if panel.source != CORE:
            m = self._plugins.plugins[panel.source].instance.manifest
            label = m.log_name(action)
        try:
            result = await self._guard(panel, run, ActionResult, ACTION_TIMEOUT)
        except PanelError:
            await self._activity.record(label, success=False, detail={"panel": panel.spec.title})
            raise
        if result.job_id:
            return result  # the job has its own entries, with the hosts
        # Values stay out of the log: core can't know whether one is sensitive.
        detail: dict[str, Any] = {"panel": panel.spec.title}
        if params:
            detail["params"] = sorted(params)
        await self._activity.record(label, success=result.ok, detail=detail)
        return result

    @staticmethod
    async def _guard[T](
        panel: AvailablePanel, call: Callable[[], Awaitable[Any]], expected: type[T], limit: float
    ) -> T:
        """One broken panel must not take the dashboard down."""
        try:
            async with asyncio.timeout(limit):
                result = await call()
        except Exception as exc:
            log.error("panel.failed", panel=panel.key, error=repr(exc))
            raise PanelError(repr(exc)) from exc
        if not isinstance(result, expected):
            raise PanelError(f"returned {type(result).__name__}, not {expected.__name__}")
        return result

    # ------------------------------------------------------------------ layouts
    @staticmethod
    def _default(page: str, available: dict[str, AvailablePanel]) -> list[Placement]:
        """The built-in panels on the dashboard, and all of its panels on a plugin's page."""
        specs = [(k, p.spec) for k, p in available.items() if page != DASHBOARD or p.source == CORE]
        return [Placement(panel=k, width=s.width, height=s.height) for k, s in specs]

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
        if page == DASHBOARD:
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

    async def _log(self, page: str, **detail: Any) -> None:
        if page != DASHBOARD:
            detail["page"] = page
        await self._audit.record("dashboard.edit", **detail)

    async def save_layout(
        self, principal: Principal, placements: list[Placement], page: str = DASHBOARD
    ) -> None:
        self._check_page(page)
        available = self.available(principal, page)
        if len(placements) > MAX_PANELS:
            raise ValueError(f"There can be up to {MAX_PANELS} panels.")
        counts = Counter(p.panel for p in placements)
        if unknown := [k for k in counts if k not in available]:
            raise ValueError(f"These panels are not available: {', '.join(unknown)}")
        if twice := [available[k].spec for k, n in counts.items() if n > 1]:
            if once := [s.title for s in twice if not s.multiple]:
                raise ValueError(f"These panels can only be added once: {', '.join(once)}")
        for p in placements:
            spec = available[p.panel].spec
            p.title = " ".join(p.title.split())
            try:
                p.settings = _checked(spec.settings, p.settings)
            except ValueError as exc:
                raise ValueError(f"{p.title or spec.title}: {exc}") from None
        async with self._changing:
            await self._store(principal, placements, page)
        await self._log(page, panels=len(placements))

    async def add(self, principal: Principal, key: str) -> AvailablePanel:
        """Put a panel at the end of the dashboard, with its usual size and settings."""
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
            layout = await self.layout(principal)
            if not spec.multiple and any(p.panel == key for p in layout):
                raise ValueError(f"{spec.title} is already on your dashboard.")
            if len(layout) >= MAX_PANELS:
                raise ValueError(f"A dashboard has up to {MAX_PANELS} panels.")
            new = Placement(panel=key, width=spec.width, height=spec.height, settings=settings)
            await self._store(principal, [*layout, new])
        await self._log(DASHBOARD, panels=len(layout) + 1)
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
        self, principal: Principal, placements: list[Placement], page: str = DASHBOARD
    ) -> None:
        available = self.available(principal, page)
        saved = await self._saved(principal, page)
        # Panels of a plugin that is off right now come back with it.
        hidden = [p for p in (saved.panels if saved else []) if p["panel"] not in available]
        panels = [*(p.model_dump() for p in placements), *hidden][:MAX_PANELS]
        there = {p.panel for p in placements}
        removed = [p.panel for p in self._default(page, available) if p.panel not in there]
        rec = LayoutRecord(owner=principal.key, page=page, panels=panels, removed=removed)
        async with self._db.session() as s:
            await s.merge(rec)
            await s.commit()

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
    async def _core_panel(self, panel_id: str) -> PanelContent:
        if panel_id == "overview":
            return await self._overview()
        if panel_id == "jobs":
            return await self._recent_jobs()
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

    async def _core_action(self) -> ActionResult:
        await self._inventory.refresh()
        return ActionResult(message=f"Inventory refreshed: {len(self._inventory.all())} host(s).")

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
                            Cell(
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
