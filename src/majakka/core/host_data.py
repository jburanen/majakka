"""The data points that plugins report about hosts, see plugins/data.py.

Each plugin's last report for each host is kept, also across restarts: it is what the plugin
found when it last read the host. Only plugins that use a host now count for it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from sqlalchemy import delete, select

from majakka.core.db import Database, HostDataRecord
from majakka.core.models import Host
from majakka.core.plugins.data import DataPoint
from majakka.log import get_logger

log = get_logger("majakka.host_data")


class HostData:
    def __init__(
        self,
        db: Database,
        declared: Callable[[str], list[DataPoint]],
        users: Callable[[Host], list[str]],
    ) -> None:
        """``declared``: the data points that a plugin says it reports. ``users``: the ids of the
        plugins that use a host now."""
        self._db = db
        self._declared = declared
        self._users = users
        self._values: dict[tuple[str, str], dict[str, int]] = {}  # (host id, plugin id)
        self._saves: set[asyncio.Task[None]] = set()
        self._saving = asyncio.Lock()

    async def load(self) -> None:
        async with self._db.session() as s:
            for rec in (await s.execute(select(HostDataRecord))).scalars():
                points = {
                    k: v for k, v in rec.values.items() if k in DataPoint.__members__.values()
                }
                self._values[rec.host_id, rec.plugin_id] = points

    async def stop(self) -> None:
        await asyncio.gather(*self._saves)

    async def report(self, plugin_id: str, host: Host, values: Mapping[DataPoint, int]) -> None:
        """All values of the plugin for the host. Those it leaves out are no longer known."""
        allowed = set(self._declared(plugin_id))
        for point, value in values.items():
            if point not in allowed:
                raise ValueError(f"{point} is not in the manifest's enriches")
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{point} needs a whole number from 0")
        found = {DataPoint(p).value: v for p, v in values.items()}
        key = (host.id, plugin_id)
        if self._values.get(key) == found:
            return
        if found:
            self._values[key] = found
        else:
            self._values.pop(key, None)
        task = asyncio.create_task(self._write(key))
        self._saves.add(task)
        task.add_done_callback(self._saves.discard)

    def values(self, host: Host) -> dict[str, int]:
        """The sums of what the plugins that use the host now reported."""
        found: dict[str, int] = {}
        for plugin_id in self._users(host):
            for point, value in self._values.get((host.id, plugin_id), {}).items():
                found[point] = found.get(point, 0) + value
        return found

    def of_plugin(self, plugin_id: str, hosts: list[Host]) -> dict[DataPoint, tuple[int, int]]:
        """For each data point the plugin reports: on how many of these hosts, and the sum."""
        found = {p: (0, 0) for p in self._declared(plugin_id)}
        for host in hosts:
            for point, value in self._values.get((host.id, plugin_id), {}).items():
                if (p := DataPoint(point)) in found:
                    count, total = found[p]
                    found[p] = (count + 1, total + value)
        return found

    async def forget(self, host_id: str) -> None:
        """A host that was removed."""
        for key in [k for k in self._values if k[0] == host_id]:
            del self._values[key]
        async with self._saving, self._db.session() as s:
            await s.execute(delete(HostDataRecord).where(HostDataRecord.host_id == host_id))
            await s.commit()

    async def _write(self, key: tuple[str, str]) -> None:
        try:
            async with self._saving, self._db.session() as s:
                value = self._values.get(key)  # as it is now: saves may be late
                if value is not None:
                    now = datetime.now(UTC)
                    await s.merge(
                        HostDataRecord(
                            host_id=key[0], plugin_id=key[1], values=value, updated_at=now
                        )
                    )
                elif (rec := await s.get(HostDataRecord, key)) is not None:
                    await s.delete(rec)
                await s.commit()
        except Exception as exc:  # noqa: BLE001 - still known until a restart
            log.error("host_data.not_saved", host=key[0], plugin=key[1], error=repr(exc))
