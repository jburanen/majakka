"""The data points that plugins report about hosts, see plugins/data.py.

What a plugin knows about the backups of an item, such as a virtual machine, counts for the host
that the item is, although the plugin does not use that host: see LinkedItem.backups. That is not
stored, but asked for again: when a plugin has done something, when hosts change, and now and then.

Each plugin's last report for each host is kept, also across restarts: it is what the plugin
found when it last read the host. Only plugins that use a host now count for it, and only the data
points that users did not turn off for the plugin.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import UTC, datetime

from sqlalchemy import delete, select

from majakka.core.db import Database, HostDataRecord
from majakka.core.impact import ItemBackups
from majakka.core.logbook import AuditLog
from majakka.core.models import Host
from majakka.core.plugins.data import DataPoint
from majakka.log import get_logger

log = get_logger("majakka.host_data")
SETTING = "host_data_off"  # plugin id -> the data points that are not used, or ALL
ALL = "*"
LINKED_SECONDS = 600  # between two looks at the linked items, if nothing else happens


class HostData:
    def __init__(
        self,
        db: Database,
        audit: AuditLog,
        declared: Callable[[str], list[DataPoint]],
        users: Callable[[Host], list[str]],
    ) -> None:
        """``declared``: the data points that a plugin says it reports. ``users``: the ids of the
        plugins that use a host now."""
        self._db = db
        self._audit = audit
        self._off: dict[str, list[str]] = {}
        self._declared = declared
        self._users = users
        self._values: dict[tuple[str, str], dict[str, int]] = {}  # (host id, plugin id)
        self._saves: set[asyncio.Task[None]] = set()
        self._saving = asyncio.Lock()
        self._linked: list[ItemBackups] = []
        self.linked_backups: Callable[[], Awaitable[list[ItemBackups]]] | None = None
        self._look = asyncio.Event()
        self._looking: asyncio.Task[None] | None = None

    async def load(self) -> None:
        self._off = dict(await self._db.get_setting(SETTING, {}))
        async with self._db.session() as s:
            for rec in (await s.execute(select(HostDataRecord))).scalars():
                points = {
                    k: v for k, v in rec.values.items() if k in DataPoint.__members__.values()
                }
                self._values[rec.host_id, rec.plugin_id] = points

    def start(self) -> None:
        self._looking = asyncio.create_task(self._keep_looking())

    def look_soon(self) -> None:
        """The items on hosts, or the hosts themselves, may have changed."""
        self._look.set()

    async def _keep_looking(self) -> None:
        while True:
            self._look.clear()
            try:
                await self.look()
            except Exception as exc:  # noqa: BLE001 - try again next time
                log.error("host_data.linked_failed", error=repr(exc))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(LINKED_SECONDS):
                    await self._look.wait()

    async def look(self) -> None:
        if self.linked_backups:
            self._linked = await self.linked_backups()

    async def stop(self) -> None:
        if self._looking is not None:
            self._looking.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._looking
            self._looking = None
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

    def _known(self, host: Host) -> dict[str, dict[str, int]]:
        """What each plugin says about the host: those that use it, and those that use the host on
        which it is an item, such as a virtual machine."""
        found = {p: dict(self._values.get((host.id, p), {})) for p in self._users(host)}
        for b in self._linked:
            if b.host_id == host.id and self._counts(b):
                points = found.setdefault(b.plugin_id, {})
                points[DataPoint.BACKUPS.value] = points.get(DataPoint.BACKUPS.value, 0) + b.count
        return found

    def _counts(self, b: ItemBackups) -> bool:
        declared = DataPoint.BACKUPS in self._declared(b.plugin_id)
        return declared and (b.place is None or b.plugin_id in self._users(b.place))

    def values(self, host: Host) -> dict[str, int]:
        """The sums of what the plugins know about the host."""
        found: dict[str, int] = {}
        for plugin_id, points in self._known(host).items():
            off = self._off.get(plugin_id, [])
            if ALL in off:
                continue
            for point, value in points.items():
                if point not in off:
                    found[point] = found.get(point, 0) + value
        return found

    def reports(self, host: Host) -> list[tuple[DataPoint, str, int, bool]]:
        """What the plugins know about the host: each data point, the plugin, its
        value, and whether it is used."""
        found = []
        for plugin_id, known in self._known(host).items():
            used, points = self.used(plugin_id)
            for point, value in known.items():
                p = DataPoint(point)
                found.append((p, plugin_id, value, used and p in points))
        order = list(DataPoint)
        return sorted(found, key=lambda r: (order.index(r[0]), r[1]))

    def of_plugin(self, plugin_id: str, hosts: list[Host]) -> dict[DataPoint, tuple[int, int]]:
        """For each data point the plugin reports: on how many of these hosts, and of those that are
        items on them, and the sum."""
        found = {p: (0, 0) for p in self._declared(plugin_id)}
        for host in hosts:
            for point, value in self._values.get((host.id, plugin_id), {}).items():
                if (p := DataPoint(point)) in found:
                    count, total = found[p]
                    found[p] = (count + 1, total + value)
        for b in self._linked:
            if b.plugin_id == plugin_id and self._counts(b):
                count, total = found[DataPoint.BACKUPS]
                found[DataPoint.BACKUPS] = (count + 1, total + b.count)
        return found

    def in_use(self, plugin_ids: Iterable[str]) -> set[DataPoint]:
        """The data points that these plugins provide and that are used, and those of plugins that
        know of the hosts without using them."""
        found: set[DataPoint] = set()
        others = {b.plugin_id for b in self._linked if b.place is None}
        for plugin_id in {*plugin_ids, *others}:
            any_of_it, points = self.used(plugin_id)
            if any_of_it:
                found |= points
        return found

    def used(self, plugin_id: str) -> tuple[bool, set[DataPoint]]:
        """Whether the data of the plugin is used at all, and which of its data points are."""
        off = self._off.get(plugin_id, [])
        return ALL not in off, {p for p in self._declared(plugin_id) if p.value not in off}

    async def save_used(self, plugin_id: str, any_of_it: bool, points: set[DataPoint]) -> None:
        """What users chose on the settings page of the plugin. The data is still kept."""
        off = sorted(p.value for p in self._declared(plugin_id) if p not in points)
        if not any_of_it:
            off = [ALL, *off]
        old = self._off.get(plugin_id, [])
        if off == old:
            return
        kept = {i: v for i, v in self._off.items() if i != plugin_id}
        self._off = {**kept, plugin_id: off} if off else kept
        await self._db.set_setting(SETTING, self._off)

        def text(values: list[str]) -> str:
            return "none" if ALL in values else ", ".join(values) or "all"

        await self._audit.record(
            "settings.edit",
            f"Data enrichment of plugin {plugin_id}",
            old=f"not used: {text(old)}" if old else "all used",
            new=f"not used: {text(off)}" if off else "all used",
        )

    async def forget(self, host_id: str) -> None:
        """A host that was removed."""
        self._linked = [
            b
            for b in self._linked
            if host_id != b.host_id and not (b.place and b.place.id == host_id)
        ]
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
