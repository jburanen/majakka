"""The caches of plugins, in the database. See ``core/plugins/cache.py`` for the API."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import CursorResult, delete, func, select

from majakka.core.db import Database, PluginCacheRecord
from majakka.core.plugins.cache import CacheEntry
from majakka.log import get_logger

log = get_logger(__name__)

MAX_KEY = 200  # characters
MAX_ENTRY = 4_000_000  # bytes, as JSON
MAX_TOTAL = 100_000_000  # bytes for each plugin
MAX_AGE_DAYS = 90  # entries not written for so long belong to something that is gone


class DatabaseCache:
    """One plugin's part."""

    def __init__(self, db: Database, plugin_id: str) -> None:
        self._db = db
        self._plugin_id = plugin_id

    async def get(self, key: str) -> CacheEntry | None:
        async with self._db.session() as s:
            rec = await s.get(PluginCacheRecord, (self._plugin_id, key))
        if rec is None:
            return None
        at = rec.updated_at  # SQLite returns it without a time zone
        return CacheEntry(rec.value, at if at.tzinfo else at.replace(tzinfo=UTC))

    async def set(self, key: str, value: Any) -> None:
        if not 0 < len(key) <= MAX_KEY:
            raise ValueError(f"a cache key has 1 to {MAX_KEY} characters")
        try:
            size = len(json.dumps(value))
        except TypeError as exc:
            raise ValueError(f"the value does not fit in JSON: {exc}") from exc
        if size > MAX_ENTRY:
            raise ValueError(f"the value is too large for the cache ({size} bytes)")
        m = PluginCacheRecord
        async with self._db.session() as s:
            others = select(func.sum(m.size)).where(m.plugin_id == self._plugin_id, m.key != key)
            if (await s.scalar(others) or 0) + size > MAX_TOTAL:
                raise ValueError("the plugin's cache is full")
            await s.merge(
                m(
                    plugin_id=self._plugin_id,
                    key=key,
                    value=value,
                    size=size,
                    updated_at=datetime.now(UTC),
                )
            )
            await s.commit()

    async def delete(self, key: str) -> None:
        m = PluginCacheRecord
        async with self._db.session() as s:
            await s.execute(delete(m).where(m.plugin_id == self._plugin_id, m.key == key))
            await s.commit()

    async def keys(self) -> list[str]:
        m = PluginCacheRecord
        async with self._db.session() as s:
            found = await s.execute(
                select(m.key).where(m.plugin_id == self._plugin_id).order_by(m.key)
            )
            return list(found.scalars())


async def purge(db: Database) -> None:
    """Delete what no plugin has written for a long time."""
    cutoff = datetime.now(UTC) - timedelta(days=MAX_AGE_DAYS)
    async with db.session() as s:
        result = await s.execute(
            delete(PluginCacheRecord).where(PluginCacheRecord.updated_at < cutoff)
        )
        await s.commit()
    if isinstance(result, CursorResult) and result.rowcount:
        log.info("plugin_cache.purged", entries=result.rowcount)
