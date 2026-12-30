"""Server-rendered web UI (Jinja templates)."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from jinja2.filters import do_filesizeformat
from jinja2.runtime import Context
from markupsafe import Markup
from sqlalchemy import select

from majakka import __version__
from majakka.build import build_commit
from majakka.core.auth.models import Principal, Role
from majakka.core.db import Database, SidebarRecord, TableColumnsRecord
from majakka.core.jobs import job_title
from majakka.core.links import link_runs
from majakka.core.location import read_location
from majakka.core.system import NUMBER_FORMATS, NumberFormat, TimeFormat
from majakka.core.toasts import ALERTS
from majakka.web.categories import Place, by_category, opened, place
from majakka.web.nav import (
    back_to,
    is_account,
    nav_for,
    settings_for,
    settings_section,
    source_site,
)
from majakka.web.security import csrf_token, current_principal, flash_toasts, notices, pop_flashes
from majakka.web.tables import table_columns
from majakka.web.tree import tree

WEB_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=WEB_DIR / "templates")
templates.env.globals["Role"] = Role
templates.env.globals["job_title"] = job_title
templates.env.globals["link_runs"] = link_runs
templates.env.globals["read_location"] = read_location
templates.env.globals["kind_names"] = {
    "ring": "Ring",
    "chart": "Chart",
    "table": "Table",
    "glance": "Glance",
    "form": "Form",
    "text": "Text",
    "diagram": "Diagram",
    "diff": "Comparison",
    "links": "Links",
}
templates.env.globals["commit"] = build_commit()
templates.env.globals["source_site"] = source_site
templates.env.globals["table_columns"] = table_columns
templates.env.globals["repo_url"] = "https://github.com/jburanen/majakka"
# In the asset links, so browsers fetch new styles and scripts after an upgrade.
templates.env.globals["asset_version"] = hashlib.sha256(
    b"".join(f.read_bytes() for f in sorted((WEB_DIR / "static").iterdir()) if f.is_file())
).hexdigest()[:12]
# Set by majakka.js; read here so the sidebar is drawn at the right width at once.
NAV_COOKIE = "majakka_nav"


def utc_time(value: datetime | None) -> str:
    """Timestamps are stored in UTC; SQLite returns them without a timezone.

    Use it only in the title of an element with ``data-local-title``, where
    majakka.js changes it to the browser's time zone. Elsewhere use ``local_time``."""
    if value is None:
        return "-"
    aware = value if value.tzinfo else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def local_time(value: datetime | None, ago: bool = False) -> str:
    """A time that majakka.js shows in the browser's time zone. Without it, it stays in UTC.
    ``ago``: as how long ago it was, in one unit, and then the time: "90 minutes ago, at ..."."""
    text = utc_time(value)
    if value is None:
        return text
    machine = text.removesuffix(" UTC").replace(" ", "T") + "Z"
    if ago:
        return Markup('<time datetime="{}" data-local-time data-ago>at {}</time>').format(
            machine, text
        )
    return Markup('<time datetime="{}" data-local-time>{}</time>').format(machine, text)


def month(value: date) -> str:
    """Short, such as "2027-Jun"."""
    return value.strftime("%Y-%b")


def duration(seconds: int) -> str:
    """Its two largest units, such as "12d 4h"."""
    minutes = seconds // 60
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def _numbers(context: Context) -> NumberFormat:
    found = context.get("numbers")
    return found if isinstance(found, NumberFormat) else NumberFormat()


@pass_context
def number(context: Context, value: Any, group: bool = True) -> str:
    """As the user chose to read numbers. A text stays as it is. ``group=false``: without anything
    between the thousands, for what may be a port or an id."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return str(value)
    return _numbers(context).write(value, group)


@pass_context
def size(context: Context, value: int) -> str:
    """Bytes, such as "1.2 MiB", as the user chose to read numbers."""
    return _numbers(context).marks(do_filesizeformat(value, True))


templates.env.filters["number"] = number
templates.env.filters["size"] = size
templates.env.filters["duration"] = duration
templates.env.filters["month"] = month
templates.env.filters["utc"] = utc_time
templates.env.filters["local_time"] = local_time
templates.env.filters["tree"] = tree


async def column_choices(db: Database, principal: Principal) -> dict[str, dict[str, Any]]:
    """The columns that the user shows or hides, their order, and the sort, for each table. For
    _tables.html."""
    query = select(TableColumnsRecord).where(TableColumnsRecord.owner == principal.key)
    async with db.session() as s:
        found = (await s.execute(query)).scalars()
        return {
            r.table_id: {
                "shown": r.columns,
                "order": r.sequence,
                "sort": r.sort,
                "favorites": r.favorites,
            }
            for r in found
        }


async def render(
    request: Request, template: str, status_code: int = 200, **ctx: Any
) -> HTMLResponse:
    rt = request.app.state.runtime
    principal = await current_principal(request) if rt.auth.setup_complete else None
    show_idp_nudge = bool(
        principal and principal.can_administer() and not await rt.auth.has_external_provider()
    )
    nav, shown, where = [], [], Place(None)
    plugin_view = await rt.system.plugin_view(principal.key) if principal else ""
    if principal:
        async with rt.db.session() as s:
            order = await s.get(SidebarRecord, principal.key)
        switch = rt.plugin_switch
        entries = order.entries if order else None
        shown = nav = nav_for(principal, switch.loaded(), entries, switch.hidden)
        if plugin_view == "categories":
            shown = by_category(nav, entries)
        where = place(nav, shown, request.url.path, opened(request))
    settings_nav = settings_for(principal, request.url.path) if principal else []
    profile = await rt.profiles.of(principal) if principal else None
    look = await rt.system.look(principal.key) if principal else rt.system.default_look
    times = await rt.system.time_format(principal.key) if principal else TimeFormat()
    numbers = await rt.system.number_format(principal.key) if principal else "comma"
    toasts = flash_toasts(request, principal) if principal else []
    return templates.TemplateResponse(
        request,
        template,
        {
            "version": __version__,
            "plugin_icons": rt.plugin_icons.all(),
            "brand": rt.system,  # its title and subtitle
            "look": look,  # dark or light, and the theme colour
            "times": times,  # how the user reads dates and times, for majakka.js
            "numbers": NUMBER_FORMATS[numbers],
            "principal": principal,
            "nav": shown,
            "plugin_view": plugin_view,
            "column_choices": await column_choices(rt.db, principal) if principal else {},
            "here": request.url.path + (f"?{request.url.query}" if request.url.query else ""),
            "back": back_to(nav, request.query_params.get("from", "")),
            "nav_active": where.entry,
            "plugin_tabs": where.tabs,  # the plugins of the category that is open
            "plugin_tab": where.tab,
            "settings_nav": settings_nav,
            "settings_section": settings_section(settings_nav, request.url.path),
            # The heading of the settings pages: those of Majakka, or of the user.
            "settings_title": "User settings" if is_account(request.url.path) else "Settings",
            "profile": profile,  # the name, email and picture of the user
            "org_logo": rt.organization.logo.version if rt.organization.logo else "",
            "nav_collapsed": request.cookies.get(NAV_COOKIE) == "collapsed",
            "flashes": pop_flashes(request),  # signed out: in the page
            "toasts": toasts,
            "alerts": sum(t.level in ALERTS for t in notices(request, principal))
            if principal
            else 0,
            "csrf": csrf_token(request),
            "show_idp_nudge": show_idp_nudge,
            "setup_complete": rt.auth.setup_complete,
            **ctx,
        },
        status_code=status_code,
    )
