"""General settings edited on the Settings page: session length and log level."""

from __future__ import annotations

from majakka.config import Settings
from majakka.core.audit import AuditLog
from majakka.core.db import Database
from majakka.log import DEFAULT_LEVEL, LEVELS, get_logger, set_level

log = get_logger(__name__)

SESSION_KEY = "session_hours"
LOG_KEY = "log_level"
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

    @property
    def session_seconds(self) -> int:
        return self.session_hours * 3600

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

    async def save(self, session_hours: int, log_level: str) -> None:
        """Takes effect at once, for existing sessions too."""
        if not 1 <= session_hours <= MAX_SESSION_HOURS:
            raise ValueError(f"Enter a session length from 1 to {MAX_SESSION_HOURS} hours.")
        if log_level not in LEVELS:
            raise ValueError("Choose a log level from the list.")
        old_hours, old_level = self.session_hours, self.log_level
        await self._db.set_setting(SESSION_KEY, session_hours)
        await self._db.set_setting(LOG_KEY, log_level)
        self.session_hours, self.log_level = session_hours, log_level
        set_level(log_level)
        if session_hours != old_hours:
            await self._audit.record(
                "settings.changed", "Session length (hours)", old=old_hours, new=session_hours
            )
        if log_level != old_level:
            await self._audit.record("settings.changed", "Log level", old=old_level, new=log_level)
