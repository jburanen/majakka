"""General settings edited on the Settings page: title, session length, log level, when the
hosts are refreshed, and the look of Majakka for all users."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime

from majakka.config import Settings
from majakka.core.db import Database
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
        self.mode = DEFAULT_MODE
        self.accent = DEFAULT_ACCENT
        self.on_reschedule: Callable[[], None] = lambda: None

    @property
    def title(self) -> str:
        return self.own_title or DEFAULT_TITLE

    @property
    def subtitle(self) -> str:
        return self.own_subtitle or DEFAULT_SUBTITLE

    @property
    def theme(self) -> str:
        """For <html data-theme>."""
        return self.mode

    @property
    def theme_style(self) -> str:
        """For <html style>: the theme colour, and a text colour to write on it. On light pages
        it is darker, so that text in it can be read."""
        shown = self.accent if self.mode == "dark" else _darker(self.accent, 0.72)
        return f"--accent: {shown}; --on-accent: {_on(shown)};"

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
        mode: str = "",
        accent: str = "",
    ) -> None:
        """Takes effect at once, for existing sessions too. What is empty gets its default."""
        title, subtitle = _line("title", title), _line("subtitle", subtitle)
        if not 1 <= session_hours <= MAX_SESSION_HOURS:
            raise ValueError(f"Enter a session length from 1 to {MAX_SESSION_HOURS} hours.")
        if log_level not in LEVELS:
            raise ValueError("Choose a log level from the list.")
        host_refresh = check_cron(host_refresh if host_refresh.strip() else DEFAULT_CRON)
        time_zone = check_zone(time_zone or DEFAULT_ZONE)
        mode = check_mode(mode or DEFAULT_MODE)
        accent = check_accent(accent or DEFAULT_ACCENT)
        old_hours, old_level = self.session_hours, self.log_level
        await self._db.set_setting(SESSION_KEY, session_hours)
        await self._db.set_setting(LOG_KEY, log_level)
        await self._db.set_setting(TITLE_KEY, title)
        await self._db.set_setting(SUBTITLE_KEY, subtitle)
        await self._db.set_setting(REFRESH_KEY, host_refresh)
        await self._db.set_setting(ZONE_KEY, time_zone)
        await self._db.set_setting(MODE_KEY, mode)
        await self._db.set_setting(ACCENT_KEY, accent)
        old_mode, old_accent = self.mode, self.accent
        self.mode, self.accent = mode, accent
        old_refresh, old_zone = self.host_refresh, self.time_zone
        self.host_refresh, self.time_zone = host_refresh, time_zone
        if (host_refresh, time_zone) != (old_refresh, old_zone):
            self.on_reschedule()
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
            ("Dark or light", old_mode, mode),
            ("Theme colour", old_accent, accent),
        ):
            if new != old:
                await self._audit.record("settings.edit", name, old=old, new=new)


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
