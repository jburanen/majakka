"""Oxidized: the network devices it backs up, when it did and whether it worked, and its nodes.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. It asks the API of
Oxidized on the host that it runs on, see api.py. Only the list of nodes is changed in its file, as
the API cannot do that, see source.py. The logins of the devices never leave that host.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from pydantic import ValidationError

from majakka.core.models import Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    Buttons,
    Capability,
    DataPoint,
    InputField,
    LinkedItem,
    PageSpec,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    RefreshSpec,
    Text,
)

from . import api, pages, source
from .api import ApiError
from .source import Column, Config, Row, Source, SourceError
from .state import HostState, Node, carry_over, parse_nodes, settle

# A switch, and an arrow into the box where its configuration is kept.
_ICON = '<path d="M3 4h18v6H3zM7 7h.01M11 7h.01M12 10v6M9 13.5l3 3 3-3M4 16v4h16v-4"/>'
POLL = 3.0  # seconds, while Oxidized works on what it was asked for
WAIT = 300  # seconds for that
VERSIONS_TIME = 600  # seconds for the versions of all nodes: the others follow the next time
_AT_ONCE = 40  # nodes in one command
_MAX_NAMES = 20_000  # characters, as an input of a job

_NODES = InputField(
    name="nodes",
    label="Nodes",
    help="Their names, or group/name, separated by commas.",
    placeholder="switch-01, office/router-01",
    max_length=_MAX_NAMES,
)


class OxidizedPlugin(Plugin):
    manifest = PluginManifest(
        id="oxidized",
        short_name="oxidized",
        long_name="Oxidized",
        icon=_ICON,
        version="0.1.0",
        description="The network devices that Oxidized backs up: when it first and last did, "
        "whether it worked, and the list of nodes itself.",
        author="Majakka contributors",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/oxidized",
        tier=PluginTier.CORE,
        api_version="8.11",
        capabilities=[Capability.BACKUP, Capability.NETWORKING],
        uses_hosts=True,
        default_tag="oxidized",
        enriches=[DataPoint.BACKUPS],
        refresh=RefreshSpec(action="list"),
        sidebar=True,
        settings=[
            InputField(
                name="url",
                label="Address of the API",
                placeholder="http://127.0.0.1:8888",
                max_length=300,
                help="As the host with Oxidized itself reaches it. Leave it empty, and Majakka "
                "finds it in the configuration of Oxidized.",
            ),
            InputField(
                name="config",
                label="Configuration file",
                placeholder="/home/oxidized/.config/oxidized/config",
                max_length=500,
                help="Its path on the host. Leave it empty, and Majakka looks in the usual places, "
                "also for a Docker container.",
            ),
        ],
        actions=[
            ActionSpec(
                short_name="list",
                name="Read the nodes",
                description="Read the nodes, their backups and statistics from Oxidized.",
                uses_hosts=True,
                workflow=True,
                reads_only=True,
                timeout_seconds=1200,
            ),
            ActionSpec(
                short_name="backup",
                name="Back up nodes",
                description="Let Oxidized back up nodes now, and wait for the result.",
                uses_hosts=True,
                workflow=True,
                inputs=[_NODES.model_copy(update={"required": True})],
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="reload",
                name="Load the list of nodes again",
                description="Let Oxidized read its list of nodes again from where it gets it.",
                uses_hosts=True,
                workflow=True,
                timeout_seconds=900,
            ),
            ActionSpec(short_name="new", name="Open the page to add a node"),
            ActionSpec(
                short_name="add",
                name="Add a node",
                description="Add a node to the file that Oxidized reads.",
            ),
            ActionSpec(
                short_name="change",
                name="Change a node",
                description="Change a node in the file that Oxidized reads.",
            ),
            ActionSpec(
                short_name="remove",
                name="Remove nodes",
                description="Remove nodes from the file that Oxidized reads.",
            ),
        ],
        pages=[
            PageSpec(id="node", title="Node", about="node"),
            PageSpec(id="add", title="Add node"),
        ],
        panels=[
            PanelSpec(
                id="overview",
                title="Backups",
                description="How many nodes Oxidized backs up, how many failed, and how long it "
                "takes.",
                min_width=360,
                width=6,
                height=3,
                fit="height",
                refresh_seconds=60,
                actions=["list"],
                kind="glance",
            ),
            PanelSpec(
                id="status",
                title="Nodes by status",
                description="How the last backups went. Click a part to see only those nodes.",
                width=3,
                height=3,
                refresh_seconds=60,
                shares=["status"],
                kind="ring",
            ),
            PanelSpec(
                id="models",
                title="Nodes by model",
                description="Click a part to see only those nodes.",
                width=3,
                height=3,
                refresh_seconds=60,
                shares=["model"],
                kind="ring",
            ),
            PanelSpec(
                id="nodes",
                title="Nodes",
                description="Each node with its first and last backup, status and statistics. Back "
                "up, add and remove nodes.",
                min_width=480,
                width=12,
                height=7,
                fit="window",
                refresh_seconds=60,
                actions=["list", "backup", "reload", "new", "remove"],
                shares=["status", "model"],
                kind="table",
            ),
            PanelSpec(
                id="about",
                title="Backups",
                page="node",
                width=12,
                height=4,
                fit="height",
                refresh_seconds=30,
                actions=["backup"],
                kind="glance",
            ),
            PanelSpec(
                id="edit",
                title="Settings",
                page="node",
                width=12,
                height=6,
                fit="height",
                actions=["change", "remove"],
                kind="form",
            ),
            PanelSpec(
                id="add",
                title="Node",
                page="add",
                width=12,
                height=6,
                fit="height",
                actions=["add"],
                kind="form",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, HostState] = {}
        self._errors: dict[str, str] = {}  # why the last read of a host failed
        self._seen: dict[str, dict[str, datetime]] = {}  # by host and node: the last good backup
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------ lifecycle
    async def setup(self) -> None:
        for host_id in await self.ctx.cache.keys():
            entry = await self.ctx.cache.get(host_id)
            try:
                if entry:
                    self._states[host_id] = HostState.model_validate(entry.value)
            except ValidationError:  # from another version of the plugin
                await self.ctx.cache.delete(host_id)
        # Oxidized forgets this when it restarts.
        for host_id in await self.ctx.store.keys():
            if entry := await self.ctx.store.get(host_id):
                self._seen[host_id] = {
                    n: at.astimezone(UTC)
                    for n, x in entry.value.items()
                    if (at := datetime.fromisoformat(x))
                }

    def _hosts(self) -> list[Host]:
        return sorted(self.ctx.hosts(), key=lambda h: h.name.lower())

    def _host(self, host_id: str | None) -> Host | None:
        return next((h for h in self._hosts() if h.id == host_id), None)

    def _state(self, host: Host) -> HostState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

    async def linked_items(self, host: Host) -> list[LinkedItem]:
        state = self._state(host)
        if state is None:
            return []
        backups = None if state.interval is None else int(state.interval > 0)
        return [
            LinkedItem(
                id=n.full_name[:500],
                kind="Oxidized node",
                name=n.full_name[:200],
                runs_here=False,
                href=pages.node_href(host, n.full_name),
                names=n.names,
                addresses=n.addresses,
                backups=backups,
            )
            for n in state.nodes
        ]

    # ------------------------------------------------------------------ asking
    @asynccontextmanager
    async def _connect(self, host: Host) -> AsyncIterator[Any]:
        async with (
            self._locks.setdefault(host.id, asyncio.Lock()),
            await self.ctx.transports.open(host) as t,
        ):
            yield t

    async def _get(self, t: Any, url: str, path: str, seconds: int = 30) -> str:
        r = await t.run(api.get_command(url, path, seconds), timeout=seconds + 10)
        return api.answer(r.exit_status, r.stdout, r.stderr)

    async def _configuration(self, t: Any) -> tuple[Config, str]:
        """What the host says about Oxidized, and the address of its API."""
        settings = self.ctx.settings()
        own_url = str(settings.get("url") or "").strip().rstrip("/")
        own_path = str(settings.get("config") or "").strip()
        if own_url and not own_url.startswith(("http://", "https://")):
            raise SourceError("The address of the API starts with http:// or https://.")
        found = await t.run(source.FIND_COMMAND, sudo=True, timeout=60)
        containers, there = source.parse_found(found.stdout)
        # Each place, how Oxidized itself calls it, and the container it is in.
        places = [
            (c.on_host(inside), inside, c)
            for c in containers
            for inside in source.IN_CONTAINER
            if c.on_host(inside)
        ]
        places += [(path, path, None) for path in there]  # type: ignore[misc]
        if own_path:
            places = [p for p in places if p[0] == own_path] or [
                (own_path, own_path, containers[0] if containers else None)  # type: ignore[list-item]
            ]
        problem = "Majakka found no configuration of Oxidized on this host. " + (
            "Enter its path in the settings of the plugin."
        )
        for place, inside, container in places:
            r = await t.run(source.config_command(place), sudo=True, timeout=30)
            if r.exit_status == 4:
                continue
            if not r.ok:
                problem = f"{place} cannot be read: {r.stderr.strip()[:200]}"
                continue
            try:
                config = source.parse_config(r.stdout, inside, container)
            except SourceError as exc:
                problem = str(exc)
                continue
            return config, own_url or source.api_url(config, container)
        # The API may still answer: then only the list of nodes cannot be changed.
        config = Config(source=Source(problem=problem))
        return config, own_url or source.api_url(config, containers[0] if containers else None)

    async def _read(self, t: Any, host: Host, everything: bool = True) -> HostState:
        """``everything``: also the versions and statistics, and which hosts the nodes are."""
        now = datetime.now(UTC)
        old = self._state(host)
        if everything or old is None:
            config, url = await self._configuration(t)
            state = HostState(
                address=host.connection.address,
                read_at=now,
                url=url,
                interval=config.interval,
                source=config.source,
            )
        else:
            state = old.model_copy(update={"read_at": now, "note": ""})
        state.nodes = parse_nodes(api.data(await self._get(t, state.url, "/nodes.json", 60)))
        carry_over(state.nodes, old, self._seen.get(host.id, {}))
        if state.source.editable:
            try:
                _, state.rows = await self._rows(t, state.source)
            except SourceError as exc:
                state.source = state.source.model_copy(update={"problem": str(exc)})
                state.rows = []
        if everything:
            await self._read_stats(t, state)
            await self._read_versions(t, state, now)
        await self._find_hosts(state.nodes)
        for node in state.nodes:
            settle(node)
        await self._keep(host, state)
        return state

    async def _keep(self, host: Host, state: HostState) -> None:
        self._states[host.id] = state
        self._errors.pop(host.id, None)
        seen = {n.full_name: n.last_success for n in state.nodes if n.last_success}
        try:
            await self.ctx.cache.set(host.id, state.model_dump(mode="json"))
            if seen != self._seen.get(host.id):
                self._seen[host.id] = seen
                values = {name: at.isoformat() for name, at in seen.items()}
                await self.ctx.store.set(host.id, values)
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("oxidized.not_cached", host=host.id, error=str(exc))

    async def _rows(self, t: Any, found: Source) -> tuple[str, list[Row]]:
        r = await t.run(source.rows_command(found), sudo=True, timeout=30)
        if r.exit_status == 4:
            raise SourceError(f"There is no file {found.file}.")
        return source.parse_rows(r.stdout)

    async def _read_stats(self, t: Any, state: HostState) -> None:
        try:
            stats = api.parse_stats(api.data(await self._get(t, state.url, "/nodes/stats.json")))
            if stats is None:
                stats = api.parse_stats_page(await self._get(t, state.url, "/nodes/stats"))
        except ApiError as exc:
            state.note = f"The statistics could not be read. {exc}"
            return
        for node in state.nodes:
            # Older versions only name the node, without its group.
            alone = sum(n.name == node.name for n in state.nodes) == 1
            node.stats = stats.get(node.full_name) or (stats.get(node.name) if alone else None)

    async def _read_versions(self, t: Any, state: HostState, now: datetime) -> None:
        """Only of the nodes that changed: Oxidized looks through its repository for each."""
        waiting = [n for n in state.nodes if n.needs_versions(now)]
        # Those of which nothing is known first, then the oldest.
        waiting.sort(key=lambda n: n.versions_at or datetime.min.replace(tzinfo=UTC))
        until = monotonic() + VERSIONS_TIME
        for start in range(0, len(waiting), _AT_ONCE):
            some = waiting[start : start + _AT_ONCE]
            left = until - monotonic()
            if left < 1:
                state.note = f"The versions of {len(waiting) - start} nodes follow the next time."
                return
            try:
                r = await t.run(
                    api.versions_command(state.url, [n.full_name for n in some]), timeout=left
                )
            except TimeoutError:
                state.note = f"The versions of {len(waiting) - start} nodes took too long to read."
                return
            for i, versions in api.parse_versions(r.stdout).items():
                if i < len(some):
                    node = some[i]
                    node.versions, node.first = versions.count, versions.first
                    node.newest = versions.newest
                    node.versions_for, node.versions_at = node.changed, now

    async def _find_hosts(self, nodes: list[Node]) -> None:
        few = asyncio.Semaphore(20)

        async def one(node: Node) -> None:
            item = LinkedItem(
                id="node", kind="node", name="node", names=node.names, addresses=node.addresses
            )
            async with few:
                node.host = await self.ctx.host_of(item)

        await asyncio.gather(*map(one, nodes))

    # ------------------------------------------------------------------ actions
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # all of them use hosts
        try:
            async with self._connect(host) as t:
                if action == "list":
                    state = await self._read(t, host)
                    return ActionResult(message=_summary(state), output=state.note)
                if action == "backup":
                    return await self._back_up(t, host, _names(str(inputs.get("nodes", ""))))
                if action == "reload":
                    return await self._reload(t, host)
        except Exception as exc:  # noqa: BLE001 - shown in the job, and on the page
            self._errors[host.id] = _text(exc)
            return ActionResult(ok=False, message=_text(exc))
        raise ValueError(f"Unknown action: {action}")

    async def _back_up(self, t: Any, host: Host, names: list[str]) -> ActionResult:
        state = self._state(host) or await self._read(t, host)
        before = {n.full_name: n.last_run for n in await self._look(t, state)}
        found, unknown = _find(names, before)
        if unknown:
            return ActionResult(ok=False, message=f"Oxidized has no node {', '.join(unknown[:5])}.")
        refused: list[str] = []
        for start in range(0, len(found), _AT_ONCE):
            some = found[start : start + _AT_ONCE]
            r = await t.run(api.next_command(state.url, some), timeout=20 * len(some) + 10)
            if r.exit_status == 127:
                api.answer(r.exit_status, r.stdout, r.stderr)
            refused += [some[int(x)] for x in r.stdout.split("@@not ")[1:] if int(x) < len(some)]
        waiting = [n for n in found if n not in refused]
        done: dict[str, Node] = {}
        until = monotonic() + WAIT
        while waiting and monotonic() < until:
            await asyncio.sleep(POLL)
            now = {n.full_name: n for n in await self._look(t, state)}
            for name in list(waiting):
                node = now.get(name)
                if node and node.last_run is None:
                    # It is in the queue. The next run counts, even if it ends in the same second.
                    before[name] = None
                elif node and node.last_run != before[name]:
                    done[name] = node
                    waiting.remove(name)
        state = await self._read(t, host)
        failed = [n for n, node in done.items() if node.status != "success"]
        lines = [f"{n}: {state.says(node)}" for n, node in done.items()]
        lines += [f"{n}: Oxidized did not accept it" for n in refused]
        lines += [f"{n}: still in the queue" for n in waiting]
        good = len(done) - len(failed)
        message = (
            lines[0] + "."
            if len(found) == 1
            else f"{good} of {len(found)} nodes backed up"
            + (f", {len(failed) + len(refused)} failed" if failed or refused else "")
            + (f", {len(waiting)} still in the queue" if waiting else "")
            + "."
        )
        return ActionResult(ok=good == len(found), message=message, output="\n".join(lines))

    async def _look(self, t: Any, state: HostState) -> list[Node]:
        return parse_nodes(api.data(await self._get(t, state.url, "/nodes.json", 60)))

    async def _reload(self, t: Any, host: Host) -> ActionResult:
        state = self._state(host) or await self._read(t, host, everything=False)
        # It looks up the names of all nodes in DNS first.
        await self._get(t, state.url, "/reload.json", 300)
        state = await self._read(t, host)
        if missing := state.not_loaded():
            return ActionResult(
                ok=False,
                message=f"Oxidized did not load {', '.join(missing[:5])}"
                + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
                + ". It may not know the model or the name: its log says why.",
            )
        return ActionResult(message=f"Oxidized loaded its list: {len(state.nodes)} nodes.")

    # ------------------------------------------------------------------ the list of nodes
    async def _write(self, t: Any, command: str) -> None:
        r = await t.run(command, sudo=True, timeout=20)
        if "@@changed" in r.stdout:
            raise SourceError("The file was changed at the same moment. Try again.")
        if not r.ok or "@@written" not in r.stdout:
            raise SourceError(f"The file cannot be written: {r.stderr.strip()[:200]}")

    async def _save(self, host: Host, action: str, params: dict[str, str]) -> ActionResult:
        """Not a job: the database keeps the inputs of those, and a password may be among these."""
        state = self._state(host)
        if state is None or not state.source.editable:
            why = state.source.problem if state else "The nodes were not read yet."
            return ActionResult(ok=False, message=why)
        found = state.source
        if any(c.key == "name" and c.secret for c in found.columns):
            raise SourceError("The map of the source is not one that Majakka understands.")
        async with self._connect(host) as t:
            checksum, rows = await self._rows(t, found)
            now = state.model_copy(update={"rows": rows})
            if action == "remove":
                names = _lines(params.get("selected", "")) or [params.get("node", "")]
                done = "removed"
                gone = {n: now.row_of(n) for n in names}
                if missing := [n for n, row in gone.items() if row is None]:
                    raise SourceError(f"{missing[0]} is not in the file. Read the nodes again.")
                lines = [row.line for row in gone.values() if row]
                await self._write(t, source.remove_command(found, checksum, lines))
            else:
                row = None
                if action == "change":
                    names = [params.get("node", "")]
                    row = now.row_of(names[0])
                    if row is None or row.mark != params.get("was"):
                        raise SourceError("This node was changed meanwhile. Reload the page.")
                values = _values(found, row, params)
                source.check_values(found, values)
                new = _with(found, row, values)
                others = {found.full_name(r) for r in rows if r is not row}
                if found.full_name(new) in others:
                    raise SourceError(f"{found.full_name(new)} is in the list already.")
                if row is None:
                    names, done = [found.full_name(new)], "added"
                    await self._write(t, source.add_command(found, checksum, values))
                elif not values:
                    return ActionResult(message="Nothing was changed.")
                else:
                    done = "changed"
                    order = source.change_command(found, checksum, row.line, values)
                    await self._write(t, order)
        # Only the names: what was entered may be a password.
        await self.ctx.record(action, host, by_user=True, nodes=", ".join(names)[:500])
        what = names[0] if len(names) == 1 else f"{len(names)} nodes"
        message = f"{what}: {done}. Oxidized loads its list again…"
        job = await self.ctx.start_job("reload", [host])
        return ActionResult(message=message, job_id=job, href=pages.HOME)

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        hosts = self._hosts()
        if not hosts:
            text = "Oxidized runs on no host yet. Add the host that it runs on, and choose this "
            text += "plugin there, or give it the tag oxidized."
            return PanelContent(blocks=[Text(text=text)])
        if panel_id in ("about", "edit", "add"):
            return self._page(panel_id, view)
        known = [(h, s) for h in hosts if (s := self._state(h))]
        errors = [
            f"{h.name}: {self._errors[h.id]}" if len(hosts) > 1 else self._errors[h.id]
            for h in hosts
            if h.id in self._errors
        ]
        last = min((s.read_at for _, s in known), default=None)
        read = Button(action="list", label="Read again", icon="refresh", last=last)
        if not known and panel_id in ("overview", "nodes"):
            first = Button(action="list", label="Read the nodes", primary=True)
            text = errors[0] if errors else "The nodes were not read yet."
            return PanelContent(blocks=[Text(text=text), Buttons(items=[first])])
        if panel_id == "overview":
            return pages.overview(known, errors, read)
        if panel_id == "status":
            return pages.status_ring(known)
        if panel_id == "models":
            return pages.model_ring(known)
        return pages.nodes(known, view, len(hosts) > 1)

    def _page(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        host = self._host(view.get("host"))
        state = self._state(host) if host else None
        if host is None or state is None:
            return PanelContent(blocks=[Text(text="No such host, or it was not read yet.")])
        if panel_id == "add":
            return pages.node_form(host, state, None)
        name = view.get("node", "")
        node = state.node(name)
        if panel_id == "edit":
            return pages.node_form(host, state, state.row_of(name) if name else None, name or "-")
        if node is None:
            return PanelContent(blocks=[Text(text="Oxidized has no such node.")])
        return pages.about(host, state, node)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        hosts = self._hosts()
        if action in ("list", "reload"):
            if not hosts:
                return ActionResult(ok=False, message="There are no hosts to read.")
            job = await self.ctx.start_job(action, hosts)
            doing = "Reading the nodes…" if action == "list" else "Oxidized loads its list again…"
            return ActionResult(message=doing, job_id=job)
        try:
            chosen = self._selected(params)
            if action == "new":
                return ActionResult(message="Enter the node.", href=pages.add_href(chosen[0][0]))
            if action == "backup":
                jobs = [
                    await self.ctx.start_job("backup", [h], {"nodes": ", ".join(names)})
                    for h, names in chosen
                ]
                count = sum(len(names) for _, names in chosen)
                what = chosen[0][1][0] if count == 1 else f"{count} nodes"
                one = jobs[0] if len(jobs) == 1 else None
                return ActionResult(message=f"Backing up {what}…", job_id=one)
            if action == "remove":
                results = [
                    await self._save(h, action, {"selected": "\n".join(names)})
                    for h, names in chosen
                ]
                return next((r for r in results if not r.ok), results[0])
            return await self._save(chosen[0][0], action, params)
        except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
            return ActionResult(ok=False, message=_text(exc))

    def _selected(self, params: dict[str, str]) -> list[tuple[Host, list[str]]]:
        """The hosts, each with the full names of the nodes that were chosen."""
        if "selected" not in params:
            pairs = [(params.get("host", ""), params.get("node", ""))]
        else:
            pairs = [(h, n) for h, _, n in (x.partition(" ") for x in _lines(params["selected"]))]
        found: dict[str, list[str]] = {}
        for host_id, name in pairs:
            found.setdefault(host_id, []).append(name)
        chosen = [(self._host(i), names) for i, names in found.items()]
        if not chosen or any(h is None for h, _ in chosen):
            raise ValueError("No such host. Reload the page.")
        return [(h, names) for h, names in chosen if h]


PLUGIN = OxidizedPlugin


# ------------------------------------------------------------------ helpers
def _lines(text: str) -> list[str]:
    return [x for x in text.split("\n") if x]


def _names(text: str) -> list[str]:
    return list(
        dict.fromkeys(filter(None, (x.strip() for x in text.replace("\n", ",").split(","))))
    )


def _find(names: list[str], known: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The full names of nodes, and what is none. A name alone is enough if only one has it."""
    found, unknown = [], []
    for name in names:
        same = [k for k in known if k == name] or [k for k in known if k.rpartition("/")[2] == name]
        if len(same) == 1:
            found.append(same[0])
        else:
            unknown.append(name[:100])
    if not names:
        raise SourceError("Choose at least one node.")
    return list(dict.fromkeys(found)), unknown


def _values(found: Source, row: Row | None, params: dict[str, str]) -> dict[Column, str]:
    """What the form changes. A secret that is empty stays, unless it is to be cleared."""
    out = {}
    for column in found.columns:
        given = params.get(pages.field_name(column), "")
        now = row.get(column) if row else ""
        if column.secret:
            if given:
                out[column] = given
            elif now and params.get(pages.clear_name(column)) == "true":
                out[column] = ""
        elif (given := given.strip()) != now:
            out[column] = given
    if row is None:
        for key in ("name", "model"):
            if (column := found.column(key)) and column not in out:  # type: ignore[assignment]
                raise SourceError(f"{column.label}: enter one.")
    return out


def _with(found: Source, row: Row | None, values: dict[Column, str]) -> Row:
    """The line as it will be."""
    size = max(c.index for c in found.columns) + 1
    fields = list(row.fields) if row else []
    fields += [""] * (size - len(fields))
    for column, value in values.items():
        fields[column.index] = value
    return Row(line=0, fields=fields)


def _summary(state: HostState) -> str:
    failed = sum(state.health(n).value == "failed" for n in state.nodes)
    return f"{len(state.nodes)} nodes, {failed} of which failed the last time."


def _text(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "The host did not answer in time."
    if isinstance(exc, ApiError | ConnectionError | OSError | ValueError):
        return str(exc)
    return f"Something went wrong ({type(exc).__name__})."
