"""A plugin's cache: ``ctx.cache``. Part of the public plugin API.

For data that can be read again from where it came from, such as a list of installed
packages. It survives a restart, but Majakka may delete entries: never keep the only
copy of something here, and never a secret.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class CacheEntry:
    value: Any
    updated_at: datetime  # UTC


class PluginCache(Protocol):
    """Each plugin has its own. Values are whatever JSON can hold."""

    async def get(self, key: str) -> CacheEntry | None: ...

    async def set(self, key: str, value: Any) -> None:
        """Raises ValueError if the key or value is not allowed, or the cache is full."""

    async def delete(self, key: str) -> None: ...

    async def keys(self) -> list[str]: ...


class MemoryCache:
    """Used where there is no database, such as in a plugin's own tests."""

    def __init__(self) -> None:
        self._entries: dict[str, CacheEntry] = {}

    async def get(self, key: str) -> CacheEntry | None:
        return self._entries.get(key)

    async def set(self, key: str, value: Any) -> None:
        self._entries[key] = CacheEntry(value, datetime.now(UTC))

    async def delete(self, key: str) -> None:
        self._entries.pop(key, None)

    async def keys(self) -> list[str]:
        return sorted(self._entries)
