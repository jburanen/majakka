"""Docker containers and compose projects on Linux hosts, over SSH.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. It runs the
docker CLI on the host, with sudo if the user cannot reach the Docker socket.

Compose files are changed on the user's behalf, in a drawer with one Save: the files are read
again, only what the user changed is changed with ruamel.yaml so that comments and layout stay,
compose checks the result, and only then is it written, next to copies of the old files.

The cache holds what the lists show: containers, and the name and services of each project. File
contents and variables, which can be secrets, are kept in memory only.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import platform
import posixpath
import re
import secrets
import shlex
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from majakka.core.models import Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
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
    Question,
    RefreshSpec,
    Suggest,
    Suggestion,
    WidgetSpec,
    WidgetValue,
    next_run,
    utc_text,
)

from . import cron, daemon, edit, pages, registry, relocate
from .changes import Changes, Image, compare, images_command, parse_images, versions
from .compose import Compose, ComposeError, check_project_name, split_image
from .cves import (
    SCAN_TIMEOUT,
    FixCheck,
    HostScan,
    ImageScan,
    Severity,
    failed,
    parse_scan,
    scan_command,
)
from .envfile import EnvFile
from .lint import findings, standardize
from .state import (
    DENIED,
    Container,
    HostSettings,
    HostState,
    Project,
    ProjectView,
    check_settings,
    describe,
    env_files_command,
    files,
    files_command,
    parse,
    parse_project,
    project_command,
    read_command,
    resolve,
    sections,
)

# The Docker logo: a whale that carries containers. Outlines, in the colour of the text.
ICON = (
    '<path d="M2.5 12.5h17c.6-1.6 1.7-2.3 2.5-2.3-.2 1.2-.9 2.1-1.9 2.5'
    '-1.4 4.6-5.3 7.3-10.4 7.3-4.1 0-6.8-2.9-7.2-7.5z"/>'
    '<path d="M5 9.5h3v3H5zM8 9.5h3v3H8zM11 9.5h3v3h-3zM14 9.5h3v3h-3z'
    'M8 6.5h3v3H8zM11 6.5h3v3h-3zM11 3.5h3v3h-3z"/>'
)
MAX_WRITE = 96 * 1024  # bytes: a file goes to the host inside the command, which has a limit
MAX_OUTPUT = 20_000
COMPARE_TIMEOUT = 20  # seconds, to see what changes before asking: a button has 30 in all
TAGS_TIMEOUT = 3  # seconds, for the tags of all images when a drawer opens
VERSIONS_TIMEOUT = 7  # seconds after that, for the versions: without them, there are digests
REGISTRY_TIMEOUT = 8
RESTART_TIMEOUT = 600  # seconds: Docker first stops every container
SCHEDULER_SECONDS = 60  # how often to look for hosts whose scan for CVEs is due
BACKUP = ".majakka-backup"  # after the name of a file that Majakka changed: the old one
VIEW_AGE = timedelta(minutes=10)  # read a project again when its page is opened after this
TAGS_AGE = timedelta(hours=6)  # how long the tags of an image are good for
TAGS_FAILED_AGE = timedelta(minutes=30)
NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")  # of a container
COMPOSE_FILE = re.compile(r"^/[^\x00-\x1f]{0,999}\.ya?ml$")
_PROJECT = InputField(
    name="project",
    label="Compose file",
    placeholder="/opt/stacks/web/compose.yaml",
    required=True,
    max_length=1000,
    help="The path of the compose file of the project on the host.",
    suggest=Suggest.PLUGIN,
)
_FORCE = InputField(
    name="force_recreate",
    label=pages.FORCE,
    type=FieldType.BOOL,
    default=False,
    help=pages.FORCE_HELP,
)
_CONTAINERS = InputField(
    name="containers",
    label="Containers",
    placeholder="web, db",
    required=True,
    max_length=4000,
    help="Names, separated by commas.",
    suggest=Suggest.PLUGIN,
    several=True,
)

LOGGING_INPUTS = pages.logging_fields(daemon.Logging())


def _action(
    short_name: str,
    name: str,
    description: str,
    *inputs: InputField,
    workflow: bool = True,
    timeout: int = 600,
    reads_only: bool = False,
    patches: bool = False,
) -> ActionSpec:
    return ActionSpec(
        short_name=short_name,
        name=name,
        description=description,
        uses_hosts=True,
        workflow=workflow,
        inputs=list(inputs),
        timeout_seconds=timeout,
        reads_only=reads_only,
        patches=patches,
    )


def _inline(short_name: str, name: str) -> ActionSpec:
    """Done right away by a button or form, not as a job: changes can carry values that must not
    be kept, such as variables."""
    return ActionSpec(short_name=short_name, name=name)


def _panel(id: str, title: str, description: str, *actions: str, **more: Any) -> PanelSpec:
    spec: dict[str, Any] = {
        "width": 12,
        "height": 6,
        "min_width": 480,
        "dashboard": False,
        "refresh_seconds": 30,
    } | more
    return PanelSpec(id=id, title=title, description=description, actions=list(actions), **spec)


IMAGE_ID = re.compile(r"(sha256:)?[0-9a-f]{12,64}")  # an image without a name

_PROJECT_ACTIONS = (
    "up",
    "down",
    "restart",
    "pull",
    "git_pull",
    "read_project",
)
_CONTAINER_ACTIONS = ("start", "stop", "restart_container", "remove", "logs")


class DockerPlugin(Plugin):
    manifest = PluginManifest(
        id="docker",
        short_name="docker",
        long_name="Docker",
        icon=ICON,
        version="0.2.9",
        author="Majakka contributors",
        capabilities=[Capability.CONTAINERS],
        homepage="https://www.docker.com",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/docker",
        description="Control containers, and manage compose projects and their files, over SSH.",
        tier=PluginTier.CORE,
        api_version="9.13",
        uses_hosts=True,
        default_tag="docker",
        refresh=RefreshSpec(action="read"),
        sidebar=True,
        actions=[
            _action(
                "read",
                "Read Docker containers and projects",
                "Read the containers, and the compose projects and their files.",
                timeout=300,
                reads_only=True,
            ),
            _action(
                "up",
                "Start a compose project",
                "docker compose up -d: create and start its containers in the background, and "
                "recreate those that changed. With --build if the project builds its images.",
                _PROJECT,
                _FORCE,
                timeout=1800,
            ),
            _action(
                "down",
                "Stop a compose project",
                "docker compose down: stop and remove its containers and networks. Volumes stay.",
                _PROJECT,
            ),
            _action(
                "restart",
                "Restart a compose project",
                "docker compose down, then up -d: its containers are created again, as the "
                "compose file now says, under the project name docker compose gives it at the "
                "host. With --build if the project builds its images.",
                _PROJECT,
                _FORCE,
                timeout=1800,
            ),
            _action(
                "pull",
                "Update a compose project",
                "Pull the images of its services, build those that it builds itself, and recreate "
                "the containers whose image changed.",
                _PROJECT,
                _FORCE,
                timeout=3600,
                patches=True,
            ),
            _action(
                "git_pull",
                "Pull the Git repository of a compose project",
                "git pull --ff-only as root, in the folder of the compose file. What runs does "
                "not change until the project is started again.",
                _PROJECT,
            ),
            _action(
                "update",
                "Update what runs on a host",
                "Pull new images for the running compose projects and recreate their containers "
                "whose image changed, and pull new images for the running containers outside "
                "projects. Those get them only when they are created again.",
                timeout=7200,
                patches=True,
            ),
            _action(
                "rename",
                "Rename a compose project",
                "Write a new name to its compose file, and optionally recreate its containers "
                "under it.",
                _PROJECT,
                InputField(name="name", label="New name", required=True, max_length=63),
                InputField(
                    name="recreate",
                    label="Recreate the running containers under the new name",
                    type=FieldType.BOOL,
                    default=True,
                ),
                timeout=1800,
            ),
            _action(
                "relocate",
                "Move a compose project",
                "Move the folder of a compose project to the preferred project folder of the host, "
                "as its Docker settings say. A project that runs is stopped, and started again.",
                _PROJECT,
                InputField(
                    name="folder",
                    label="New folder name",
                    placeholder="web",
                    max_length=255,
                    help="In the preferred project folder. Leave empty to keep the name it has.",
                ),
                timeout=4 * 3600,
            ),
            _action("start", "Start Docker containers", "docker start.", _CONTAINERS),
            _action("stop", "Stop Docker containers", "docker stop.", _CONTAINERS),
            _action(
                "restart_container", "Restart Docker containers", "docker restart.", _CONTAINERS
            ),
            _action(
                "remove",
                "Remove Docker containers",
                "docker rm -f: stop them if they run, and remove them. Their volumes stay.",
                _CONTAINERS,
            ),
            _action(
                "logs",
                "Show the log of a Docker container",
                "The last lines that the container wrote.",
                InputField(name="container", label="Container", required=True, max_length=128),
                InputField(
                    name="lines",
                    label="Lines",
                    type=FieldType.NUMBER,
                    default=200,
                    min=1,
                    max=5000,
                ),
                workflow=False,
                timeout=120,
                reads_only=True,
            ),
            _action(
                "scan",
                "Scan Docker images for CVEs",
                "Run Trivy in a container on the host to find CVEs in the images of its "
                "containers, with their dependencies. Only on hosts whose Docker settings "
                "allow it.",
                InputField(
                    name="project",
                    label="Compose file",
                    placeholder="/opt/stacks/web/compose.yaml",
                    max_length=1000,
                    help="Only the images of this compose project. Empty: all images on the host.",
                    suggest=Suggest.PLUGIN,
                ),
                workflow=True,
                timeout=SCAN_TIMEOUT * 4,
                reads_only=True,  # it runs beside the containers, and changes none
            ),
            _action(
                "prune",
                "Remove unused Docker images",
                "docker image prune: remove images that no container uses.",
                InputField(
                    name="all",
                    label="Also tagged images, not only dangling ones",
                    type=FieldType.BOOL,
                    default=False,
                ),
            ),
            _action(
                "logging",
                "Change where Docker sends container logs",
                "Send the logs of containers to a syslog server, or no longer, in Docker's "
                "settings on the host, and optionally restart Docker.",
                *LOGGING_INPUTS,
                workflow=False,
                timeout=RESTART_TIMEOUT * 2,
            ),
            _inline("read_project", "Read a compose project again"),
            _inline("host_settings", "Change the Docker settings of a host"),
            _inline("edit", "Change a compose project"),
            _inline("edit_up", "Change a compose project and recreate it"),
            _inline("create", "Add a compose project"),
            _inline("create_up", "Add a compose project and start it"),
            _inline("layout", "See the standard layout of a compose file"),
            _inline("apply_layout", "Write a compose file in the standard layout"),
            _inline("back", "Go back to the project"),
        ],
        pages=[
            PageSpec(id="project", title="Project", about="project"),
            PageSpec(id="layout", title="Standard layout", about="project"),
        ],
        drawers=[
            DrawerSpec(
                id="add_project",
                title="Add a project",
                columns=3,
                actions=["create", "create_up"],
                button="Add Project",
            ),
            DrawerSpec(
                id="project",
                title="Edit project",
                columns=3,
                actions=["edit", "edit_up"],
                button="Edit project",
                icon="pencil",
                page="project",
            ),
            DrawerSpec(
                id="host",
                title="Docker settings",
                columns=2,
                actions=["host_settings"],
                host_settings=True,
            ),
        ],
        # On the page of each project at first, in place of numbers in Project Controls.
        widgets=[
            WidgetSpec(
                id="running",
                title="Running",
                description="How many containers of the project run, of how many.",
                page="project",
                usual=True,
            ),
            WidgetSpec(
                id="cves",
                title="CVEs",
                description="The CVEs in the images of the project's containers, each once.",
                page="project",
                usual=True,
                refresh_seconds=60,
            ),
            WidgetSpec(
                id="fixable",
                title="Fixable CVEs",
                description="Of the project's CVEs, those that a newer image fixes (w/Fix).",
                page="project",
                usual=True,
                refresh_seconds=60,
            ),
        ],
        panels=[
            _panel(
                "projects",
                "Compose projects",
                "The compose projects of every host, to start, stop or update, and a link to the "
                "page of each.",
                "read",
                "up",
                "down",
                "restart",
                "pull",
                "scan",
                width=9.3333,
                height=5,
                dashboard=True,
                shares=pages.FILTERS,
                kind="table",
            ),
            *(
                PanelSpec(
                    id=f"{by}_ring",
                    title=title,
                    description=f"A ring of the {what}, by host. Click a host to see only it in "
                    "the tables on the same page, and again to see all.",
                    min_width=260,
                    width=2.6667,
                    height=2.5,
                    refresh_seconds=30,
                    shares=pages.FILTERS,
                    # Only Running Projects is on the page at first, beside the projects, with
                    # CVEs per Project below it.
                    usual=by == "projects",
                    kind="ring",
                )
                for by, title, what in (
                    ("projects", "Running Projects", "compose projects that run"),
                    ("containers", "Running Containers", "containers that run"),
                    (
                        "standalone",
                        "Containers Outside Projects",
                        "running containers in no project",
                    ),
                )
            ),
            # Beside the projects, under Running Projects at first.
            PanelSpec(
                id="fixable_by_project",
                title="Fixable CVEs per Project",
                description="A ring of the CVEs in the images of each compose project that you "
                "can fix: a newer image of the same version line no longer has them, or the "
                "image is built here and has fixed packages. As in the column w/Fix. Click a "
                "project to see only its containers, and again to see all.",
                min_width=260,
                width=2.6667,
                height=2.5,
                refresh_seconds=60,
                shares=pages.FILTERS,
                kind="ring",
            ),
            PanelSpec(
                id="cves_by_project",
                title="CVEs per Project",
                description="A ring of the CVEs in the images of each compose project. Click a "
                "project to see only its containers, and again to see all.",
                min_width=260,
                width=2.6667,
                height=2.5,
                refresh_seconds=60,
                shares=pages.FILTERS,
                usual=False,
                kind="ring",  # Fixable CVEs per Project is there at first
            ),
            PanelSpec(
                id="cves_by_container",
                title="CVEs per Container",
                description="A ring of the CVEs in the image of each container. Click a container "
                "to see only it in the table, and again to see all.",
                min_width=260,
                width=4,
                height=2.5,
                refresh_seconds=60,
                shares=pages.FILTERS,
                usual=False,
                kind="ring",
            ),
            _panel(
                "containers",
                "Containers",
                "Every container on every host, to start, stop, restart or remove.",
                "read",
                *_CONTAINER_ACTIONS,
                width=7.3333,
                height=3.5,
                dashboard=True,
                shares=pages.FILTERS,
                kind="table",
            ),
            _panel(
                "hosts",
                "Hosts",
                "Every Docker host: its state, projects and containers that run, CVEs and Docker "
                "version. Click a host to see only it in the other tables, and again to see all.",
                "read",
                "scan",
                "update",
                width=4.6667,
                height=3.5,
                dashboard=True,
                shares=pages.FILTERS,
                kind="table",
            ),
            # The page of a project, in this order, which places them: on the left Project Controls,
            # CVEs and Best practice, beside them Services and the Compose file, which end at the
            # same height, and below them Variables in .env file and Running vs compose file.
            _panel(
                "project",
                "Project Controls",
                "The buttons of the project, its folder and its type.",
                *_PROJECT_ACTIONS,
                page="project",
                width=4,
                height=3,
            ),
            _panel(
                "services",
                "Services",
                "The services in the compose file as their containers run, what they depend on, "
                "and what they share. Click a service to see only it in CVEs and Best practice.",
                *_CONTAINER_ACTIONS,
                page="project",
                width=8,
                height=6.3333,
                kind="table",
                shares=[pages.SERVICE_PICK],
            ),
            _panel(
                "cves",
                "CVEs",
                "The CVEs in the images of the project's containers and their dependencies, as "
                "Trivy found them, and a button to scan them now.",
                "scan",
                page="project",
                refresh_seconds=60,
                width=4,
                height=10.3333,
                kind="table",
                shares=[pages.SERVICE_PICK],
            ),
            _panel(
                "file",
                "Compose file",
                "The compose file as it is, or with its variables filled in. Secrets are hidden.",
                page="project",
                width=8,
                height=16.6667,
            ),
            _panel(
                "lint",
                "Best practice",
                "What could be better in the compose file, and a standard layout to propose.",
                "layout",
                page="project",
                width=4,
                height=9.6667,
                shares=[pages.SERVICE_PICK],
            ),
            _panel(
                "variables",
                "Variables in .env file",
                "The .env file of the project, and the env files of its services.",
                page="project",
                refresh_seconds=None,  # changes only by what users do here
                width=6,
                height=6.6667,
                hide_tools=True,
            ),
            _panel(
                "drift",
                "Running vs compose file",
                "What Docker runs next to what the compose file says, setting by setting.",
                page="project",
                width=6,
                height=6.6667,
                hide_tools=True,
            ),
            PanelSpec(
                id="orphans",
                title="Orphaned volumes and images",
                description="The volumes and images on one host that belong to no container and "
                "no compose project.",
                per_host=True,
                in_details=True,
                details_group="folded",
                refresh_seconds=60,
                actions=["read"],
                kind="table",
            ),
            PanelSpec(
                id="cron",
                title="Cron jobs for Docker",
                description="The cron jobs on one host that run the docker command, themselves or "
                "in a shell script.",
                per_host=True,
                in_details=True,
                details_group="open",
                refresh_seconds=60,
                actions=["read"],
                kind="table",
            ),
            PanelSpec(
                id="host_settings",
                title="Status",
                description="The scans for CVEs of one host, and where its containers log.",
                width=6,
                height=4,
                fit="height",
                per_host=True,
                in_details=True,
                actions=["scan", "read"],
            ),
            _panel(
                "layout",
                "What would change",
                "The compose file in the standard layout, line by line, to apply or keep as is.",
                "apply_layout",
                "back",
                page="layout",
                refresh_seconds=None,  # changes only by what users do here
                height=10,
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, HostState] = {}  # by host id; a copy of the cache
        self._views: dict[tuple[str, str], ProjectView] = {}  # (host id, path): memory only
        self._reading: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._tags: dict[str, tuple[list[str], datetime]] = {}  # by repository
        self._looking: dict[str, asyncio.Task[None]] = {}
        # The digest of each tag in its registry, by registry.ref(); "" if it could not be had.
        self._digests: dict[str, tuple[str, datetime]] = {}
        self._asking: dict[str, asyncio.Task[None]] = {}
        # What an image says is its version, by its repository and digest: that never changes.
        self._versions: dict[str, str] = {}
        # Host id -> its cron jobs about Docker. Memory only: a command can hold a secret.
        self._crons: dict[str, cron.CronJobs] = {}
        self._reading_crons: dict[str, asyncio.Task[None]] = {}
        self._sudo: dict[str, bool] = {}  # host id -> docker needs sudo there
        self._locks: dict[str, asyncio.Lock] = {}
        self._errors: dict[str, str] = {}  # host id -> why it could not be read
        self._scans: dict[str, HostScan] = {}  # host id -> CVEs in its images; a copy of the cache
        self._scanning: set[str] = set()  # host ids
        self._tried: dict[str, datetime] = {}  # host id -> when a scan last started
        self._started = datetime.now(UTC)  # a host never scanned waits for its schedule
        self._scheduler: asyncio.Task[None] | None = None
        self._key = secrets.token_bytes(32)  # for _seen()

    # ------------------------------------------------------------------ lifecycle
    async def setup(self) -> None:
        for key in await self.ctx.cache.keys():
            kind, _, rest = key.partition(":")
            entry = await self.ctx.cache.get(key)
            if entry is None:
                continue
            try:
                if kind == "state":
                    self._states[rest] = HostState.model_validate(entry.value)
                elif kind == "scan":
                    self._scans[rest] = HostScan.model_validate(entry.value)
                elif kind == "tags":
                    at = datetime.fromisoformat(entry.value["at"])
                    self._tags[rest] = ([str(t) for t in entry.value["tags"]], at)
                elif kind == "digest":
                    at = datetime.fromisoformat(entry.value["at"])
                    self._digests[rest] = (str(entry.value["digest"]), at)
            except (ValueError, KeyError, TypeError):  # from another version of this plugin
                await self.ctx.cache.delete(key)
        kinds = await self._kinds()  # the cache may be older
        for host_id, state in self._states.items():
            _set_kinds(state.projects, kinds.get(host_id, {}))
        self._scheduler = asyncio.create_task(self._schedule_scans())

    async def teardown(self) -> None:
        tasks = [
            *self._reading.values(),
            *self._reading_crons.values(),
            *self._looking.values(),
            *self._asking.values(),
        ]
        for task in [*tasks, *([self._scheduler] if self._scheduler else [])]:
            task.cancel()

    # ------------------------------------------------------------------ hosts
    def _hosts(self) -> list[Host]:
        found = [h for h in self.ctx.hosts() if h.connection.transport == "ssh"]
        return sorted(found, key=lambda h: h.name.lower())

    def _host(self, host_id: str) -> Host | None:
        return next((h for h in self._hosts() if h.id == host_id), None)

    def _state(self, host: Host) -> HostState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

    def _known(self) -> list[tuple[Host, HostState | None]]:
        return [(h, self._state(h)) for h in self._hosts()]

    async def suggestions(self, action: str, field: str, hosts: Sequence[Host]) -> list[Suggestion]:
        """The projects and containers on the hosts, as they were last read."""
        found = []
        for host in hosts:
            state = self._state(host)
            if state and field == "project":
                found += [Suggestion(value=p.path, label=p.title[:200]) for p in state.projects]
            elif state and field == "containers":
                names = sorted(c.name for c in state.containers)
                found += [Suggestion(value=n, label=host.name[:200]) for n in names]
        return found

    async def linked_items(self, host: Host) -> list[LinkedItem]:
        """The projects and containers on the host, as they were last read."""
        state = self._state(host)
        if state is None:
            return []
        items = []
        projects = {p.docker_name: p for p in state.projects if p.docker_name}
        for name in sorted({c.project for c in state.containers if c.project}):
            p = projects.get(name)
            items.append(
                LinkedItem(
                    id=f"project:{name}",
                    kind="Docker project",
                    name=(p.title if p else name)[:200],
                    running=any(c.running for c in state.containers if c.project == name),
                    href=pages.project_href(host, p) if p else pages.host_href(host),
                )
            )
        items += [
            LinkedItem(
                id=c.id,
                kind="Docker container",
                name=c.name[:200],
                running=c.running,
                parent=f"project:{c.project}" if c.project else "",
                href=pages.host_href(host),
                ports=c.published,
                aliases=tuple(dict.fromkeys(n for n in (c.name, c.service) if n)),
            )
            for c in sorted(state.containers, key=lambda c: c.name)
        ]
        return items

    async def _host_settings(self) -> dict[str, HostSettings]:
        entry = await self.ctx.store.get("hosts")
        found: dict[str, HostSettings] = {}
        for host_id, value in (
            entry.value if entry and isinstance(entry.value, dict) else {}
        ).items():
            try:
                found[str(host_id)] = HostSettings.model_validate(value)
            except ValueError:
                continue
        return found

    async def _settings_of(self, host: Host) -> HostSettings:
        return (await self._host_settings()).get(host.id, HostSettings())

    async def _kinds(self) -> dict[str, dict[str, str]]:
        """BUILD or RELEASE for the projects of which a user said so: host id -> path -> which."""
        entry = await self.ctx.store.get("kinds")
        value = entry.value if entry and isinstance(entry.value, dict) else {}
        return {str(k): dict(v) for k, v in value.items() if isinstance(v, dict)}

    async def _save_kind(self, host: Host, path: str, kind: str) -> None:
        """``kind``: BUILD, RELEASE, or empty to go by the compose file."""
        kinds = await self._kinds()
        of_host = kinds.setdefault(host.id, {})
        of_host.pop(path, None)
        if kind:
            of_host[path] = kind
        await self.ctx.store.set("kinds", {k: v for k, v in kinds.items() if v})
        if state := self._state(host):
            _set_kinds(state.projects, of_host)

    async def _save_host(self, params: dict[str, str]) -> ActionResult:
        """All of its drawer: Majakka's own settings, and where Docker there sends logs."""
        if (host := self._host(params.get("host", ""))) is None:
            return ActionResult(ok=False, message="No such host. Reload the page.")
        saved = await self._host_settings()
        now = saved.get(host.id, HostSettings())
        given = {
            "folders": now.folders,
            "preferred": now.preferred,
            "schedule": now.schedule,
            "skip_hidden": str(now.skip_hidden).lower(),
            "scan": str(now.scan).lower(),
        } | params
        wrong: dict[str, str] = {}
        for name, values in (
            ("folders", (given["folders"], True, "")),
            ("preferred", ("", True, given["preferred"])),
            ("schedule", ("", True, "", True, given["schedule"])),
        ):
            try:
                check_settings(*values)
            except ValueError as exc:
                wrong[name] = str(exc)
        # Where the logs go, if the user could see that and changed it.
        state = self._state(host)
        logging = state.logging if state else None
        inputs: dict[str, Any] = {}
        restart = params.get("restart") == "true"
        if logging and "logs" in params and (restart or pages.logging_changed(logging, params)):
            names = {f.name for f in LOGGING_INPUTS}
            inputs = {k: v for k, v in params.items() if k in names} | {"restart": restart}
            try:
                daemon.check(inputs)
            except ValueError as exc:
                text = str(exc)
                field = "port" if "port" in text else "tag" if "tag" in text else "server"
                wrong[field] = text
        if wrong:
            raise edit.Wrong(wrong)
        if logging and restart and params.get("confirmed") != "true":
            return ActionResult(message="", ask=pages.logging_question(host, logging))
        new = check_settings(
            given["folders"],
            given["skip_hidden"] == "true",
            given["preferred"],
            given["scan"] == "true",
            given["schedule"],
        )
        if new == now and not inputs:
            return ActionResult(message="Nothing was changed.", changed=False)
        saved[host.id] = new
        await self.ctx.store.set("hosts", {k: v.model_dump() for k, v in saved.items()})
        job, said = "", "Saved."
        if (new.folders_to_read, new.skip_hidden) != (now.folders_to_read, now.skip_hidden):
            job = await self.ctx.start_job("read", [host], {})
            said = f"Saved. Reading {host.name} again…"
        if inputs:  # the toast is about this one: it can fail
            job = await self.ctx.start_job("logging", [host], inputs)
            said = f"Saved. Changing where {host.name} logs…"
        return ActionResult(message=said, job_id=job or None)

    # ------------------------------------------------------------------ the logs of containers
    def _runs_majakka(self, host: Host) -> bool:
        """Whether Majakka is in a container on this host: its host name is then, unless it was
        given another, the start of the id of that container."""
        name = platform.node()
        state = self._state(host)
        return bool(
            re.fullmatch(r"[0-9a-f]{12}", name)
            and state
            and any(c.id.startswith(name) for c in state.containers)
        )

    async def _logging(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        """Change the log driver in Docker's own settings on the host, and restart Docker if
        asked to."""
        try:
            wanted = daemon.check(inputs)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        restart = inputs.get("restart") is True
        if restart and self._runs_majakka(host):
            return ActionResult(
                ok=False,
                message="Majakka runs in Docker on this host, and would stop halfway. Nothing was "
                "changed. Save without the restart, and then restart Docker on the host yourself: "
                "sudo systemctl restart docker",
            )
        if restart and host.id in self._scanning:
            return ActionResult(ok=False, message="A scan of this host runs. Try again after it.")
        async with self._connect(host) as t:
            result = await t.run(f"{daemon.READ}echo @@end", timeout=60, sudo=True)
            parts = sections(result.stdout)
            now = daemon.parse(parts)
            if not result.ok or "end" not in parts or now is None:
                said = result.stderr.strip()[:300] or "no answer"
                return ActionResult(ok=False, message=f"Cannot read Docker's settings: {said}")
            if now.blocked:
                return ActionResult(ok=False, message=now.blocked)
            entry = await self.ctx.store.get("logging")
            kept = dict(entry.value) if entry and isinstance(entry.value, dict) else {}
            try:
                text = daemon.content(parts)
                new, dropped = daemon.change(text, wanted, kept.get(host.id, {}))
            except ValueError as exc:
                return ActionResult(ok=False, message=str(exc))
            written = new != text
            if written:
                if wanted.on and now.file_driver != daemon.SYSLOG:
                    kept[host.id] = daemon.before(text)  # to go back to
                    await self.ctx.store.set("logging", kept)
                result = await t.run(daemon.write_command(new), timeout=60, sudo=True)
                if "@@invalid" in result.stdout:
                    said = result.stdout.replace("@@invalid", "").strip()[:300]
                    return ActionResult(
                        ok=False, message=f"Docker does not accept this, nothing changed: {said}"
                    )
                if not result.ok:
                    said = result.stderr.strip()[:300]
                    return ActionResult(ok=False, message=f"Cannot write {daemon.PATH}: {said}")
            if restart:
                command = daemon.restart_command(undo=written)
                result = await t.run(command, timeout=RESTART_TIMEOUT, sudo=True)
        if restart and not result.ok:
            if "@@restored" in result.stdout:
                message = "Docker did not start with this, so the old settings are back."
            else:
                message = f"Docker did not start. Look at {daemon.PATH} on the host" + (
                    f", and the old one, {daemon.BACKUP}." if written else "."
                )
            return ActionResult(ok=False, message=message, output=result.stderr[-MAX_OUTPUT:])
        await self._read(host)
        if not written and not restart:
            return ActionResult(message="Nothing to change.")
        done = [f"Saved in {daemon.PATH}." if written else "Nothing to change in the file."]
        if dropped:
            done.append(
                f"Syslog does not have these options, so they are gone: {', '.join(dropped)}."
            )
        done.append(
            "Docker restarted. Containers log the new way once they are created again."
            if restart
            else "It applies once Docker restarts, to containers created after that."
        )
        return ActionResult(message=" ".join(done))

    async def _added(self) -> dict[str, list[str]]:
        entry = await self.ctx.store.get("paths")
        value = entry.value if entry else {}
        return {str(k): [str(p) for p in v] for k, v in value.items()} if value else {}

    @asynccontextmanager
    async def _connect(self, host: Host) -> AsyncIterator[Any]:
        """One connection at a time to a host, so that a change never meets another."""
        async with self._locks.setdefault(host.id, asyncio.Lock()):
            async with await self.ctx.transports.open(host) as t:
                yield t

    async def _run(self, t: Any, host: Host, command: str, timeout: float = 120) -> Any:
        """Run a command, with sudo where Docker or the file needs it."""
        sudo = self._sudo.get(host.id, False)
        result = await t.run(command, timeout=timeout, sudo=sudo)
        if not sudo and DENIED in f"{result.stdout}\n{result.stderr}".lower():
            again = await t.run(command, timeout=timeout, sudo=True)
            if "docker" in f"{result.stdout}{result.stderr}".lower() and again.ok:
                self._sudo[host.id] = True  # the socket: every docker command needs it
            return again
        return result

    # ------------------------------------------------------------------ CVEs
    def _when(self, at: datetime) -> str:
        """A time as users read it: in Majakka's time zone."""
        return utc_text(at)  # the browser shows it in its own time zone

    def _next_scan(self, host: Host, settings: HostSettings) -> datetime | None:
        if not settings.scan:
            return None
        scan = self._scans.get(host.id)
        since = max(
            scan.at if scan and scan.at else self._started, self._tried.get(host.id, self._started)
        )
        try:
            return next_run(settings.schedule, self.ctx.time_zone(), since)
        except (ValueError, KeyError):  # a schedule or zone that no longer reads
            return None

    async def _schedule_scans(self) -> None:
        """Start the scans that are due, as jobs, so that they are in the activity log."""
        while True:
            await asyncio.sleep(SCHEDULER_SECONDS)
            try:
                settings = await self._host_settings()
                now = datetime.now(UTC)
                for host in self._hosts():
                    if self._state(host) is None or host.id in self._scanning:
                        continue  # not a Docker host as far as is known, or busy
                    due = self._next_scan(host, settings.get(host.id, HostSettings()))
                    if due is not None and due <= now:
                        self._tried[host.id] = now
                        await self.ctx.start_job("scan", [host], {})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - try again at the next turn
                self.ctx.logger.warning("docker.scan_schedule", error=_text(exc))

    async def _scan(self, host: Host, path: str = "") -> ActionResult:
        """All images on the host, or with ``path`` only those of that compose project."""
        if not (await self._settings_of(host)).scan:
            return ActionResult(
                ok=False, message="Scanning for CVEs is turned off in this host's Docker settings."
            )
        if host.id in self._scanning:
            return ActionResult(ok=False, message="A scan of this host is already running.")
        project = await self._project(host, path) if path else None
        self._scanning.add(host.id)
        if project is None:
            self._tried[host.id] = datetime.now(UTC)
        try:
            state = self._state(host) or await self._read(host)
            of = state.containers_of(project) if project else state.containers
            images = sorted({c.scanned_as for c in of})
            if not images:
                return ActionResult(
                    ok=False, message="No containers to scan: start the project first."
                )
            found: dict[str, ImageScan] = {}
            names = {c.scanned_as: c.image for c in of}  # the image by its name, not its id
            digests = {c.scanned_as: c.digests for c in of}
            newer: dict[str, ImageScan] = {}  # the images to move to, by name
            # A connection of its own, without the lock: a scan takes long, and only reads.
            async with await self.ctx.transports.open(host) as t:
                for image in images:
                    found[image] = await self._scan_one(t, host, image)
                    if found[image].found and not found[image].error:
                        built = self._built(state, names[image])
                        found[image].fix = await self._fix_check(
                            t, host, names[image], built, newer, found[image], digests[image]
                        )
        finally:
            self._scanning.discard(host.id)
        if project is None:  # images that no container uses any more are left out
            scan = HostScan(at=datetime.now(UTC), images=found)
        else:
            before = self._scans.get(host.id) or HostScan()
            scan = HostScan(at=before.at, images=before.images | found)
        self._scans[host.id] = scan
        try:
            await self.ctx.cache.set(f"scan:{host.id}", scan.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("docker.scan_not_cached", host=host.id, error=str(exc))
        broken = [s for s in found.values() if s.error]
        ids: dict[str, Severity] = {}
        for s in found.values():
            for v in s.found:
                ids[v.id] = max(ids.get(v.id, Severity.UNKNOWN), v.severity)
        high = sum(s >= Severity.HIGH for s in ids.values())
        message = (
            f"Scanned {len(found) - len(broken)} of {len(found)} image(s): {len(ids)} CVE(s), "
            f"{high} high or critical."
        )
        if broken and len(broken) == len(found):
            return ActionResult(ok=False, message=f"No image could be scanned: {broken[0].error}")
        if broken:
            message += " Not scanned: " + ", ".join(s.image for s in broken)[:300] + "."
        return ActionResult(message=message)

    async def _scan_one(self, t: Any, host: Host, image: str, remote: bool = False) -> ImageScan:
        result = await self._run(t, host, scan_command(image, remote), SCAN_TIMEOUT + 60)
        now = datetime.now(UTC)
        try:
            if not result.ok:
                raise ValueError("failed")
            return parse_scan(image, result.stdout, now)
        except ValueError:
            return failed(image, f"{result.stdout}\n{result.stderr}", now)

    async def _fix_check(
        self,
        t: Any,
        host: Host,
        name: str,
        built: bool,
        newer: dict[str, ImageScan],
        scan: ImageScan,
        digests: list[str],
    ) -> FixCheck:
        """Which CVEs of the image the user can get rid of, see FixCheck. ``newer``: the images
        already looked at in this scan, by name. ``scan``: of the image itself, and ``digests``:
        its RepoDigests. If the registry still has that very image under its tag, it is not
        scanned again there, which would download all of it: it has the same CVEs."""
        if built:
            return FixCheck(built=True)
        repo, tag, digest = split_image(name)
        if digest and not tag:
            return FixCheck(error="It is pinned to a digest: there is no newer image of it.")
        tag = tag or "latest"
        tags = await self._tags_now(name) if registry.listed(name) else []
        moved = registry.newest_in_line(tag, tags)
        target = f"{repo}:{moved or tag}"
        if not moved and target not in newer:
            remote = await self._digest_now(target)
            if remote and registry.same_image(target, digests, remote):
                return FixCheck(target=target, left=sorted(scan.ids()))
        if target not in newer:
            newer[target] = await self._scan_one(t, host, target, remote=True)
        there = newer[target]
        if there.error:
            return FixCheck(target=target, newer_tag=bool(moved), error=there.error)
        return FixCheck(target=target, newer_tag=bool(moved), left=sorted(there.ids()))

    @staticmethod
    def _built(state: HostState, name: str) -> bool:
        """Built on the host for a compose project, from a Dockerfile: the service of a container
        with this image has ``build``. Not by its name, which can have variables in the file."""
        projects = {p.run_name: p for p in state.projects}
        for c in state.containers:
            project = projects.get(c.project)
            if c.image == name and project is not None and not project.error:
                return c.service in project.builds
        return False

    async def _tags_now(self, image: str) -> list[str]:
        """The tags of the image, after waiting for the registry if they are not known yet."""
        tags = self._tags_of(image)
        if tags is None:
            looking = self._looking.get("/".join(registry.where(image)))
            if looking is not None:
                await asyncio.shield(looking)
            tags = self._tags_of(image) or []
        return tags

    async def _digest_now(self, image: str) -> str | None:
        """The digest of the image's tag in its registry, after waiting for the registry if it
        is not known yet."""
        found = self._remote_digest(image)
        key = registry.ref(image)
        if found is None and key is not None and (asking := self._asking.get(key)) is not None:
            await asyncio.shield(asking)
            found = self._remote_digest(image)
        return found

    # ------------------------------------------------------------------ reading
    async def _read(self, host: Host) -> HostState:
        added = (await self._added()).get(host.id, [])
        settings = await self._settings_of(host)
        command = read_command(settings.folders_to_read, added, settings.skip_hidden)
        async with self._connect(host) as t:
            result = await self._run(t, host, command, timeout=180)
            state = parse(result.stdout, host.connection.address, datetime.now(UTC))
            if state.projects:
                paths = [p.path for p in state.projects]
                texts = files((await self._run(t, host, files_command(paths), 180)).stdout)
                for p in state.projects:
                    describe(p, texts.get(p.path))
        _set_kinds(state.projects, (await self._kinds()).get(host.id, {}))
        self._states[host.id] = state
        self._crons.pop(host.id, None)  # read again when someone looks
        self._errors.pop(host.id, None)
        try:
            await self.ctx.cache.set(f"state:{host.id}", state.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("docker.not_cached", host=host.id, error=str(exc))
        return state

    async def _read_crons(self, host: Host) -> None:
        """As root if possible: only root can read the crontabs of all users."""
        now = datetime.now(UTC)
        try:
            async with self._connect(host) as t:
                as_root = True
                parts = sections((await t.run(cron.COMMAND, timeout=60, sudo=True)).stdout)
                if "end" not in parts:
                    as_root = False
                    parts = sections((await t.run(cron.COMMAND, timeout=60)).stdout)
            if "end" not in parts:
                raise RuntimeError("The host did not answer completely. Try again.")
            found = cron.CronJobs(now, cron.parse(parts.get("jobs", "")), as_root)
        except Exception as exc:  # noqa: BLE001 - shown in the panel
            found = cron.CronJobs(now, error=_text(exc))
        finally:
            self._reading_crons.pop(host.id, None)
        self._crons[host.id] = found

    def _cron_jobs(self, host: Host) -> cron.CronJobs | None:
        """None while they are read for the first time. Old ones are shown while they are read
        again."""
        found = self._crons.get(host.id)
        old = found is None or datetime.now(UTC) - found.read_at > VIEW_AGE
        if old and host.id not in self._reading_crons:
            self._reading_crons[host.id] = asyncio.create_task(self._read_crons(host))
        return found

    async def _read_project(self, host: Host, project: Project) -> ProjectView:
        async with self._connect(host) as t:
            result = await self._run(t, host, project_command(project))
            view = parse_project(result.stdout, project, datetime.now(UTC))
            if view.compose and (paths := view.compose.env_files()):
                command = env_files_command(project.directory, paths)
                found = files((await self._run(t, host, command)).stdout)
                for path in paths:
                    if (text := found.get(resolve(project.directory, path))) is not None:
                        try:
                            view.env_files[path] = EnvFile(text)
                        except ComposeError:
                            continue
        if view.text:
            describe(project, view.text)
        self._views[(host.id, project.path)] = view
        return view

    async def _read_project_later(self, host: Host, project: Project) -> None:
        try:
            await self._read_project(host, project)
        except Exception as exc:  # noqa: BLE001 - shown on the page
            self._views[(host.id, project.path)] = ProjectView(
                project=project, read_at=datetime.now(UTC), error=_text(exc)
            )
        finally:
            self._reading.pop((host.id, project.path), None)

    def _view(self, host: Host, project: Project) -> ProjectView | None:
        """What was read about a project, or None while it is read for the first time. An old
        one is shown while it is read again."""
        key = (host.id, project.path)
        view = self._views.get(key)
        old = view is None or datetime.now(UTC) - view.read_at > VIEW_AGE
        if old and key not in self._reading:
            self._reading[key] = asyncio.create_task(self._read_project_later(host, project))
        return view

    def _find(self, host_id: str, path: str) -> tuple[Host, Project] | None:
        """A project that Majakka knows, by what came from the browser."""
        host = self._host(host_id)
        state = self._state(host) if host else None
        project = state.project(path) if state else None
        return (host, project) if host and project else None

    # ------------------------------------------------------------------ tags
    def _newest(self, image: str) -> str | None:
        """The newest version of an image in its registry, if newer than its tag. None while
        the tags are looked up, for one without a version, and in registries that list none."""
        _repo, tag, _digest = split_image(image)
        return registry.newest_version(tag, self._tags_of(image) or []) if tag else None

    def _tags_of(self, image: str) -> list[str] | None:
        """The tags of an image from its registry, or None while they are looked up."""
        if not image or not registry.listed(image):
            return []
        repo = "/".join(registry.where(image))
        found = self._tags.get(repo)
        if found is not None:
            tags, at = found
            if datetime.now(UTC) - at < (TAGS_AGE if tags else TAGS_FAILED_AGE):
                return tags
        if repo not in self._looking:
            self._looking[repo] = asyncio.create_task(self._look_up(repo, image))
        return found[0] if found else None

    def _remote_digest(self, image: str) -> str | None:
        """The digest of the image's tag in its registry now, or None while it is asked for, for
        an image pinned to a digest, and if the registry does not give it."""
        key = registry.ref(image)
        if key is None:
            return None
        found = self._digests.get(key)
        if found is not None:
            digest, at = found
            if datetime.now(UTC) - at < (TAGS_AGE if digest else TAGS_FAILED_AGE):
                return digest or None
        if key not in self._asking:
            self._asking[key] = asyncio.create_task(self._ask_digest(key, image))
        return (found[0] or None) if found else None

    async def _ask_digest(self, key: str, image: str) -> None:
        try:
            digest = await registry.digest(self.ctx.transports.open_web_api, image)
        except Exception as exc:  # noqa: BLE001 - then it is not known
            self.ctx.logger.info("docker.no_digest", image=key, error=_text(exc))
            digest = ""
        finally:
            self._asking.pop(key, None)
        now = datetime.now(UTC)
        self._digests[key] = (digest, now)
        try:
            await self.ctx.cache.set(f"digest:{key}", {"digest": digest, "at": now.isoformat()})
        except ValueError:
            pass

    async def _fresh_digest(self, image: str) -> str | None:
        """The digest of the image's tag in its registry at this moment, not from the cache. None
        if the registry does not say."""
        key = registry.ref(image)
        if key is None:
            return None
        try:
            async with asyncio.timeout(REGISTRY_TIMEOUT):
                digest = await registry.digest(self.ctx.transports.open_web_api, image)
        except Exception as exc:  # noqa: BLE001 - the question says that it is not known
            self.ctx.logger.info("docker.no_digest", image=key, error=_text(exc))
            return None
        self._digests[key] = (digest, datetime.now(UTC))
        return digest

    async def _version_of(self, image: str, digest: str) -> str:
        """What the image with this digest says is its version, or "" if that is not known."""
        key = f"{'/'.join(registry.where(image))}@{digest}"
        if key not in self._versions:
            try:
                self._versions[key] = await registry.version(
                    self.ctx.transports.open_web_api, image, digest
                )
            except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
                self.ctx.logger.info("docker.no_version", image=key, error=_text(exc))
                return ""
        return self._versions[key]

    async def _find_versions(self, host: Host, found: list[Changes]) -> None:
        """Fill in the versions of the images that change, as far as they are known in time."""
        images = [i for c in found for i in c.images]
        if not images:
            return
        there: dict[str, tuple[dict[str, Any], str]] = {}
        few = asyncio.Semaphore(6)

        async def on_host(name: str) -> tuple[dict[str, Any], str] | None:
            return there.get(name)

        async def one(image: Image) -> None:
            async with few:
                await versions(image, on_host, self._fresh_digest, self._version_of)

        try:
            async with asyncio.timeout(VERSIONS_TIMEOUT):
                if names := sorted({i.name for i in images if i.on_host}):
                    async with self._connect(host) as t:
                        result = await self._run(t, host, images_command(names))
                    there = parse_images(result.stdout)
                await asyncio.gather(*map(one, images))
        except Exception as exc:  # noqa: BLE001 - then the digests have to do
            self.ctx.logger.info("docker.no_versions", host=host.id, error=_text(exc))

    async def _question(
        self,
        action: str,
        host: Host,
        project: Project | None = None,
        text: str = "",
        new: edit.Edited | None = None,
        kind: str = "",
    ) -> Question | None:
        """What to ask before an action that creates containers again, with the versions that
        change. The host is read now: its files may have changed since. Without ``project``, for
        all that run. ``new`` and ``kind``: what the user entered for it and is not saved yet."""
        pull = action in ("pull", "update")
        chosen = [project] if project else []
        done: dict[str, Changes] = {}
        problem = ""
        try:
            async with asyncio.timeout(COMPARE_TIMEOUT):
                state = await self._read(host)
                if project:
                    chosen = [state.project(project.path) or project]
                    if new:
                        chosen = [chosen[0].model_copy(update={"kind": kind})]
                else:
                    chosen = [p for p in state.projects if not p.error and _runs(state, p)]
                few = asyncio.Semaphore(4)  # connections at a time

                async def one(p: Project) -> None:
                    async with few:
                        view = await self._read_project(host, p)
                        if new:
                            view = edit.as_edited(view, new)
                        done[p.path] = await compare(p, view, state, pull, self._fresh_digest)

                async with asyncio.TaskGroup() as group:
                    for p in chosen:
                        group.create_task(one(p))
        except Exception as exc:  # noqa: BLE001 - then the question says so
            while isinstance(exc, ExceptionGroup):
                exc = exc.exceptions[0]
            problem = _text(exc)
        await self._find_versions(host, list(done.values()))
        found = [(p, done.get(p.path) or Changes(error=problem)) for p in chosen]
        return pages.question(action, host, found, text)

    def _newer_image(self, container: Container) -> bool:
        """Whether the registry has another image under the tag that the container runs, so that
        a pull would get a new one. False while that is not known, for an image built on the
        host for a compose project, and for a container that already has a newer image here,
        after a pull: it says so itself."""
        if container.outdated or not container.digests:
            return False
        # Docker's containerd store gives images built on the host a digest too, which no
        # registry has: never compare one built for a compose project with one of that name.
        state = next(
            (s for s in self._states.values() if any(c is container for c in s.containers)), None
        )
        if state is None or self._built(state, container.image):
            return False
        remote = self._remote_digest(container.image)
        if remote is None:
            return False
        return registry.same_image(container.image, container.digests, remote) is False

    async def _look_up(self, repo: str, image: str) -> None:
        try:
            tags = await registry.tags(self.ctx.transports.open_web_api, image)
        except Exception as exc:  # noqa: BLE001 - users type the tag instead
            self.ctx.logger.info("docker.no_tags", image=repo, error=_text(exc))
            tags = []
        finally:
            self._looking.pop(repo, None)
        now = datetime.now(UTC)
        self._tags[repo] = (tags, now)
        try:
            await self.ctx.cache.set(f"tags:{repo}", {"tags": tags, "at": now.isoformat()})
        except ValueError:
            pass

    # ------------------------------------------------------------------ writing
    async def _cat(self, t: Any, host: Host, path: str) -> str | None:
        """A file on the host, or None if it is not there."""
        quoted = shlex.quote(path)
        result = await self._run(
            t, host, f"[ -e {quoted} ] || exit 4; base64 < {quoted} | tr -d '\\n'"
        )
        if result.exit_status == 4:
            return None
        if not result.ok:
            raise ComposeError(f"Cannot read {path}: {result.stderr.strip()[:300]}")
        try:
            return base64.b64decode(result.stdout.strip(), validate=True).decode()
        except ValueError as exc:
            raise ComposeError(f"{path} is not a text file.") from exc

    async def _write(
        self, t: Any, host: Host, path: str, content: str, check: Project | None = None
    ) -> None:
        await self._write_all(t, host, [(path, content)], check)

    async def _write_all(
        self, t: Any, host: Host, files: list[tuple[str, str]], check: Project | None = None
    ) -> None:
        """Write files, by their paths: each to a new file next to it first, which compose checks
        together if ``check`` is the project, and then over the old ones, which are kept with
        BACKUP after their names. If compose refuses them, none is written. A new file can only be
        read by its owner, as it may hold secrets."""
        sizes = [len(content.encode()) for _, content in files]
        if sum(sizes) > MAX_WRITE:
            raise ComposeError(f"The files would be larger than {MAX_WRITE // 1024} KiB.")
        names = {path: "tmp" if i == 0 else f"tmp{i}" for i, (path, _) in enumerate(files)}
        script = "set -e; trap 'rm -f " + " ".join(f'"${n}"' for n in names.values()) + "' EXIT; "
        for path, content in files:
            data = base64.b64encode(content.encode()).decode()
            template = shlex.quote(posixpath.dirname(path) + "/.majakka-XXXXXX")
            script += f"{names[path]}=$(mktemp {template}); "
            script += f'printf %s {data} | base64 -d > "${names[path]}"; '
        if check is not None:
            given = [
                f"-f {f'"${names[f]}"' if f in names else shlex.quote(f)}" for f in check.files
            ]
            if (env := posixpath.join(check.directory, ".env")) in names:
                given.append(f'--env-file "${names[env]}"')
            name = f" -p {shlex.quote(check.docker_name)}" if check.docker_name else ""
            script += (
                f"docker compose {' '.join(given)}{name} "
                f"--project-directory {shlex.quote(check.directory)} config -q "
                "|| { echo @@invalid; exit 3; }; "
            )
        script += "; ".join(
            f"if [ -e {shlex.quote(path)} ]; then "
            f"cp -p {shlex.quote(path)} {shlex.quote(path + BACKUP)}; "
            f"else (umask 077; : > {shlex.quote(path)}); fi; "
            f'cat "${names[path]}" > {shlex.quote(path)}'
            for path, _ in files
        )
        result = await self._run(t, host, script)
        first = files[0][0]
        if "@@invalid" in result.stdout:
            said = result.stderr.strip().replace(posixpath.basename(first), "")[:500]
            raise ComposeError(
                f"Compose does not accept this change, so nothing was written: {said}"
            )
        if not result.ok:
            raise ComposeError(f"Cannot write {first}: {result.stderr.strip()[:300]}")

    async def _change(
        self,
        host: Host,
        project: Project,
        change: Callable[[Compose], str],
        expect: str = "",
    ) -> ActionResult:
        """Make one change to the compose file as it is now, and write it. ``expect``: the hash
        of the file that the user saw, if the change is only right for that one."""
        async with self._connect(host) as t:
            text = await self._cat(t, host, project.path)
            if text is None:
                raise ComposeError(f"{project.path} is not there any more.")
            if expect and _hash(text) != expect:
                raise ComposeError("The file changed since you looked at it. Look again.")
            compose = Compose(text)
            done = change(compose)
            new = compose.dump()
            if new == text:
                return ActionResult(message="Nothing to change.")
            await self._write(t, host, project.path, new, check=project)
        await self._read_project(host, project)
        return ActionResult(message=done)

    async def widget_view(self, widget_id: str, view: dict[str, str]) -> WidgetValue:
        """The widgets of the page of a project: ``view`` has its host and path."""
        found = self._find(view.get("host", ""), view.get("path", ""))
        state = self._state(found[0]) if found else None
        if found is None or state is None:
            raise LookupError("There is no such project here.")
        host, project = found
        counts = pages.project_counts(state, project, self._scans.get(host.id))
        if widget_id == "running":
            return WidgetValue(value=counts["running"], total=counts["containers"])
        if widget_id in ("cves", "fixable"):
            return WidgetValue(value=counts[widget_id])
        raise ValueError(f"Unknown widget: {widget_id}")

    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # all of them run on hosts
        try:
            if action == "read":
                state = await self._read(host)
                running = sum(c.running for c in state.containers)
                return ActionResult(
                    message=f"{len(state.containers)} container(s), {running} running, "
                    f"{len(state.projects)} compose project(s)."
                )
            if action == "git_pull":
                return await self._git_pull(host, str(inputs.get("project", "")))
            if action in ("up", "down", "restart", "pull", "rename", "relocate"):
                return await self._project_job(action, host, inputs)
            if action in ("start", "stop", "restart_container", "remove"):
                return await self._containers_job(action, host, inputs)
            if action == "logs":
                return await self._logs(host, inputs)
            if action == "scan":
                return await self._scan(host, str(inputs.get("project") or ""))
            if action == "update":
                return await self._update(host)
            if action == "logging":
                return await self._logging(host, inputs)
            if action == "prune":
                flag = " -a" if inputs.get("all") else ""
                return await self._docker(
                    host, f"docker image prune -f{flag}", "Removed unused images."
                )
        except (ComposeError, RuntimeError, ConnectionError, TimeoutError, OSError) as exc:
            if action == "read":
                self._errors[host.id] = _text(exc)
            return ActionResult(ok=False, message=_text(exc))
        raise ValueError(f"Unknown action: {action}")

    async def _docker(
        self, host: Host, command: str, done: str, timeout: float = 600
    ) -> ActionResult:
        async with self._connect(host) as t:
            result = await self._run(t, host, f"{command} 2>&1", timeout=timeout)
        output = result.stdout[-MAX_OUTPUT:]
        for key in [k for k in self._views if k[0] == host.id]:
            del self._views[key]  # what runs changed: the pages read it again
        try:
            await self._read(host)
        except Exception as exc:  # noqa: BLE001 - what was done still counts
            self.ctx.logger.info("docker.not_read", host=host.id, error=_text(exc))
        if not result.ok:
            last = output.strip().splitlines()[-1:] or ["no answer"]
            return ActionResult(
                ok=False, message=f"It did not work: {last[0][:300]}", output=output
            )
        return ActionResult(message=done, output=output)

    async def _scan_after(self, result: ActionResult, host: Host, path: str = "") -> ActionResult:
        """After new images were pulled and the containers created again: scan them now, in a job
        of its own, so that the CVEs of what runs are right at once. Not if the pull failed, the
        host is not scanned, or a scan of it already runs."""
        if not result.ok:
            return result
        note = await self._start_scan(host, path)
        return result.model_copy(update={"message": result.message + note}) if note else result

    async def _start_scan(self, host: Host, path: str = "") -> str:
        """Start a scan job of the host, or of one project, if the host is scanned; what to add
        to the message."""
        try:
            if not (await self._settings_of(host)).scan:
                return ""
            if host.id in self._scanning:
                return " A scan of this host already runs."
            await self.ctx.start_job("scan", [host], {"project": path} if path else {})
        except Exception as exc:  # noqa: BLE001 - what was done before still worked
            self.ctx.logger.warning("docker.scan_not_started", host=host.id, error=_text(exc))
            return ""
        return " Scanning the new images for CVEs."

    async def _update(self, host: Host) -> ActionResult:
        """Pull and recreate every running project, one after the other, and pull the images of
        running containers outside projects. One that fails does not stop the others."""
        state = await self._read(host)
        projects = [
            p
            for p in state.projects
            if not p.error and any(c.running for c in state.containers_of(p))
        ]
        # Not an image known only by its id, which cannot be pulled.
        images = sorted(
            {c.image for c in state.standalone if c.running and not IMAGE_ID.fullmatch(c.image)}
        )
        if not projects and not images:
            return ActionResult(message=f"Nothing runs on {host.name}.")
        output: list[str] = []
        failed: list[str] = []
        async with self._connect(host) as t:
            for p in projects:
                compose = f"docker compose {p.compose_args()}"
                command = f"{compose} {p.pull_command} 2>&1 && {compose} {p.up_command()} 2>&1"
                result = await self._run(t, host, command, timeout=3600)
                output.append(f"== {p.title}\n{result.stdout.strip()}")
                if not result.ok:
                    failed.append(p.title)
            for image in images:
                result = await self._run(t, host, f"docker pull {shlex.quote(image)} 2>&1", 1800)
                output.append(f"== {image}\n{result.stdout.strip()}")
                if not result.ok:
                    failed.append(image)
        for key in [k for k in self._views if k[0] == host.id]:
            del self._views[key]  # what runs changed: the pages read it again
        try:
            await self._read(host)
        except Exception as exc:  # noqa: BLE001 - what was done still counts
            self.ctx.logger.info("docker.not_read", host=host.id, error=_text(exc))
        done = [f"{len(projects)} project(s) updated"] if projects else []
        if images:
            done.append(
                f"the images of {len(images)} container(s) outside projects pulled: they use "
                "them once created again"
            )
        text = "; ".join(done)
        # The containers of the projects that were updated are scanned, also if others failed.
        note = await self._start_scan(host) if len(failed) < len(projects) else ""
        if failed:
            return ActionResult(
                ok=False,
                message=f"Some did not work: {', '.join(failed)}."[:300] + note,
                output="\n\n".join(output)[-MAX_OUTPUT:],
            )
        return ActionResult(
            message=text[0].upper() + text[1:] + "." + note,
            output="\n\n".join(output)[-MAX_OUTPUT:],
        )

    async def _project(self, host: Host, path: str) -> Project:
        if not COMPOSE_FILE.match(path):
            raise ComposeError(f"Not the path of a compose file: {path[:100]!r}.")
        state = self._state(host) or await self._read(host)
        project = state.project(path)
        if project is None:  # not found yet, such as a step of a workflow: read it now
            project = Project(path=path, files=[path])
            async with self._connect(host) as t:
                describe(project, await self._cat(t, host, path))
            if project.error:
                raise ComposeError(f"{path}: {project.error}")
            _set_kinds([project], (await self._kinds()).get(host.id, {}))
        return project

    async def _project_job(self, action: str, host: Host, inputs: dict[str, Any]) -> ActionResult:
        project = await self._project(host, str(inputs.get("project", "")))
        compose = f"docker compose {project.compose_args()}"
        self._views.pop((host.id, project.path), None)
        up = project.up_command(bool(inputs.get("force_recreate")))
        if action == "up":
            return await self._docker(host, f"{compose} {up}", f"Started {project.title}.", 1800)
        if action == "down":
            return await self._docker(host, f"{compose} down", f"Stopped {project.title}.")
        if action == "restart":
            # Created again, so that it runs as the compose file now says, under the name compose
            # gives it on the command line too.
            command = f"{compose} down && docker compose {project.compose_args(False)} {up}"
            return await self._docker(host, command, f"Restarted {project.title}.", 1800)
        if action == "pull":
            command = f"{compose} {project.pull_command} && {compose} {up}"
            result = await self._docker(host, command, f"Updated {project.title}.", 3600)
            return await self._scan_after(result, host, project.path)
        if action == "relocate":
            return await self._relocate(host, project.path, str(inputs.get("folder") or ""))
        return await self._rename(
            host, project, str(inputs.get("name", "")), bool(inputs.get("recreate"))
        )

    async def _git_pull(self, host: Host, path: str) -> ActionResult:
        """As root, whoever owns the folder. Only forward: root never makes a merge commit."""
        project = await self._project(host, path)
        async with self._connect(host) as t:
            result = await t.run(git_pull_command(project.directory), timeout=600, sudo=True)
        self._views.pop((host.id, project.path), None)
        output = hide_logins(result.stdout)[-MAX_OUTPUT:]
        if not result.ok:
            why = hide_logins(result.stderr).strip() or output.strip() or "no answer"
            lines = why.splitlines()
            first = next((x for x in lines if x.startswith(("error:", "fatal:"))), lines[-1])
            return ActionResult(
                ok=False,
                message=f"git pull did not work: {first[:300]}",
                output=f"{output}\n{why}".strip()[-MAX_OUTPUT:],
            )
        try:
            await self._read(host)  # the compose file can be another one now
        except Exception as exc:  # noqa: BLE001 - the pull still worked
            self.ctx.logger.info("docker.not_read", host=host.id, error=_text(exc))
        moved = re.search(r"^Updating (\w+)\.\.(\w+)$", output, re.M)
        if not moved:
            return ActionResult(message=f"{project.title} is up to date.", output=output)
        return ActionResult(
            message=f"Pulled {project.title}: {moved[1]} to {moved[2]}. Start (up) builds it.",
            output=output,
        )

    async def _rename(
        self, host: Host, project: Project, name: str, recreate: bool
    ) -> ActionResult:
        name = check_project_name(name)
        old = f"docker compose {project.compose_args()}"
        state = self._state(host)
        running = bool(state and any(c.running for c in state.containers_of(project)))
        recreate = recreate and running
        if recreate:
            stopped = await self._docker(host, f"{old} down", "Stopped.")
            if not stopped.ok:
                return stopped
        renamed = Project(path=project.path, files=project.files, name=name)
        try:
            await self._change(host, renamed, lambda c: _set_name(c, name))
        except ComposeError:
            if recreate:  # bring it back as it was
                await self._docker(host, f"{old} up -d", "Started again.")
            raise
        if recreate:
            new = f"docker compose {renamed.compose_args()}"
            started = await self._docker(
                host, f"{new} {project.up_command()}", f"Renamed {project.title} to {name}."
            )
            return started
        await self._read(host)
        note = f" It runs as {project.docker_name} until it is recreated." if running else ""
        return ActionResult(message=f"Renamed {project.title} to {name}.{note}")

    async def _relocate(self, host: Host, path: str, folder: str) -> ActionResult:
        """Move the folder of a project to the preferred one. Whatever goes wrong on the way, the
        project is put back and started again as it was."""
        state = await self._read(host)  # as it is now: it is about to be stopped
        project = state.project(path)
        if project is None:
            raise ComposeError(f"{path} is not one of the projects of {host.name}.")
        settings = await self._settings_of(host)
        new = relocate.check(project, state, settings, folder)
        old, after = project.directory, relocate.moved(project, new)
        containers = state.containers_of(project)
        if any(c.id.startswith(platform.node()) for c in containers) and self._runs_majakka(host):
            raise ComposeError("Majakka itself runs in this project, and would stop halfway.")
        running = any(c.running for c in containers)
        compose = f"docker compose {project.compose_args()}"
        now = f"docker compose {after.compose_args()}"
        start = "up -d" if running else "up --no-start"  # stopped containers are made again too
        original = ""  # the compose file, if its name was written to it
        in_new = False  # whether the new folder is there, and Majakka made it
        output: list[str] = []

        async def docker(command: str, timeout: float = 1800) -> bool:
            result = await self._run(t, host, f"{command} 2>&1", timeout=timeout)
            output.append(result.stdout.strip())
            return bool(result.ok)

        async def root(command: str, timeout: float = 600) -> bool:
            result = await t.run(command, timeout=timeout, sudo=True)
            output.append(f"{result.stdout}\n{result.stderr}".strip())
            return bool(result.ok)

        async def read(command: str) -> Any:
            return relocate.config((await self._run(t, host, command)).stdout)

        async def problem() -> str:
            """Do it. Returns what went wrong, or "" if nothing did."""
            nonlocal in_new, original
            if containers and not await docker(f"{compose} down"):
                return "Its containers could not be stopped"
            if not await root(relocate.move_command(old, new), 3 * 3600):
                return "The folder could not be moved"
            in_new = True
            # Compose names a project after its folder if nothing else does. With another name it
            # would get new, empty volumes the next time it is created: so the file says it.
            named = relocate.name_in(await read(relocate.config_command(after, False)))
            if usual and named != usual:
                original = await self._cat(t, host, after.path) or ""
                file = Compose(original)
                file.set_name(keep)
                await self._write(t, host, after.path, file.dump(), check=after)
            found = await read(relocate.config_command(after))
            if found != relocate.as_moved(config, old, new):
                return (
                    "The project names files outside its folder with a relative path, or in it "
                    f"with a full one, such as {old}/data. Change that in the compose file first"
                )
            if containers and not await docker(f"{now} {start}"):
                return "It did not start in the new folder"
            return ""

        async def back() -> str:
            """Undo it. Returns what is left to do for the user, if that failed too."""
            if containers and in_new:  # what may have started there
                await docker(f"{now} down")
            if original:
                await self._write(t, host, after.path, original)
            undo = relocate.undo_command if in_new else relocate.return_command
            if not await root(undo(old, new), 3600):
                return f"It could not be put back either: look at {old} and {new} on the host"
            if containers and not await docker(f"{compose} {start}"):
                return f"It is in {old} again, but did not start"
            return ""

        async with self._connect(host) as t:
            users = await self._run(t, host, relocate.users_command())
            if not users.ok:
                raise ComposeError("Docker did not say which containers use the folder.")
            if others := relocate.other_users(users.stdout, project):
                raise ComposeError(f"The container {others[0]} uses the folder {old} too.")
            config = await read(relocate.config_command(project))
            if not isinstance(config, dict):
                raise ComposeError("Compose does not accept the file as it is. Fix that first.")
            usual = relocate.name_in(await read(relocate.config_command(project, False)))
            keep = project.docker_name or usual
            checked = await t.run(relocate.check_command(old, new), timeout=600, sudo=True)
            said = next(iter(re.findall(r"^@@(\w+)$", checked.stdout, re.MULTILINE)), "")
            if said in relocate.PROBLEMS:
                raise ComposeError(relocate.PROBLEMS[said].format(old=old, new=new))
            if not checked.ok or said != "ok":
                raise ComposeError(
                    f"Cannot look at the folder as root: {checked.stderr.strip()[:300]}"
                )
            try:
                wrong = await problem()
            except (ComposeError, TimeoutError, OSError, RuntimeError) as exc:  # it may be down
                wrong = _text(exc).rstrip(".")
            except asyncio.CancelledError:  # the job took too long, or Majakka stops
                await asyncio.shield(back())
                raise
            if wrong:
                try:
                    left = await back()
                except (ComposeError, TimeoutError, OSError, RuntimeError) as exc:
                    left = (
                        f"It could not be put back ({_text(exc).rstrip('.')}): look at {old} "
                        f"and {new} on the host, and start the project"
                    )
            elif not await root(relocate.finish_command(old, new), 3600):
                output.append(f"The old folder is still there: {old}")
        if not wrong and (kind := project.kind):  # it is kept by the path of the project
            await self._save_kind(host, project.path, "")
            await self._save_kind(host, after.path, kind)
        for key in [k for k in self._views if k[0] == host.id]:
            del self._views[key]
        try:
            await self._read(host)
        except Exception as exc:  # noqa: BLE001 - what was done still counts
            self.ctx.logger.info("docker.not_read", host=host.id, error=_text(exc))
        text = "\n".join(filter(None, output))[-MAX_OUTPUT:]
        if wrong:
            left = left or f"{project.title} is in {old} again, as it was"
            return ActionResult(ok=False, message=f"{wrong}. {left}.", output=text)
        note = f" Its compose file now has the name {keep}, so it keeps its volumes."
        return ActionResult(
            message=f"Moved {project.title} to {new}." + (note if original else ""), output=text
        )

    async def _containers_job(
        self, action: str, host: Host, inputs: dict[str, Any]
    ) -> ActionResult:
        names = [n.strip() for n in str(inputs.get("containers", "")).split(",") if n.strip()]
        if not names or not all(NAME.match(n) for n in names):
            return ActionResult(ok=False, message="Give the names of containers.")
        verb, done = {
            "start": ("start", "Started"),
            "stop": ("stop", "Stopped"),
            "restart_container": ("restart", "Restarted"),
            "remove": ("rm -f", "Removed"),
        }[action]
        state = self._state(host)
        if verb in ("start", "stop", "restart") and state is not None:
            command = " && ".join(state.container_commands(verb, names))
        else:
            command = f"docker {verb} {' '.join(shlex.quote(n) for n in names)}"
        return await self._docker(host, command, f"{done} {', '.join(names)}.")

    async def _logs(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        name = str(inputs.get("container", ""))
        if not NAME.match(name):
            return ActionResult(ok=False, message="Give the name of a container.")
        lines = max(1, min(5000, int(inputs.get("lines", 200))))
        command = f"docker logs --tail {lines} --timestamps {shlex.quote(name)} 2>&1"
        async with self._connect(host) as t:
            result = await self._run(t, host, command, timeout=60)
        output = result.stdout[-MAX_OUTPUT:]
        if not result.ok:
            return ActionResult(ok=False, message=output.strip()[:300] or "No log.")
        return ActionResult(message=f"The last {lines} lines of {name}.", output=output)

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        known = self._known()
        if not known:
            return pages.no_hosts()
        if panel_id in ("host_settings", "orphans", "cron"):
            host = self._host(view.get("host", ""))
            if host is None:
                return pages.no_hosts()
            if panel_id == "cron":
                return pages.cron_jobs(host, self._cron_jobs(host))
            settings = await self._settings_of(host)
            state = self._state(host)
            if panel_id == "orphans":
                return pages.orphaned(host, settings, state)
            scan = self._scans.get(host.id)
            next_scan = self._next_scan(host, settings)
            return pages.host_panel(
                host,
                settings,
                state.logging if state else None,
                self._when(scan.at) if scan and scan.at else "",
                ("scanning now" if host.id in self._scanning else self._when(next_scan))
                if next_scan
                else "",
            )
        # All panels of the main page follow all filters, but those that they set themselves:
        # they still show all to choose from.
        if panel_id == "fixable_by_project":
            scoped = pages.scope(known, view, pages.PROJECT)
            return pages.cve_ring(scoped, self._scans, "projects", fixable=True)
        if panel_id == "cves_by_project":
            return pages.cve_ring(pages.scope(known, view, pages.PROJECT), self._scans, "projects")
        if panel_id == "cves_by_container":
            scoped = pages.scope(known, view, pages.CONTAINER)
            return pages.cve_ring(scoped, self._scans, "containers")
        if panel_id.endswith("_ring"):
            return pages.ring(pages.scope(known, view, pages.HOST), panel_id.removesuffix("_ring"))
        if panel_id == "hosts":
            scoped = pages.scope(known, view, pages.HOST)
            return pages.hosts(scoped, self._errors, view, self._scans, self._when)
        if panel_id == "containers":
            return pages.containers(
                pages.scope(known, view),
                self._errors,
                view.get("only", ""),
                view.get(pages.PROJECT) or pages.ALL,
                self._scans,
                view.get(pages.CONTAINER, ""),
                self._newest,
                self._newer_image,
            )
        if panel_id == "projects":
            scoped = pages.scope(known, view, pages.PROJECT)
            settings_ = await self._host_settings()
            return pages.projects(scoped, self._errors, view, self._scans, settings_)
        found = self._find(view.get("host", ""), view.get("path", ""))
        if found is None:
            return pages.message("There is no such project here. Go back to Docker and read again.")
        host, project = found
        state = self._state(host)
        project_view = self._view(host, project)
        if state is None or project_view is None:
            return pages.reading()
        scan = self._scans.get(host.id)
        if panel_id == "project":
            move_to = relocate.destination(project, await self._settings_of(host))
            return pages.summary(host, project, project_view, state, move_to)
        picked = view.get(pages.SERVICE_PICK, "")
        if panel_id == "services":
            return pages.services(
                host, project, project_view, state, scan, picked, self._newest, self._newer_image
            )
        if panel_id == "drift":
            return pages.drift(project_view, view.get("everything") == "true")
        if panel_id == "file":
            return pages.compose_file(project_view, view.get("resolved") == "true")
        if panel_id == "lint":
            if project_view.compose is None:
                return pages.lint(host, project, project_view, [])
            found_ = findings(project_view.compose, running_name=project.docker_name)
            return pages.lint(host, project, project_view, found_, picked)
        if panel_id == "cves":
            settings = await self._settings_of(host)
            next_scan = self._next_scan(host, settings)
            blocks = pages.cve_table(
                host,
                state,
                project,
                scan,
                settings,
                next_scan,
                datetime.now(UTC),
                pages.picked_service(project_view, picked),
                view.get(pages.FIX, ""),
            )
            return PanelContent(blocks=blocks)
        if panel_id == "variables":
            return pages.env(project_view, view.get("file", ""))
        if panel_id == "layout":
            if project_view.compose is None:
                return pages.message(project_view.error or "The file cannot be read.")
            new, changes = standardize(project_view.compose, project.run_name)
            return pages.layout(
                host, project, project_view.text, new.dump(), changes, _hash(project_view.text)
            )
        raise NotImplementedError(panel_id)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        try:
            return await self._panel_action(action, params)
        except ComposeError as exc:
            return ActionResult(ok=False, message=str(exc), persistent=True)
        except (RuntimeError, ConnectionError, TimeoutError, OSError) as exc:
            return ActionResult(ok=False, message=_text(exc), persistent=True)

    async def _panel_action(self, action: str, params: dict[str, str]) -> ActionResult:
        if action == "scan":
            host_ = self._host(params.get("host", ""))
            if host_ is None:
                return ActionResult(ok=False, message="No such host. Reload the page.")
            path = params.get("path", "")
            if path and self._find(host_.id, path) is None:
                return ActionResult(ok=False, message="There is no such project. Reload the page.")
            job = await self.ctx.start_job("scan", [host_], {"project": path} if path else {})
            found = self._find(host_.id, path) if path else None
            what = found[1].title if found else host_.name
            return ActionResult(message=f"Scanning {what} for CVEs…", job_id=job)
        if action == "read":
            only = self._host(params["host"]) if params.get("host") else None
            job = await self.ctx.start_job("read", [only] if only else self._hosts(), {})
            return ActionResult(message="Reading Docker…", job_id=job)
        if action == "update":
            host_ = self._host(params.get("host", ""))
            if host_ is None:
                return ActionResult(ok=False, message="No such host. Reload the page.")
            if params.get("confirmed") != "true" and (ask := await self._question(action, host_)):
                return ActionResult(message=ask.text, ask=ask)
            job = await self.ctx.start_job("update", [host_], {})
            return ActionResult(message=f"Updating what runs on {host_.name}…", job_id=job)
        if action in _CONTAINER_ACTIONS:
            return await self._press_containers(action, params.get("selected", ""))
        found = self._find(params.get("host", ""), params.get("path", ""))
        if found is None:
            return ActionResult(ok=False, message="There is no such project. Reload the page.")
        host, project = found
        confirmed = params.get("confirmed") == "true"
        if action in ("up", "down", "restart", "pull"):
            if action != "down" and not confirmed:
                ask = await self._question(action, host, project)
                if ask:
                    return ActionResult(message=ask.text, ask=ask)
            inputs: dict[str, Any] = {"project": project.path}
            if params.get("force_recreate") == "true" and action != "down":
                inputs["force_recreate"] = True
            job = await self.ctx.start_job(action, [host], inputs)
            verb = {"up": "Starting", "down": "Stopping", "restart": "Restarting"}
            return ActionResult(
                message=f"{verb.get(action, 'Updating')} {project.title}…", job_id=job
            )
        if action == "git_pull":
            job = await self.ctx.start_job("git_pull", [host], {"project": project.path})
            return ActionResult(message=f"Pulling the code of {project.title}…", job_id=job)
        if action == "read_project":
            await self._read_project(host, project)
            return ActionResult(message=f"Read {project.title} again.", changed=False)
        if action == "back":
            return ActionResult(message="", href=pages.project_href(host, project))
        if action == "layout":
            return ActionResult(
                message="",
                href=pages.layout_href(host, project),
            )
        if action == "apply_layout":
            return await self._apply_layout(host, project, params.get("hash", ""))
        raise NotImplementedError(action)

    async def _press_containers(self, action: str, selected: str) -> ActionResult:
        chosen: dict[str, list[str]] = {}
        for line in selected.splitlines():
            name, on, host_id = line.rpartition(pages.ON)
            if not on or not NAME.match(name) or self._host(host_id) is None:
                return ActionResult(ok=False, message="No such container. Reload the page.")
            chosen.setdefault(host_id, []).append(name)
        if not chosen:
            return ActionResult(ok=False, message="Choose at least one container.")
        if action == "logs":
            host_id, (name, *_) = next(iter(chosen.items()))
            host = self._host(host_id)
            assert host is not None
            job = await self.ctx.start_job("logs", [host], {"container": name, "lines": 200})
            return ActionResult(message=f"The log of {name}: see the job.", job_id=job)
        jobs = []
        for host_id, names in chosen.items():
            host = self._host(host_id)
            assert host is not None
            jobs.append(await self.ctx.start_job(action, [host], {"containers": ",".join(names)}))
        count = sum(len(n) for n in chosen.values())
        verb = {"start": "Starting", "stop": "Stopping", "restart_container": "Restarting"}
        message = f"{verb.get(action, 'Removing')} {count} container(s)…"
        return ActionResult(message=message, job_id=jobs[0] if len(jobs) == 1 else None)

    async def _apply_layout(self, host: Host, project: Project, shown: str) -> ActionResult:
        def change(compose: Compose) -> str:
            new, _changes = standardize(compose, project.run_name)
            compose.data = new.data
            compose._indent = new._indent
            return "Wrote the file in the standard layout. The old one is next to it."

        result = await self._change(host, project, change, expect=shown)
        return ActionResult(
            ok=result.ok, message=result.message, href=pages.project_href(host, project)
        )

    # ------------------------------------------------------------------ drawers
    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        if drawer_id == "add_project":
            hosts = {h.id: h.name for h in self._hosts()}
            if not hosts:
                raise ValueError("There are no Docker hosts yet.")
            return edit.add(hosts, view.get("host") or view.get(pages.HOST, ""))
        if drawer_id == "host":
            if (of := self._host(view.get("host", ""))) is None:
                raise ValueError("There is no such Docker host.")
            state = self._state(of)
            return pages.host_drawer(
                of,
                await self._settings_of(of),
                state.logging if state else None,
                self._runs_majakka(of),
                self.ctx.time_zone(),
            )
        found = self._find(view.get("host", ""), view.get("path", ""))
        if found is None:
            raise ValueError("There is no such project here. Read Docker again.")
        host, project = found
        try:
            now = await self._read_project(host, project)  # as it is now: a Save is about this
        except (RuntimeError, ConnectionError, TimeoutError, OSError) as exc:
            raise ValueError(_text(exc)) from exc
        images = (
            {s.name: now.resolved(s.image) for s in now.compose.all_services()}
            if (now.compose)
            else {}
        )
        try:
            async with asyncio.timeout(TAGS_TIMEOUT):
                await asyncio.gather(*(self._tags_now(i) for i in images.values() if i))
        except TimeoutError:  # users type the tag instead
            pass
        tags = {name: self._tags_of(image) or [] for name, image in images.items()}
        move_to = relocate.destination(project, await self._settings_of(host))
        return edit.project(
            host, project, now, tags, self._seen(now), move_to, view.get("service", "")
        )

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        try:
            if action in ("create", "create_up"):
                return await self._create(params, action == "create_up")
            if action == "host_settings":
                return await self._save_host(params)
            found = self._find(params.get("host", ""), params.get("path", ""))
            if found is None:
                return ActionResult(ok=False, message="There is no such project. Reload the page.")
            return await self._save_project(*found, params, action == "edit_up")
        except edit.Wrong as exc:
            return ActionResult(ok=False, message="", errors=exc.fields)
        except (ValueError, RuntimeError, ConnectionError, TimeoutError, OSError) as exc:
            return ActionResult(ok=False, message=_text(exc))

    def _seen(self, view: ProjectView) -> str:
        """Says that the files are still these. With a key of its own, as they hold secrets."""
        texts = [view.text, *(f.dump() if f else "" for f in edit.files_of(view).values())]
        return hmac.new(self._key, "\0".join(texts).encode(), hashlib.sha256).hexdigest()

    async def _save_project(
        self, host: Host, project: Project, params: dict[str, str], up: bool
    ) -> ActionResult:
        """All of the drawer at once: the compose file and the files with variables, then the
        type, and what has to happen on the host after that."""
        view = await self._read_project(host, project)
        if params.get("seen") != self._seen(view):
            raise ComposeError(
                "The files changed on the host since you opened this. Close it and open it again."
            )
        new = edit.edited(project, view, params)
        state = self._state(host)
        assert state is not None  # _find() found the project in it
        title, kind = project.title, params.get("type", project.kind)
        folder = params.get("folder", "").strip()
        moved_to = ""
        if params.get("move") == "true":
            assert view.compose is not None  # or edited() had refused
            if new.compose.name_in_file != view.compose.name_in_file:
                raise edit.Wrong({"name": "Move it or rename it, one after the other."})
            if up and not _runs(state, project):
                raise edit.Wrong({"move": "It does not run: move it first, and then start it."})
            try:
                moved_to = relocate.check(project, state, await self._settings_of(host), folder)
            except ComposeError as exc:
                raise edit.Wrong({"folder": str(exc)}) from exc
        if params.get("confirmed") != "true":
            ask = await self._ask_to_save(host, project, view, new, kind, moved_to, up)
            if ask:
                return ActionResult(message=ask.text, ask=ask)

        files = [(resolve(project.directory, n), f.dump()) for n, f in new.files.items()]
        text = new.compose.dump()
        if text != view.text:
            files.insert(0, (project.path, text))
        if files:
            async with self._connect(host) as t:
                if await self._cat(t, host, project.path) != view.text:
                    raise ComposeError("The compose file changed meanwhile. Open it again.")
                await self._write_all(t, host, files, project)
        if kind != project.kind:
            await self._save_kind(host, project.path, kind)
        elif not files and not up and not moved_to:
            return ActionResult(message="Nothing to change.")
        await self._read_project(host, project)
        if moved_to:
            inputs: dict[str, Any] = {"project": project.path, "folder": folder}
            job = await self.ctx.start_job("relocate", [host], inputs)
            # The page of the project is about its old path, so not back to that one.
            return ActionResult(
                message=f"Saved. Moving {title} to {moved_to}…", job_id=job, href="/plugins/docker"
            )
        there = pages.project_href(host, project) if project.title != title else None
        if up:
            # Under a new name, what runs as the old one is removed first.
            action = "restart" if new.renamed and project.docker_name else "up"
            inputs = {"project": project.path}
            if params.get("force_recreate") == "true":
                inputs["force_recreate"] = True
            job = await self.ctx.start_job(action, [host], inputs)
            message = f"Saved. Recreating {project.title}…"
            return ActionResult(message=message, job_id=job, href=there)
        note = " Start (up) applies it." if files and _runs(state, project) else ""
        return ActionResult(message=f"Saved {project.title}.{note}", href=there)

    async def _ask_to_save(
        self,
        host: Host,
        project: Project,
        view: ProjectView,
        new: edit.Edited,
        kind: str,
        moved_to: str,
        up: bool,
    ) -> Question | None:
        """With the versions that change, by what was entered and is not written yet."""
        if moved_to:
            text = self._move_text(host, project, moved_to)
            return await self._question("relocate", host, project, text, new, kind)
        if up:
            text = f"Save {project.title}, and create the containers that changed again?"
            if new.renamed and project.docker_name:
                text = (
                    f"Save {project.title} as {new.renamed}, and create its containers again under "
                    "that name?"
                )
                if project.volumes:
                    text += (
                        f" It gets new, empty volumes: those of {project.docker_name} stay on the "
                        "host, but it no longer uses them, unless the file gives them a name."
                    )
            action = "restart" if new.renamed and project.docker_name else "up"
            return await self._question(action, host, project, text, new, kind)
        if not (versions := edit.new_versions(view, new)):
            return None
        found = Changes(rows=list(versions), deployed=True)
        text = f"Save {project.title}? Its containers get this when you start it again."
        return pages.question("save", host, [(project, found)], text)

    def _move_text(self, host: Host, project: Project, new: str) -> str:
        state = self._state(host)
        stops = " It stops while it is moved, and starts again after that."
        return (
            f"Move {project.title} from {project.directory} to {new}, with everything in its "
            f"folder?{stops if state and _runs(state, project) else ''} Workflows and scripts that "
            "name the old folder need the new one."
        )

    async def _create(self, params: dict[str, str], up: bool) -> ActionResult:
        """A new project: a folder with a compose file, and a .env if it has variables."""
        host = self._host(params.get("host", ""))
        if host is None:
            raise edit.Wrong({"host": "There is no such host. Reload the page."})
        new = edit.created(params)
        name = new.compose.name_in_file
        settings = await self._settings_of(host)
        parent = settings.preferred or next(iter(settings.folder_list), "/opt/stacks")
        folder = edit.folder_of(params, parent)
        path = posixpath.join(folder, "compose.yaml")
        state = self._state(host) or await self._read(host)
        if any(name in (p.docker_name, p.name if p.named else "") for p in state.projects):
            raise edit.Wrong({"name": f"{host.name} has a project with this name already."})
        project = Project(path=path, files=[path])
        files = [(path, new.compose.dump())]
        files += [(posixpath.join(folder, n), f.dump()) for n, f in new.files.items()]
        async with self._connect(host) as t:
            made = await self._run(t, host, _make_folder(folder))
            if "@@taken" in made.stdout:
                raise edit.Wrong({"folder": f"{folder} has a compose file or a .env already."})
            if not made.ok:
                raise ComposeError(f"Cannot make {folder}: {made.stderr.strip()[:300]}")
            try:
                await self._write_all(t, host, files, project)
            except BaseException:
                if "@@made" in made.stdout:  # only if it is empty
                    await asyncio.shield(self._run(t, host, f"rmdir {shlex.quote(folder)}"))
                raise
        if posixpath.dirname(folder) not in settings.folders_to_read:  # or it is not found again
            added = await self._added()
            added[host.id] = sorted({*added.get(host.id, []), path})
            await self.ctx.store.set("paths", added)
        await self._read(host)
        there = pages.project_href(host, Project(path=path, name=name))
        if up:
            job = await self.ctx.start_job("up", [host], {"project": path})
            return ActionResult(message=f"Added {name}. Starting it…", job_id=job, href=there)
        return ActionResult(message=f"Added {name} in {folder}.", href=there)


PLUGIN = DockerPlugin


def git_pull_command(folder: str) -> str:
    """Never asks for a login, which would wait forever. The folder can belong to another user,
    which git refuses unless told: who can write there decides what Docker builds anyway.
    Before git 2.38, safe.directory does not count here, but the owner in SUDO_UID does."""
    return (
        f"cd {shlex.quote(folder)} && SUDO_UID=$(stat -c %u .) LC_ALL=C GIT_TERMINAL_PROMPT=0 "
        "git -c 'safe.directory=*' pull --ff-only"
    )


def hide_logins(text: str) -> str:
    """Without the login that the address of a repository can have in it."""
    return re.sub(r"://[^/\s'\"]+@", "://", text)


def _runs(state: HostState, project: Project) -> bool:
    return any(c.running for c in state.containers_of(project))


def _set_kinds(projects: list[Project], kinds: dict[str, str]) -> None:
    for p in projects:
        p.kind = kinds.get(p.path, "")


def _make_folder(folder: str) -> str:
    """Make the folder of a new project. One that is there may hold data, but no project."""
    names = "compose.yaml compose.yml docker-compose.yaml docker-compose.yml .env"
    return (
        f"cd / && d={shlex.quote(folder)}; "
        f'if [ -e "$d" ]; then for f in {names}; do '
        'if [ -e "$d/$f" ] || [ ! -d "$d" ]; then echo @@taken; exit 0; fi; done; '
        'else mkdir -p "$d" && echo @@made; fi'
    )


def _set_name(c: Compose, name: str) -> str:
    c.set_name(name)
    return f"Renamed to {name}."


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _text(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "The host did not answer in time."
    if isinstance(exc, ComposeError | RuntimeError | ConnectionError | OSError | ValueError):
        return str(exc) or type(exc).__name__
    return f"Something went wrong ({type(exc).__name__})."
