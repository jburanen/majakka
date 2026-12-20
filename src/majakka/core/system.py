"""General settings edited on the Settings page: title, session length, log level and
when the hosts are refreshed."""

from __future__ import annotations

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
        self.on_reschedule: Callable[[], None] = lambda: None

    @property
    def title(self) -> str:
        return self.own_title or DEFAULT_TITLE

    @property
    def subtitle(self) -> str:
        return self.own_subtitle or DEFAULT_SUBTITLE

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
    ) -> None:
        """Takes effect at once, for existing sessions too. What is empty gets its default."""
        title, subtitle = _line("title", title), _line("subtitle", subtitle)
        if not 1 <= session_hours <= MAX_SESSION_HOURS:
            raise ValueError(f"Enter a session length from 1 to {MAX_SESSION_HOURS} hours.")
        if log_level not in LEVELS:
            raise ValueError("Choose a log level from the list.")
        host_refresh = check_cron(host_refresh if host_refresh.strip() else DEFAULT_CRON)
        time_zone = check_zone(time_zone or DEFAULT_ZONE)
        old_hours, old_level = self.session_hours, self.log_level
        await self._db.set_setting(SESSION_KEY, session_hours)
        await self._db.set_setting(LOG_KEY, log_level)
        await self._db.set_setting(TITLE_KEY, title)
        await self._db.set_setting(SUBTITLE_KEY, subtitle)
        await self._db.set_setting(REFRESH_KEY, host_refresh)
        await self._db.set_setting(ZONE_KEY, time_zone)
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
        ):
            if new != old:
                await self._audit.record("settings.edit", name, old=old, new=new)


def _line(name: str, value: str) -> str:
    value = " ".join(value.split())
    if len(value) > MAX_TITLE or not value.isprintable():
        raise ValueError(f"Enter a {name} of up to {MAX_TITLE} characters.")
    return value
