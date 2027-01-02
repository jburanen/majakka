"""General settings edited on the Settings page: title, session length, log level, when the
hosts are refreshed and pinged, where maps get their tiles, and the look of Majakka for all
users."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from majakka.config import Settings
from majakka.core.db import Database, PreferenceRecord
from majakka.core.logbook import AuditLog
from majakka.core.schedule import (
    DEFAULT_CRON,
    DEFAULT_ZONE,
    check_cron,
    check_zone,
    next_run,
)
from majakka.log import DEFAULT_LEVEL, LEVELS, get_logger, set_level

log = get_logger(__name__)

SESSION_KEY = "session_hours"
LOG_KEY = "log_level"
TITLE_KEY = "title"
SUBTITLE_KEY = "subtitle"
REFRESH_KEY = "host_refresh"
ZONE_KEY = "time_zone"
PING_KEY = "ping_interval"
# Seconds between pings of the hosts that ask for them, and how the choice is shown. 0: none.
PING_INTERVALS = {60: "1m", 300: "5m", 3600: "1h", 0: "Disabled for all hosts"}
DEFAULT_PING = 60
STYLE_KEY = "map_style"
# What maps show below the hosts: the pictures of a tile server, or outlines of countries and
# states that come with Majakka (web/static/map/outlines.json), which need no internet.
MAP_STYLES = {"tiles": "Tile server", "outlines": "Outlines"}
DEFAULT_STYLE = "tiles"
TILES_KEY = "map_tiles"
# Where the browser gets the pictures of the map: OpenStreetMap, unless one of the user's own.
DEFAULT_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
MAX_TILES = 300
RELEASES_KEY = "os_releases_on"  # whether to look for newer versions of the OS of hosts
SWITCH = {"on": "On", "off": "Off"}
UPDATES_KEY = "plugin_updates_on"  # whether to look for updates of imported plugins
MODE_KEY = "theme"  # dark or light
ACCENT_KEY = "accent"  # the theme colour, as #rrggbb
MODES = {"dark": "Dark", "light": "Light"}
DEFAULT_MODE = "dark"
# The colours offered to click. Any other is entered as hex.
ACCENTS = {
    "#f5b841": "Amber",
    "#4c8dff": "Blue",
    "#2ec4b6": "Teal",
    "#4ade80": "Green",
    "#a78bfa": "Violet",
    "#f472b6": "Pink",
}
DEFAULT_ACCENT = "#f5b841"
DEFAULT_TITLE = "Majakka"
DEFAULT_SUBTITLE = "MAH-yahk-kah"
MAX_TITLE = 40  # characters, also for the subtitle
DEFAULT_SESSION_HOURS = 8
MAX_SESSION_HOURS = 720  # 30 days
_OLD_LEVELS = {"WARN": "WARNING", "CRITICAL": "ERROR", "FATAL": "ERROR"}


@dataclass(frozen=True)
class Look:
    """Dark or light, and the theme colour: of one user, or the default for all."""

    mode: str = DEFAULT_MODE
    accent: str = DEFAULT_ACCENT

    @property
    def theme(self) -> str:
        """For <html data-theme>."""
        return self.mode

    @property
    def style(self) -> str:
        """For <html style>: the theme colour, and a text colour to write on it. On light pages
        it is darker, so that text in it can be read."""
        shown = self.accent if self.mode == "dark" else _darker(self.accent, 0.72)
        return f"--accent: {shown}; --on-accent: {_on(shown)};"


LOOK = "look"  # in PreferenceRecord.values: {"mode": ..., "accent": ...}

# How a user reads dates and times, with an example of each. majakka.js writes them.
DATE_FORMATS = {
    "iso": "2026-12-31",
    "dots": "31.12.2026",
    "day-first": "31/12/2026",
    "month-first": "12/31/2026",
    "day-name": "31 Dec 2026",
    "month-name": "Dec 31, 2026",
}
CLOCKS = {"24": "24 hours (17:05:09)", "12": "12 hours (5:05:09 PM)"}


@dataclass(frozen=True)
class TimeFormat:
    """How one user reads dates and times: keys of DATE_FORMATS and CLOCKS."""

    date: str = "iso"
    clock: str = "24"


TIME_FORMAT = "time_format"  # in PreferenceRecord.values: {"date": ..., "clock": ...}


@dataclass(frozen=True)
class NumberFormat:
    """How one user reads numbers: what is between the thousands, and before the decimals."""

    group: str = ","
    decimal: str = "."

    def write(self, value: int | float, group: bool = True) -> str:
        """Without ``group``, for what may be no amount, such as a port or an id: 8080."""
        text = f"{value:,}" if group else str(value)
        return self.marks(text)

    def marks(self, text: str) -> str:
        """The same number, written the usual way at first: "1,234.5"."""
        return text.translate({ord(","): self.group, ord("."): self.decimal})


# By name, as in the preferences. The space is a narrow one that does not break the line.
NUMBER_FORMATS = {
    "comma": NumberFormat(),
    "dot": NumberFormat(".", ","),
    "space": NumberFormat("\u202f", ","),
    "apostrophe": NumberFormat("\u2019", "."),
    "none": NumberFormat("", "."),
}
NUMBER_FORMAT = "number_format"  # in PreferenceRecord.values: one of NUMBER_FORMATS


def check_number_format(value: str) -> str:
    """Raises ValueError with a message for the user."""
    if value not in NUMBER_FORMATS:
        raise ValueError("Choose one of the number formats.")
    return value


PLUGIN_VIEW = "plugin_view"  # in PreferenceRecord.values: one of PLUGIN_VIEWS
# What the sidebar has for plugins: each of them, or what they are for (web/categories.py).
PLUGIN_VIEWS = {"list": "List", "categories": "Categories"}


def check_plugin_view(value: str) -> str:
    """Raises ValueError with a message for the user."""
    if value not in PLUGIN_VIEWS:
        raise ValueError("Choose a list or categories for the plugins in the sidebar.")
    return value


def check_time_format(date: str, clock: str) -> TimeFormat:
    """Raises ValueError with a message for the user."""
    if date not in DATE_FORMATS:
        raise ValueError("Choose one of the date formats.")
    if clock not in CLOCKS:
        raise ValueError("Choose a 24-hour or a 12-hour clock.")
    return TimeFormat(date, clock)


class SystemSettings:
    def __init__(self, db: Database, audit: AuditLog, configured: Settings) -> None:
        self._db = db
        self._audit = audit
        self._configured = configured
        self.session_hours = DEFAULT_SESSION_HOURS
        self.log_level = DEFAULT_LEVEL
        self.own_title = ""  # "": the default
        self.own_subtitle = ""
        self.host_refresh = DEFAULT_CRON  # crontab, in time_zone
        self.time_zone = DEFAULT_ZONE
        self.ping_interval = DEFAULT_PING  # seconds, 0: no host is pinged
        self.map_style = DEFAULT_STYLE
        self.map_tiles = DEFAULT_TILES
        self.os_releases = True  # see core/os_releases.py
        self.plugin_updates = True  # see core/plugin_updates.py
        self.mode = DEFAULT_MODE
        self.accent = DEFAULT_ACCENT
        self.on_reschedule: Callable[[], None] = lambda: None
        self.on_ping_change: Callable[[], None] = lambda: None

    @property
    def title(self) -> str:
        return self.own_title or DEFAULT_TITLE

    @property
    def subtitle(self) -> str:
        return self.own_subtitle or DEFAULT_SUBTITLE

    @property
    def default_look(self) -> Look:
        """For users who chose none, and pages before signing in."""
        return Look(self.mode, self.accent)

    async def preference(self, owner: str, name: str) -> Any:
        """Something the user chose for themselves, by its name in PreferenceRecord.values, or
        None."""
        async with self._db.session() as s:
            rec = await s.get(PreferenceRecord, owner)
        return (rec.values if rec else {}).get(name)

    async def save_preference(self, owner: str, name: str, value: Any) -> None:
        """For this user only. Check the value first."""
        async with self._db.session() as s, s.begin():
            rec = await s.get(PreferenceRecord, owner)
            values = rec.values if rec else {}
            if values.get(name) != value:
                await s.merge(PreferenceRecord(owner=owner, values={**values, name: value}))

    async def look(self, owner: str) -> Look:
        """What the user chose, or the default for all."""
        async with self._db.session() as s:
            rec = await s.get(PreferenceRecord, owner)
        own = (rec.values if rec else {}).get(LOOK)
        if not isinstance(own, dict):
            return self.default_look
        try:
            return Look(check_mode(str(own.get("mode"))), check_accent(str(own.get("accent"))))
        except ValueError:
            return self.default_look

    async def save_look(self, owner: str, mode: str, accent: str) -> Look:
        """For this user only. Raises ValueError with a message for the user."""
        look = Look(check_mode(mode), check_accent(accent))
        async with self._db.session() as s, s.begin():
            rec = await s.get(PreferenceRecord, owner)
            values = {
                **(rec.values if rec else {}),
                LOOK: {"mode": look.mode, "accent": look.accent},
            }
            await s.merge(PreferenceRecord(owner=owner, values=values))
        return look

    async def time_format(self, owner: str) -> TimeFormat:
        """What the user chose, or the default."""
        own = await self.preference(owner, TIME_FORMAT)
        if not isinstance(own, dict):
            return TimeFormat()
        try:
            return check_time_format(str(own.get("date")), str(own.get("clock")))
        except ValueError:
            return TimeFormat()

    async def save_time_format(self, owner: str, chosen: TimeFormat) -> None:
        """For this user only. Check it first, with check_time_format()."""
        if chosen != await self.time_format(owner):
            value = {"date": chosen.date, "clock": chosen.clock}
            await self.save_preference(owner, TIME_FORMAT, value)

    async def number_format(self, owner: str) -> str:
        """What the user chose, one of NUMBER_FORMATS, or the default."""
        own = await self.preference(owner, NUMBER_FORMAT)
        return own if own in NUMBER_FORMATS else "comma"

    async def save_number_format(self, owner: str, value: str) -> None:
        """For this user only. Raises ValueError with a message for the user."""
        if check_number_format(value) != await self.number_format(owner):
            await self.save_preference(owner, NUMBER_FORMAT, value)

    async def plugin_view(self, owner: str) -> str:
        """What the user chose, one of PLUGIN_VIEWS, or the default."""
        own = await self.preference(owner, PLUGIN_VIEW)
        return own if own in PLUGIN_VIEWS else "list"

    async def save_plugin_view(self, owner: str, value: str) -> None:
        """For this user only. Raises ValueError with a message for the user."""
        if check_plugin_view(value) != await self.plugin_view(owner):
            await self.save_preference(owner, PLUGIN_VIEW, value)

    async def save_default_look(self, look: Look, actor: str) -> None:
        """For all users who chose none themselves."""
        old = self.default_look
        await self._db.set_setting(MODE_KEY, look.mode)
        await self._db.set_setting(ACCENT_KEY, look.accent)
        self.mode, self.accent = look.mode, look.accent
        for name, before, after in (
            ("Dark or light", old.mode, look.mode),
            ("Theme colour", old.accent, look.accent),
        ):
            if after != before:
                await self._audit.record("settings.edit", name, old=before, new=after, actor=actor)

    @property
    def session_seconds(self) -> int:
        return self.session_hours * 3600

    def next_host_refresh(self) -> datetime:
        return next_run(self.host_refresh, self.time_zone, datetime.now(UTC))

    async def load(self) -> None:
        hours = await self._db.get_setting(SESSION_KEY)
        level = await self._db.get_setting(LOG_KEY)
        # Not saved yet: take over the environment variable or config file, once.
        old_hours, old_level = self._configured.session_hours, self._configured.log_level
        if hours is None and old_hours is not None:
            hours = min(max(old_hours, 1), MAX_SESSION_HOURS)
            await self._db.set_setting(SESSION_KEY, hours)
            log.info("settings.imported", setting=SESSION_KEY, value=hours)
        if level is None and old_level is not None:
            level = old_level.strip().upper()
            level = _OLD_LEVELS.get(level, level)
            if level not in LEVELS:
                log.warning("settings.import_failed", setting=LOG_KEY, using=DEFAULT_LEVEL)
                level = DEFAULT_LEVEL
            await self._db.set_setting(LOG_KEY, level)
            log.info("settings.imported", setting=LOG_KEY, value=level)
        self.session_hours = DEFAULT_SESSION_HOURS if hours is None else int(hours)
        self.log_level = DEFAULT_LEVEL if level is None else str(level)
        set_level(self.log_level)
        self.own_title = str(await self._db.get_setting(TITLE_KEY, ""))
        self.own_subtitle = str(await self._db.get_setting(SUBTITLE_KEY, ""))
        self.host_refresh = await self._checked(REFRESH_KEY, DEFAULT_CRON, check_cron)
        self.time_zone = await self._checked(ZONE_KEY, DEFAULT_ZONE, check_zone)
        ping = await self._checked(PING_KEY, str(DEFAULT_PING), lambda v: str(check_ping(v)))
        self.ping_interval = int(ping)
        self.map_style = await self._checked(STYLE_KEY, DEFAULT_STYLE, check_style)
        self.map_tiles = await self._checked(TILES_KEY, DEFAULT_TILES, check_tiles)
        self.os_releases = await self._checked(RELEASES_KEY, "on", check_switch) == "on"
        self.plugin_updates = await self._checked(UPDATES_KEY, "on", check_switch) == "on"
        self.mode = await self._checked(MODE_KEY, DEFAULT_MODE, check_mode)
        self.accent = await self._checked(ACCENT_KEY, DEFAULT_ACCENT, check_accent)

    async def _checked(self, key: str, default: str, check: Callable[[str], str]) -> str:
        """A saved value, or the default if this version does not accept it."""
        try:
            return check(str(await self._db.get_setting(key, default)))
        except ValueError:
            log.warning("settings.not_valid", setting=key, using=default)
            return default

    async def save(
        self,
        session_hours: int,
        log_level: str,
        title: str = "",
        subtitle: str = "",
        host_refresh: str = "",
        time_zone: str = "",
        ping_interval: int | str = DEFAULT_PING,
        map_tiles: str = "",
        map_style: str = DEFAULT_STYLE,
        os_releases: str = "on",
        plugin_updates: str = "on",
    ) -> None:
        """Takes effect at once, for existing sessions too. What is empty gets its default."""
        title, subtitle = _line("title", title), _line("subtitle", subtitle)
        if not 1 <= session_hours <= MAX_SESSION_HOURS:
            raise ValueError(f"Enter a session length from 1 to {MAX_SESSION_HOURS} hours.")
        if log_level not in LEVELS:
            raise ValueError("Choose a log level from the list.")
        host_refresh = check_cron(host_refresh if host_refresh.strip() else DEFAULT_CRON)
        time_zone = check_zone(time_zone or DEFAULT_ZONE)
        ping_interval = check_ping(ping_interval)
        map_style = check_style(map_style or DEFAULT_STYLE)
        map_tiles = check_tiles(map_tiles.strip() or DEFAULT_TILES)
        os_releases = check_switch(os_releases)
        plugin_updates = check_switch(plugin_updates)
        old_hours, old_level = self.session_hours, self.log_level
        await self._db.set_setting(SESSION_KEY, session_hours)
        await self._db.set_setting(LOG_KEY, log_level)
        await self._db.set_setting(TITLE_KEY, title)
        await self._db.set_setting(SUBTITLE_KEY, subtitle)
        await self._db.set_setting(REFRESH_KEY, host_refresh)
        await self._db.set_setting(ZONE_KEY, time_zone)
        await self._db.set_setting(PING_KEY, ping_interval)
        await self._db.set_setting(STYLE_KEY, map_style)
        await self._db.set_setting(TILES_KEY, map_tiles)
        await self._db.set_setting(RELEASES_KEY, os_releases)
        await self._db.set_setting(UPDATES_KEY, plugin_updates)
        old_releases, self.os_releases = self.os_releases, os_releases == "on"
        old_updates, self.plugin_updates = self.plugin_updates, plugin_updates == "on"
        old_ping, self.ping_interval = self.ping_interval, ping_interval
        if ping_interval != old_ping:
            self.on_ping_change()
            await self._audit.record(
                "settings.edit",
                "Host ping interval",
                old=PING_INTERVALS[old_ping],
                new=PING_INTERVALS[ping_interval],
            )
        old_refresh, old_zone = self.host_refresh, self.time_zone
        self.host_refresh, self.time_zone = host_refresh, time_zone
        if (host_refresh, time_zone) != (old_refresh, old_zone):
            self.on_reschedule()
        old_style, self.map_style = self.map_style, map_style
        old_tiles, self.map_tiles = self.map_tiles, map_tiles
        old_title, old_subtitle = self.title, self.subtitle
        self.own_title, self.own_subtitle = title, subtitle
        self.session_hours, self.log_level = session_hours, log_level
        set_level(log_level)
        if session_hours != old_hours:
            await self._audit.record(
                "settings.edit", "Session length (hours)", old=old_hours, new=session_hours
            )
        if log_level != old_level:
            await self._audit.record("settings.edit", "Log level", old=old_level, new=log_level)
        for name, old, new in (
            ("Title", old_title, self.title),
            ("Subtitle", old_subtitle, self.subtitle),
            ("Host refresh", old_refresh, host_refresh),
            ("Time zone", old_zone, time_zone),
            ("Map", MAP_STYLES[old_style], MAP_STYLES[map_style]),
            ("Map tiles", old_tiles, map_tiles),
            ("New OS versions", SWITCH["on" if old_releases else "off"], SWITCH[os_releases]),
            ("Plugin updates", SWITCH["on" if old_updates else "off"], SWITCH[plugin_updates]),
        ):
            if new != old:
                await self._audit.record("settings.edit", name, old=old, new=new)


def check_switch(value: str) -> str:
    """One of SWITCH. Raises ValueError."""
    if value not in SWITCH:
        raise ValueError("Choose on or off.")
    return value


def check_style(value: str) -> str:
    """One of MAP_STYLES. Raises ValueError."""
    if value not in MAP_STYLES:
        raise ValueError("Choose what maps show: a tile server or outlines.")
    return value


def check_tiles(value: str) -> str:
    """The address of a map's tiles, with {z}, {x} and {y} in it. Raises ValueError."""
    value = value.strip()
    if (
        len(value) > MAX_TILES
        or not value.isprintable()
        or not re.fullmatch(r"https?://[^\s\"'<>]+", value)
        or not all(part in value for part in ("{z}", "{x}", "{y}"))
    ):
        raise ValueError(
            "Enter the address of the map tiles, starting with https:// and with {z}, {x} and "
            "{y} in it."
        )
    return value


def check_ping(value: int | str) -> int:
    """Seconds between pings, one of PING_INTERVALS. Raises ValueError."""
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        seconds = -1
    if seconds not in PING_INTERVALS:
        raise ValueError("Choose how often to ping the hosts.")
    return seconds


def check_mode(value: str) -> str:
    if value not in MODES:
        raise ValueError("Choose dark or light.")
    return value


def check_accent(value: str) -> str:
    """As #rrggbb, in lower case. Raises ValueError."""
    value = value.strip().lower()
    value = value if value.startswith("#") else f"#{value}"
    if re.fullmatch(r"#[0-9a-f]{3}", value):
        value = "#" + "".join(c * 2 for c in value[1:])
    if not re.fullmatch(r"#[0-9a-f]{6}", value):
        raise ValueError("Enter the theme colour as hex, such as #f5b841.")
    return value


def _rgb(colour: str) -> tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def _darker(colour: str, factor: float) -> str:
    return "#" + "".join(f"{round(c * factor):02x}" for c in _rgb(colour))


def _on(colour: str) -> str:
    """Near-black or white, whichever can be read better on the colour."""

    def linear(c: int) -> float:
        s = c / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in _rgb(colour))
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    # Contrast with white (1.0) against with near-black (#1b1300, about 0.007).
    return "#1b1300" if (lum + 0.05) / 0.057 >= 1.05 / (lum + 0.05) else "#ffffff"


def _line(name: str, value: str) -> str:
    value = " ".join(value.split())
    if len(value) > MAX_TITLE or not value.isprintable():
        raise ValueError(f"Enter a {name} of up to {MAX_TITLE} characters.")
    return value
