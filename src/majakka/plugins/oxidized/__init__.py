"""Oxidized: the network devices it backs up, when it did and whether it worked, and its nodes.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. It asks the API of
Oxidized at the address in its settings, see api.py: Oxidized is no host in Majakka, and is often a
container. Only the list of nodes is changed in its file, as the API cannot do that, on the host
that is chosen for it, see source.py. The logins of the devices never leave that host. The
configurations that it backed up are only read to show them: nothing of them is kept.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from pydantic import ValidationError

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    Buttons,
    Capability,
    DataPoint,
    DrawerContent,
    DrawerSpec,
    FieldType,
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
    Suggest,
    Suggestion,
    Text,
)

from . import api, pages, source
from .api import Api, ApiError
from .source import Column, Config, Container, Row, Source, SourceError
from .state import Node, State, carry_over, parse_nodes, settle

# After the logo of Oxidized: the sign for oxidizing substances, a flame over a ball.
_ICON = (
    '<circle cx="12" cy="12" r="10.2" stroke-width="1.6"/>'
    '<path fill="currentColor" stroke="none" d="M8.7 15.8C6.9 13.9 6.8 11.3 8.2 9.3c.2 1 .5 1.5 '
    "1.1 1.8C9.2 8.3 10.3 5.9 12.5 4.2c-.1 2.6 3.9 4.2 4.2 7.9.1 1.5-.4 2.7-1.4 3.7a3.4 3.4 0 1 "
    '0-6.6 0z"/><circle cx="12" cy="14.6" r="2.9" stroke-width="1"/>'
    '<path d="M8 18.7h8" stroke-width="1.4"/>'
)
POLL = 3.0  # seconds, while Oxidized works on what it was asked for
WAIT = 300  # seconds for that
SHOW_TIME = 9  # seconds to read what a page shows: core waits a little longer
VERSIONS_TIME = 600  # seconds for the versions of all nodes: the others follow the next time
_AT_ONCE = 4  # nodes whose versions are read at the same time
_KEY = "oxidized"  # in the cache and the store
_LIST = "List of nodes"  # a group of settings
NO_ADDRESS = "Enter the address of the API of Oxidized in the settings of this plugin first."
NO_HOST = (
    "To add, change and remove nodes here, choose the Docker host in the settings of this plugin."
)
HOST_GONE = "The Docker host in the settings of this plugin no longer exists: choose another."
_MAX_NAMES = 20_000  # characters, as an input of a job

_NODES = InputField(
    name="nodes",
    label="Nodes",
    help="Their names, or group/name, separated by commas.",
    placeholder="switch-01, office/router-01",
    max_length=_MAX_NAMES,
    suggest=Suggest.PLUGIN,
    several=True,
)


class OxidizedPlugin(Plugin):
    manifest = PluginManifest(
        id="oxidized",
        short_name="oxidized",
        long_name="Oxidized",
        icon=_ICON,
        version="0.3.2",
        description="The network devices that Oxidized backs up: when it first and last did, "
        "whether it worked, the versions of their configurations, and the list of nodes itself.",
        author="Majakka contributors",
        homepage="https://github.com/ytti/oxidized",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/oxidized",
        tier=PluginTier.CORE,
        api_version="9.7",
        capabilities=[Capability.BACKUP],
        enriches=[DataPoint.BACKUPS],
        refresh=RefreshSpec(action="list"),
        sidebar=True,
        settings=[
            InputField(
                name="url",
                label="Address of the API",
                placeholder="http://oxidized.example.lan:8888",
                max_length=300,
                help="Of oxidized-web, as Majakka reaches it. For a container, that is its "
                "published port on the Docker host, or its name in a network that Majakka is in "
                "too. 127.0.0.1 is Majakka itself, if that runs in a container. With a url_prefix, "
                "add it: http://oxidized.example.lan:8888/prefix.",
            ),
            InputField(
                name="docker_host",
                label="Docker host",
                type=FieldType.HOST,
                group=_LIST,
                help="The host that runs the container of Oxidized, or Oxidized itself. Majakka "
                "looks for its configuration there, over SSH.",
            ),
            InputField(
                name="config",
                label="Configuration file",
                placeholder="/srv/oxidized/config",
                max_length=500,
                group=_LIST,
                help="Its path on that host. Leave it empty, and Majakka looks in the volumes of "
                "the container and the usual places.",
            ),
        ],
        group_help={
            _LIST: "Optional. The API cannot add, change or remove nodes, so for that, Majakka "
            "changes the file that Oxidized reads, such as router.db."
        },
        actions=[
            ActionSpec(
                short_name="list",
                name="Read the nodes",
                description="Read the nodes, their backups and statistics from Oxidized.",
                workflow=True,
                reads_only=True,
                timeout_seconds=1200,
            ),
            ActionSpec(
                short_name="backup",
                name="Back up nodes",
                description="Let Oxidized back up nodes now, and wait for the result.",
                workflow=True,
                inputs=[_NODES.model_copy(update={"required": True})],
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="reload",
                name="Load the list of nodes again",
                description="Let Oxidized read its list of nodes again from where it gets it.",
                workflow=True,
                timeout_seconds=900,
            ),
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
            PageSpec(id="version", title="Configuration", about="node"),
        ],
        drawers=[
            DrawerSpec(id="add", title="Add a node", actions=["add"]),
            DrawerSpec(
                id="node",
                title="Edit node",
                actions=["change", "remove"],
                button="Edit node",
                icon="pencil",
                page="node",
            ),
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
                actions=["list", "backup", "reload", "remove"],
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
                id="versions",
                title="Versions",
                description="Each version of the configuration, to show it or what changed.",
                page="node",
                width=12,
                height=6,
                fit="height",
                kind="table",
            ),
            PanelSpec(
                id="configuration",
                title="Configuration",
                description="A version of the configuration, or what differs between two.",
                page="version",
                width=12,
                height=10,
                fit="window",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._last: State | None = None
        self._error = ""  # why the last read failed
        self._seen: dict[str, datetime] = {}  # by node: the last good backup
        self._seen_at = ""  # the address of the API that they are from
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ lifecycle
    async def setup(self) -> None:
        if entry := await self.ctx.cache.get(_KEY):
            try:
                self._last = State.model_validate(entry.value)
            except ValidationError:  # from another version of the plugin
                await self.ctx.cache.delete(_KEY)
        # Oxidized forgets this when it restarts.
        if entry := await self.ctx.store.get(_KEY):
            self._seen_at = str(entry.value.get("url", ""))
            self._seen = {
                n: datetime.fromisoformat(x).astimezone(UTC)
                for n, x in entry.value.get("nodes", {}).items()
            }

    def _setting(self, name: str) -> str:
        return str(self.ctx.settings().get(name) or "").strip()

    def _settings(self) -> list[str]:
        """What a state depends on: with others, it is of another Oxidized."""
        return [self._setting(n) for n in ("url", "docker_host", "config")]

    async def suggestions(self, action: str, field: str, hosts: Sequence[Host]) -> list[Suggestion]:
        state = self._state()
        if state is None or field != "nodes":
            return []
        return [Suggestion(value=n.full_name) for n in state.nodes]

    def _state(self) -> State | None:
        state = self._last
        return state if state and state.settings == self._settings() else None

    def can_refresh(self) -> bool:
        return bool(self._setting("url"))

    async def other_items(self) -> list[LinkedItem]:
        state = self._state()
        if state is None:
            return []
        # Without its configuration, the interval is not known. Oxidized has one by default.
        backups = int(state.interval != 0)
        return [
            LinkedItem(
                id=n.full_name[:500],
                kind="Oxidized node",
                name=n.full_name[:200],
                href=pages.node_href(n.full_name),
                names=n.names,
                addresses=n.addresses,
                backups=backups,
            )
            for n in state.nodes
        ]

    # ------------------------------------------------------------------ asking
    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Api]:
        """For the actions: one at a time."""
        async with self._lock, self._look_in() as api_:
            yield api_

    @asynccontextmanager
    async def _look_in(self) -> AsyncIterator[Api]:
        """For a page: it does not wait until an action is done."""
        if not (url := self._setting("url")):
            raise ApiError(NO_ADDRESS)
        at = api.parse_url(url)
        async with self.ctx.transports.open_server_api(at.host, port=at.port, tls=at.tls) as http:
            yield Api(http, at.prefix)

    async def _configuration(self, t: Any) -> Config:
        """What the host with the files says about Oxidized."""
        own_path = self._setting("config")
        found = await t.run(source.FIND_COMMAND, sudo=True, timeout=60)
        containers, there = source.parse_found(found.stdout)
        # Each place, how Oxidized itself calls it, and the container it is in.
        places: list[tuple[str, str, Container | None]] = [
            (c.on_host(inside), inside, c)
            for c in containers
            for inside in source.IN_CONTAINER
            if c.on_host(inside)
        ]
        places += [(path, path, None) for path in there]
        if own_path:
            its = [(own_path, i, c) for c in containers if (i := c.inside(own_path))]
            places = [*its, (own_path, own_path, None)][:1]
        problem = "Majakka found no configuration of Oxidized on the Docker host. Enter its path "
        problem += "in the settings of the plugin."
        for place, inside, container in places:
            r = await t.run(source.config_command(place), sudo=True, timeout=30)
            if r.exit_status == 4:
                continue
            if not r.ok:
                problem = f"{place} cannot be read: {r.stderr.strip()[:200]}"
                continue
            try:
                return source.parse_config(r.stdout, inside, container)
            except SourceError as exc:
                problem = str(exc)
        return Config(source=Source(problem=problem))

    async def _read_list(self, state: State) -> None:
        """Where the nodes come from. Everything else works without it."""
        host = self.ctx.host_setting("docker_host")
        if host is None:
            gone = bool(self._setting("docker_host"))
            state.source = Source(problem=HOST_GONE if gone else NO_HOST)
            return
        state.server = host.name
        try:
            async with await self.ctx.transports.open(host) as t:
                config = await self._configuration(t)
                state.interval, state.source = config.interval, config.source
                if state.source.editable:
                    _, state.rows = await self._rows(t, state.source)
        except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
            why = "it did not answer in time." if isinstance(exc, TimeoutError) else str(exc)
            state.source = Source(problem=f"The list cannot be changed here. {host.name}: {why}")
            state.rows = []

    async def _read(self, api_: Api) -> State:
        now, old = datetime.now(UTC), self._state()
        state = State(settings=self._settings(), read_at=now)
        state.nodes = parse_nodes(await api_.data("/nodes.json", 60))
        carry_over(state.nodes, old, self._seen if self._seen_at == state.settings[0] else {})
        await self._read_list(state)
        await self._read_stats(api_, state)
        await self._read_versions(api_, state, now)
        await self._find_hosts(state.nodes)
        for node in state.nodes:
            settle(node)
        await self._keep(state)
        return state

    async def _keep(self, state: State) -> None:
        self._last, self._error = state, ""
        seen = {n.full_name: n.last_success for n in state.nodes if n.last_success}
        url = state.settings[0]
        try:
            await self.ctx.cache.set(_KEY, state.model_dump(mode="json"))
            if (seen, url) != (self._seen, self._seen_at):
                self._seen, self._seen_at = seen, url
                values = {name: at.isoformat() for name, at in seen.items()}
                await self.ctx.store.set(_KEY, {"url": url, "nodes": values})
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("oxidized.not_cached", error=str(exc))

    async def _rows(self, t: Any, found: Source) -> tuple[str, list[Row]]:
        r = await t.run(source.rows_command(found), sudo=True, timeout=30)
        if r.exit_status == 4:
            raise SourceError(f"There is no file {found.file}.")
        return source.parse_rows(r.stdout)

    async def _read_stats(self, api_: Api, state: State) -> None:
        try:
            stats = api.parse_stats(await api_.data("/nodes/stats.json"))
            if stats is None:
                stats = api.parse_stats_page(await api_.text("/nodes/stats"))
        except ApiError as exc:
            state.note = f"The statistics could not be read. {exc}"
            return
        for node in state.nodes:
            # Older versions only name the node, without its group.
            alone = sum(n.name == node.name for n in state.nodes) == 1
            node.stats = stats.get(node.full_name) or (stats.get(node.name) if alone else None)

    async def _read_versions(self, api_: Api, state: State, now: datetime) -> None:
        """Only of the nodes that changed: Oxidized looks through its repository for each."""
        waiting = [n for n in state.nodes if n.needs_versions(now)]
        # Those of which nothing is known first, then the oldest.
        waiting.sort(key=lambda n: n.versions_at or datetime.min.replace(tzinfo=UTC))
        until = monotonic() + VERSIONS_TIME
        for start in range(0, len(waiting), _AT_ONCE):
            if monotonic() > until:
                state.note = f"The versions of {len(waiting) - start} nodes follow the next time."
                return
            some = waiting[start : start + _AT_ONCE]
            found = await asyncio.gather(*(api_.versions(n.full_name) for n in some))
            for node, versions in zip(some, found, strict=True):
                if versions:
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
        try:
            async with self._connect() as api_:
                if action == "list":
                    state = await self._read(api_)
                    return ActionResult(message=_summary(state), output=state.note)
                if action == "backup":
                    return await self._back_up(api_, _names(str(inputs.get("nodes", ""))))
                if action == "reload":
                    return await self._reload(api_)
        except Exception as exc:  # noqa: BLE001 - shown in the job, and on the page
            self._error = _text(exc)
            return ActionResult(ok=False, message=_text(exc))
        raise ValueError(f"Unknown action: {action}")

    async def _back_up(self, api_: Api, names: list[str]) -> ActionResult:
        before = {n.full_name: n.last_run for n in await self._look(api_)}
        found, unknown = _find(names, before)
        if unknown:
            return ActionResult(ok=False, message=f"Oxidized has no node {', '.join(unknown[:5])}.")
        refused = [n for n in found if not await api_.back_up(n)]
        waiting = [n for n in found if n not in refused]
        done: dict[str, Node] = {}
        until = monotonic() + WAIT
        while waiting and monotonic() < until:
            await asyncio.sleep(POLL)
            now = {n.full_name: n for n in await self._look(api_)}
            for name in list(waiting):
                node = now.get(name)
                if node and node.last_run is None:
                    # It is in the queue. The next run counts, even if it ends in the same second.
                    before[name] = None
                elif node and node.last_run != before[name]:
                    done[name] = node
                    waiting.remove(name)
        state = await self._read(api_)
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

    async def _look(self, api_: Api) -> list[Node]:
        return parse_nodes(await api_.data("/nodes.json", 60))

    async def _reload(self, api_: Api) -> ActionResult:
        # It looks up the names of all nodes in DNS first.
        await api_.text("/reload.json", 300)
        state = await self._read(api_)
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

    async def _save(self, action: str, params: dict[str, str]) -> ActionResult:
        """Not a job: the database keeps the inputs of those, and a password may be among these."""
        state, host = self._state(), self.ctx.host_setting("docker_host")
        if state is None or host is None or not state.source.editable:
            why = (state and state.source.problem) or "The nodes were not read yet."
            return ActionResult(ok=False, message=why)
        found = state.source
        if any(c.key == "name" and c.secret for c in found.columns):
            raise SourceError("The map of the source is not one that Majakka understands.")
        async with self._lock, await self.ctx.transports.open(host) as t:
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
                        raise SourceError(
                            "This node was changed meanwhile. Close this and open it again."
                        )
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
                    return ActionResult(message="Nothing was changed.", changed=False)
                else:
                    done = "changed"
                    order = source.change_command(found, checksum, row.line, values)
                    await self._write(t, order)
        # Only the names: what was entered may be a password.
        await self.ctx.record(action, host, by_user=True, nodes=", ".join(names)[:500])
        what = names[0] if len(names) == 1 else f"{len(names)} nodes"
        message = f"{what}: {done}. Oxidized loads its list again…"
        job = await self.ctx.start_job("reload")
        # The page of a node is gone if it is, or has another name.
        left = action == "remove" or (action == "change" and found.full_name(new) != names[0])
        return ActionResult(message=message, job_id=job, href=pages.HOME if left else None)

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        if not self._setting("url"):
            return PanelContent(blocks=[Text(text=NO_ADDRESS)])
        state = self._state()
        if state is None:
            first = Button(action="list", label="Read the nodes", primary=True)
            blocks: list[Any] = [Text(text=self._error or "The nodes were not read yet.")]
            if panel_id in ("overview", "nodes"):
                blocks.append(Buttons(items=[first]))
            return PanelContent(blocks=blocks)
        if panel_id == "overview":
            read = Button(action="list", label="Read again", icon="refresh", last=state.read_at)
            return pages.overview(state, self._error, read)
        if panel_id == "status":
            return pages.status_ring(state)
        if panel_id == "models":
            return pages.model_ring(state)
        if panel_id == "nodes":
            return pages.nodes(state, view)
        name = view.get("node", "")
        node = state.node(name)
        if node is None:
            return PanelContent(blocks=[Text(text="Oxidized has no such node.")])
        if panel_id in ("versions", "configuration"):
            return await self._show(panel_id, node, view)
        return pages.about(state, node)

    async def _show(self, panel_id: str, node: Node, view: dict[str, str]) -> PanelContent:
        """Read now, and only for this page: Majakka does not keep configurations."""
        try:
            async with asyncio.timeout(SHOW_TIME), self._look_in() as api_:
                found = await api_.version_list(node.full_name, SHOW_TIME)
                if panel_id == "versions":
                    return pages.versions(node, found)
                if not found:
                    text = await api_.last_configuration(node.full_name, SHOW_TIME)
                    return pages.last_configuration(text)
                chosen, other = pages.pick(found, view.get("version", ""), view.get("compare", ""))
                texts = await asyncio.gather(
                    *(
                        api_.configuration(node.name, node.group, v.oid, SHOW_TIME)
                        for v in (chosen, other)
                        if v
                    )
                )
        except (ApiError, ConnectionError, OSError, TimeoutError) as exc:
            return PanelContent(blocks=[Text(text=_text(exc), status=HealthStatus.CRITICAL)])
        whole = view.get("whole") == "true"
        # Finding the secrets in a long one takes a moment.
        return await asyncio.to_thread(pages.configuration, found, chosen, other, texts, whole)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        if not self._setting("url"):
            return ActionResult(ok=False, message=NO_ADDRESS)
        if action in ("list", "reload"):
            job = await self.ctx.start_job(action)
            doing = "Reading the nodes…" if action == "list" else "Oxidized loads its list again…"
            return ActionResult(message=doing, job_id=job)
        try:
            if action == "backup":
                names = _lines(params.get("selected", "")) or [params.get("node", "")]
                job = await self.ctx.start_job("backup", inputs={"nodes": ", ".join(names)})
                what = names[0] if len(names) == 1 else f"{len(names)} nodes"
                return ActionResult(message=f"Backing up {what}…", job_id=job)
            return await self._save(action, params)
        except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
            return ActionResult(ok=False, message=_text(exc))

    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        state = self._state()
        if state is None:
            raise ValueError(self._error or "The nodes were not read yet.")
        if drawer_id == "add":
            return pages.node_form(state, None)
        name = view.get("node", "")
        return pages.node_form(state, state.row_of(name), name or "-")

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        try:
            return await self._save(action, params)
        except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
            return ActionResult(ok=False, message=_text(exc))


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


def _summary(state: State) -> str:
    failed = sum(state.health(n).value == "failed" for n in state.nodes)
    return f"{len(state.nodes)} nodes, {failed} of which failed the last time."


def _text(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "There was no answer in time."
    if isinstance(exc, ApiError | ConnectionError | OSError | ValueError):
        return str(exc)
    return f"Something went wrong ({type(exc).__name__})."
