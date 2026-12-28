"""The contents of the plugin's panels, made from what was read before. Nothing here connects."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Block,
    Button,
    Buttons,
    Cell,
    Chart,
    Diagram,
    Diff,
    Divider,
    Edge,
    FieldType,
    Filters,
    Form,
    Group,
    InputField,
    Link,
    Links,
    Node,
    PanelContent,
    Question,
    Series,
    Stat,
    Stats,
    Table,
    Text,
    chosen_keys,
)

from . import daemon, registry, relocate
from .changes import Changes
from .compose import RESTART, split_image
from .cves import TRIVY, VOLUME, HostScan, ImageScan, Severity, Vulnerability
from .envfile import EnvFile, interpolate, is_secret, mask_secrets, masked
from .lint import Finding, Level
from .state import (
    BUILD,
    RELEASE,
    Container,
    HostSettings,
    HostState,
    Project,
    ProjectView,
    differences,
)
from .unused import UnusedImage, UnusedVolume, size_text

OTHER = "_other"  # the choice of a tag that is not in the list
DOTENV = ".env"
Known = Sequence[tuple[Host, HostState | None]]
Row = list[Cell | Button | Links | str | int]
Scans = dict[str, HostScan]  # by host id
OK, WARNING, CRITICAL, UNKNOWN = (
    HealthStatus.OK,
    HealthStatus.WARNING,
    HealthStatus.CRITICAL,
    HealthStatus.UNKNOWN,
)
_LEVELS = {
    Level.WARNING: (WARNING, "Warning"),
    Level.ADVICE: (UNKNOWN, "Advice"),
    Level.LAYOUT: (OK, "Layout"),
}


def _page(page: str, **values: str) -> str:
    return f"/plugins/docker/pages/{page}?{urlencode(values)}"


def project_href(host: Host, project: Project) -> str:
    return _page("project", host=host.id, path=project.path, project=project.title)


def service_href(host: Host, project: Project, service: str) -> str:
    return _page("service", host=host.id, path=project.path, service=service)


def layout_href(host: Host, project: Project) -> str:
    return _page("layout", host=host.id, path=project.path, project=project.title)


def host_href(host: Host) -> str:
    return f"/plugins/docker/hosts/{quote(host.id, safe='')}"


def _host(host: Host) -> Cell:
    """A link to the page of the host in this plugin, with its settings."""
    return Cell(text=host.name, href=host_href(host))


def _save(host: Host) -> Button:
    return Button(action="host_settings", label="Save", params={"host": host.id})


def host_storage(host: Host, settings: HostSettings) -> Group:
    fields = [
        InputField(
            name="folders",
            label="Folders with compose files",
            default=settings.folders,
            placeholder="/opt, /srv",
            max_length=2000,
            help="Separated by commas. Majakka looks for compose.yaml and docker-compose.yml in "
            "these folders and one level of folders in them, such as /opt/web/compose.yaml, next "
            "to the projects that Docker knows.",
        ),
        InputField(
            name="skip_hidden",
            label="Ignore hidden folders",
            type=FieldType.BOOL,
            default=settings.skip_hidden,
            help="Leave out folders whose names start with a dot, such as .git or .trash.",
        ),
        InputField(
            name="preferred",
            label="Preferred project folder",
            default=settings.preferred,
            placeholder="/opt/stacks",
            max_length=500,
            help="Where the projects of this host should be. Majakka looks for projects here too, "
            "and the page of a project that is elsewhere has a button to move it here.",
        ),
    ]
    return Group(
        title="Project storage",
        hint="Where the compose projects of this host are.",
        blocks=[Form(fields=fields, button=_save(host))],
    )


def host_scans(
    host: Host, settings: HostSettings, zone: str = "UTC", scanned: str = "", next_scan: str = ""
) -> Group:
    fields = [
        InputField(
            name="scan",
            label="Scan images for CVEs",
            type=FieldType.BOOL,
            default=settings.scan,
            help="Majakka may run Trivy in a container on this host, with access to Docker, to "
            "find CVEs in the images of its containers and their dependencies. Docker pulls the "
            "Trivy image once, and Trivy keeps its database in the volume majakka-trivy.",
        ),
        InputField(
            name="schedule",
            label="When to scan",
            default=settings.schedule,
            placeholder="0 1 * * 0",
            cron=True,
            max_length=100,
            help="As in crontab: minute hour day month weekday, in the time zone "
            f"{zone}. 0 1 * * 0 is Sundays at 01:00.",
        ),
    ]
    blocks: list[Text | Stats | Buttons | Form | Divider] = [
        Form(fields=fields, button=_save(host))
    ]
    if settings.scan:
        about = f"Last scan: {scanned or 'never'}." + (f" Next: {next_scan}." if next_scan else "")
        blocks += [
            Divider(),
            Text(text=about, hint=True),
            Buttons(
                items=[
                    Button(
                        action="scan",
                        label="Scan for CVEs now",
                        params={"host": host.id},
                        confirm=f"Scan the images on {host.name} for CVEs now? The first scan "
                        "pulls Trivy and its database, and can take a few minutes.",
                    )
                ]
            ),
        ]
    return Group(
        title="CVE scanning",
        hint="Look for known vulnerabilities in the images of the containers.",
        blocks=blocks,
    )


def logging_fields(now: daemon.Logging) -> list[InputField]:
    """The form for the logs of containers, and the inputs of the action behind it."""
    on = {"logs": daemon.SYSLOG}
    return [
        InputField(
            name="logs",
            label="Container logs",
            type=FieldType.SELECT,
            choices={daemon.OFF: "Not to syslog", daemon.SYSLOG: "To a syslog server"},
            default=daemon.SYSLOG if now.file_driver == daemon.SYSLOG else daemon.OFF,
        ),
        InputField(
            name="protocol",
            label="Protocol",
            type=FieldType.SELECT,
            choices=daemon.PROTOCOLS,
            default=now.protocol,
            when=on,
            help="With TCP and TLS, containers cannot start while the server cannot be reached. "
            "Only TLS is encrypted, with a certificate that the host trusts.",
        ),
        InputField(
            name="server",
            label="Server",
            default=now.server,
            placeholder="syslog.example.lan",
            max_length=253,
            when=on,
            help="Its name or address, as the host reaches it.",
        ),
        InputField(
            name="port",
            label="Port",
            type=FieldType.NUMBER,
            default=now.port,
            min=1,
            max=65535,
            when=on,
            help="Usually 514, or 6514 for TLS.",
        ),
        InputField(
            name="facility",
            label="Facility",
            type=FieldType.SELECT,
            choices={f: f for f in daemon.FACILITIES},
            default=now.facility,
            when=on,
            help="By which the server can sort the messages.",
        ),
        InputField(
            name="format",
            label="Format",
            type=FieldType.SELECT,
            choices=daemon.FORMATS,
            default=now.format,
            when=on,
        ),
        InputField(
            name="tag",
            label="Tag",
            default=now.tag,
            placeholder=daemon.TAG,
            max_length=200,
            when=on,
            help="What each message is marked with. {{.Name}} is the name of the container.",
        ),
        InputField(
            name="restart",
            label="Restart Docker now",
            type=FieldType.BOOL,
            default=False,
        ),
    ]


def host_logging(host: Host, now: daemon.Logging | None, runs_majakka: bool) -> Group:
    about = (
        "Docker itself can send what containers write to a syslog server. This changes "
        f"{daemon.PATH} on the host. It applies once Docker restarts, and only to containers "
        "created after that: restart a project here to create its containers again."
    )
    blocks: list[Text | Buttons | Form] = []

    def group(*last: Text | Buttons | Form) -> Group:
        return Group(title="Syslog", hint=about, blocks=[*blocks, *last])

    if now is None:
        read = Button(action="read", label="Read now")
        return group(
            Text(text="What Docker on this host does now is not known yet.", hint=True),
            Buttons(items=[read]),
        )
    if now.blocked:
        return group(Text(text=now.blocked, status=WARNING))
    if now.pending:
        text = f"Docker has not restarted since the change: it still uses {now.driver}."
        blocks.append(Text(text=text, status=WARNING))
    elif now.driver:
        blocks.append(Text(text=f"Log driver in use: {now.driver}.", hint=True))
    if not now.known:
        text = f"{daemon.PATH} can only be read with sudo, so the form does not show what it says."
        blocks.append(Text(text=text, hint=True))
    fields = logging_fields(now)
    if runs_majakka:
        fields = [f for f in fields if f.name != "restart"]
        text = (
            "Majakka runs in Docker on this host, so it cannot restart Docker here. After saving, "
            "do it on the host: sudo systemctl restart docker"
        )
        blocks.append(Text(text=text, hint=True))
    stops = (
        "Containers go on while it does (live restore)."
        if now.live_restore
        else "That stops every container on the host. Only those with a restart policy start again."
    )
    confirm = f"Change where Docker on {host.name} sends container logs?" + (
        "" if runs_majakka else f" If you chose to restart Docker now: {stops}"
    )
    button = Button(action="logging", label="Save", params={"host": host.id}, confirm=confirm)
    return group(Form(fields=fields, button=button))


def no_hosts() -> PanelContent:
    text = "No hosts to show. Choose this plugin on a Linux host with Docker, or give it the tag."
    return PanelContent(blocks=[Text(text=text)])


def message(text: str, status: HealthStatus | None = None) -> PanelContent:
    return PanelContent(blocks=[Text(text=text, status=status)])


def reading(what: str = "the project") -> PanelContent:
    return PanelContent(blocks=[Text(text=f"Reading {what}…", hint=True)], reload_seconds=2)


def _state_status(c: Container) -> HealthStatus:
    if c.running:
        return CRITICAL if c.unhealthy else OK
    if c.state in ("restarting", "dead") or (c.state == "exited" and "(0)" not in c.status):
        return CRITICAL
    return UNKNOWN


def _refresh(known: Known) -> Button:
    times = [s.read_at for _, s in known if s]
    return Button(action="read", label="Read again", icon="refresh", last=min(times, default=None))


def _problems(known: Known, errors: dict[str, str]) -> list[Block]:
    blocks: list[Block] = []
    for host, state in known:
        if error := errors.get(host.id):
            blocks.append(Text(text=f"{host.name}: {error}", status=CRITICAL))
        elif state is None:
            blocks.append(Text(text=f"{host.name}: not read yet.", status=UNKNOWN))
    return blocks


# ------------------------------------------------------------------ the main page
ON = " on "  # between a container or project and the id of its host, in what a user selects
HOST = "on"  # the name in the view that the rings set, and that the tables follow
PROJECT = "project"  # in view: the key of the project whose containers the table shows
ALL = "all"  # in view: no project chosen
CONTAINER = "container"  # in view: the key of the container that the CVE ring chose
RINGS = {
    "projects": ("projects", "running projects"),
    "containers": ("containers", "running containers"),
    "standalone": ("containers", "running containers outside projects"),
}


FILTERS = [HOST, PROJECT, CONTAINER]  # every panel of the main page follows all of them


def scope(known: Known, view: dict[str, str], *skip: str) -> Known:
    """What the filters in ``view`` leave: of the hosts, projects and containers chosen in any
    panel, but not by ``skip``, which a panel sets itself, so that it still shows all of them
    to choose from. A host with nothing left is left out."""
    hosts = None if HOST in skip else chosen_keys(view.get(HOST, ""), [h.id for h, _ in known])
    chosen = view.get(PROJECT, "")
    projects = (
        None
        if PROJECT in skip or chosen in ("", ALL)
        else chosen_keys(chosen, [project_key(h, p) for h, s in known if s for p in s.projects])
    )
    containers = (
        None
        if CONTAINER in skip
        else chosen_keys(
            view.get(CONTAINER, ""),
            [f"{c.name}{ON}{h.id}" for h, s in known if s for c in s.containers],
        )
    )
    out: list[tuple[Host, HostState | None]] = []
    for host, state in known:
        if hosts is not None and host.id not in hosts:
            continue
        if projects is None and containers is None:
            out.append((host, state))
            continue
        if state is None:
            continue
        kept_projects = [
            p for p in state.projects if projects is None or project_key(host, p) in projects
        ]
        names = {p.docker_name for p in kept_projects if p.docker_name}
        kept = [
            c
            for c in state.containers
            if (projects is None or c.project in names)
            and (containers is None or f"{c.name}{ON}{host.id}" in containers)
        ]
        if containers is not None:
            used = {c.project for c in kept}
            kept_projects = [p for p in kept_projects if p.docker_name in used]
        if kept or kept_projects:
            out.append(
                (host, state.model_copy(update={"containers": kept, "projects": kept_projects}))
            )
    return out


def others_note(view: dict[str, str], *skip: str) -> str:
    """Says so if another panel chose what this one shows."""
    if any(view.get(k, "") not in ("", ALL) for k in FILTERS if k not in skip):
        return "Only what is chosen in the other panels: click it there again for all."
    return ""


def chosen_hosts(known: Known, view: dict[str, str]) -> Known:
    """The hosts that a user chose in a ring, or all."""
    chosen = chosen_keys(view.get(HOST, ""), [h.id for h, _ in known])
    return [(h, s) for h, s in known if chosen is None or h.id in chosen]


def _running(state: HostState, by: str) -> int:
    if by == "projects":
        return sum(any(c.running for c in state.containers_of(p)) for p in state.projects)
    if by == "standalone":
        return sum(c.running for c in state.standalone)
    return sum(c.running for c in state.containers)


def ring(known: Known, by: str) -> PanelContent:
    """What runs, by host: projects, containers, or containers that are in no project. A click on
    a host shows only that host in the tables."""
    counts = sorted(
        ((h, _running(s, by)) for h, s in known if s), key=lambda x: (-x[1], x[0].name.lower())
    )
    if not counts:
        return PanelContent(blocks=[Text(text="Nothing read yet.", hint=True)])
    unit, what = RINGS[by]
    if not any(n for _, n in counts):
        return PanelContent(blocks=[Text(text=f"No {what}.", hint=True)])
    chart = Chart(
        kind="ring",
        title="",
        unit=unit,
        labels=[h.name for h, _ in counts],
        keys=[h.id for h, _ in counts],
        filter=HOST,
        series=[Series(name=what.capitalize(), values=[n for _, n in counts])],
    )
    return PanelContent(blocks=[chart])


PROBLEMS = "problems"  # in the Hosts table: only hosts that need attention


def _host_status(state: HostState | None, error: str) -> Cell:
    if error:
        return Cell(text=f"Cannot be read: {error}", status=CRITICAL, dot=True)
    if state is None:
        return Cell(text="Not read yet", status=UNKNOWN, dot=True)
    failing = [c for c in state.containers if _state_status(c) is CRITICAL]
    if failing:
        what = "container fails" if len(failing) == 1 else "containers fail"
        return Cell(text=f"{len(failing)} {what}", status=CRITICAL, dot=True)
    if not state.compose:
        return Cell(text="No compose plugin", status=WARNING, dot=True)
    return Cell(text="OK", status=OK, dot=True)


def _of(running: int, total: int) -> Cell:
    return Cell(text=f"{running} of {total}") if total else Cell(text="None", muted=True)


def _host_scans(state: HostState, scan: HostScan | None) -> list[ImageScan]:
    names = {c.scanned_as for c in state.containers}
    return [scan.images[i] for i in sorted(names) if i in scan.images] if scan else []


UPDATE = "Pull new images of what runs, and recreate the containers of its projects"


def _host_buttons(host: Host, state: HostState | None) -> list[Button | str]:
    if state is None:
        return ["", ""]
    return [
        Button(
            action="scan",
            label="Scan the images of its containers for CVEs now, with Trivy",
            icon="bug",
            params={"host": host.id},
        ),
        Button(
            action="update",
            label=UPDATE,
            icon="upgrade",
            params={"host": host.id},
        ),
    ]


def hosts(
    known: Known,
    errors: dict[str, str],
    view: dict[str, str],
    scans: Scans,
    when: Callable[[datetime], str],
) -> PanelContent:
    """Every Docker host. A click on a row shows only that host in the other tables, as the
    rings do, and a second click all again."""
    chosen = chosen_keys(view.get(HOST, ""), [h.id for h, _ in known])
    show = view.get("show", "")
    rows: list[Row] = []
    keys: list[str] = []
    counts = {"": 0, PROBLEMS: 0}
    for host, state in known:
        status = _host_status(state, errors.get(host.id, ""))
        counts[""] += 1
        counts[PROBLEMS] += status.status is not OK
        if show == PROBLEMS and status.status is OK:
            continue
        picked = chosen is not None and host.id in chosen
        if state is None:
            middle: Row = [Cell(text="", muted=True)] * 5
            versions, missing = "", ""
        else:
            middle = [
                _of(
                    sum(any(c.running for c in state.containers_of(p)) for p in state.projects),
                    len(state.projects),
                ),
                _of(sum(c.running for c in state.containers), len(state.containers)),
                *fix_cells(_host_scans(state, scans.get(host.id))),
            ]
            versions = f"Docker {state.version or '?'}"
            if state.compose:
                versions += f", Compose {state.compose}"
            missing = "" if state.compose else "No compose plugin"
        rows.append(
            [
                status,
                Cell(
                    text=host.name,
                    href=host_href(host),
                    os_logo=host.id,
                    below=versions,
                    below_more=missing,
                ),
                *middle,
                Cell(
                    text=when(state.read_at) if state else "-",
                    muted=True,
                    filter=HOST,
                    value=ALL if picked and len(chosen or ()) == 1 else host.id,
                    chosen=picked,
                ),
                *_host_buttons(host, state),
            ]
        )
        keys.append(host.id)
    names = {"": "All hosts", PROBLEMS: "Needing attention"}
    table = Table(
        columns=["", "Host", "Projects", "Containers", SEV, WITH_FIX, NO_FIX, "Read", "", ""],
        fixed=["Projects", "Containers", SEV, WITH_FIX, NO_FIX, "Read"],
        groups={"CVEs": [SEV, WITH_FIX, NO_FIX]},
        hidden=[SEV],  # at first; users can show it
        sort="+Host",
        rows=rows,
        keys=keys,
        lines=2,
        search=True,
        page_size=50,
        empty="Every host is fine." if counts[""] else "No hosts.",
        note="Only the host chosen: click its row again for all."
        if chosen is not None
        else others_note(view, HOST),
        tools=[_refresh(known)],
        filters=[
            InputField(
                name="show",
                label="Show",
                type=FieldType.SELECT,
                choices={k: f"{v} ({counts[k]})" for k, v in names.items()},
                default=show if show in names else "",
            )
        ],
    )
    return PanelContent(blocks=[table])


STANDALONE = "standalone"  # containers not in a compose project
UNHEALTHY = "unhealthy"  # running, but their health check fails


def _title_of(known: Known, key: str) -> str:
    for host, state in known:
        for p in state.projects if state else []:
            if project_key(host, p) == key:
                return p.title
    return "chosen"


def exposed_ports(ports: str) -> dict[str, list[str]]:
    """The ports of the host that a container publishes, by protocol, each once, from what
    docker ps says: "0.0.0.0:8080->80/tcp, :::8080->80/tcp, 5432/tcp" gives {"tcp": ["8080"]}.
    Ports that are only exposed to other containers, without "->", are not published."""
    found: dict[str, list[str]] = {}
    for part in ports.split(","):
        mapping, _, protocol = part.strip().rpartition("/")
        if "->" not in mapping:
            continue
        port = mapping.split("->", 1)[0].rpartition(":")[2]
        if port and port not in found.setdefault(protocol or "tcp", []):
            found[protocol or "tcp"].append(port)
    for numbers in found.values():
        numbers.sort(key=lambda p: int(p.split("-")[0]) if p.split("-")[0].isdigit() else 0)
    return found


def _exposed(ports: str) -> Links | Cell:
    """ "9301/tcp 1812/udp": all on one line while the table has room; if it would be wider
    than its panel, as many as fit and "N more" for the others. All of them on hover."""
    found = exposed_ports(ports)
    if not found:
        return Cell(text="", muted=True)
    items = [
        f"{port}/{protocol}"
        for protocol in sorted(found, key=lambda p: (p != "tcp", p != "udp", p))
        for port in found[protocol]
    ]
    first = items[0].split("/")[0].split("-")[0]
    return Links(
        links=[Link(text=item) for item in items],
        shown=1,  # when there is no room for all
        fit=True,
        tooltip=", ".join(items)[:300],
        sort=float(first) if first.isdigit() else None,
    )


def image_line(
    image: str, newest: Callable[[str], str | None], moved: bool = False
) -> tuple[str, str, str]:
    """The second line of a container, as Cell.below, below_marked and below_after: its image,
    with the tag in the theme colour, and the newest version there is if that is newer.
    ``moved``: the registry has another image under that tag now, so a pull gets a new one."""
    repo, tag, digest = split_image(image)
    if digest and not tag:
        return image, "", ""
    if not tag:  # docker ps leaves out latest
        if not moved:
            return image, "", ""
        repo, tag = image, "latest"
    later = newest(image)
    new = f" has a newer image in its registry{',' if later else ''}" if moved else ""
    version = f" and {later} is the latest version available" if later else ""
    return f"{repo}:", tag, f"{new}{version}"


def containers(
    known: Known,
    errors: dict[str, str],
    only: str,
    chosen: str = ALL,
    scans: Scans | None = None,
    picked: str = "",
    newest: Callable[[str], str | None] = lambda image: None,
    newer: Callable[[Container], bool] = lambda container: False,
) -> PanelContent:
    """``chosen``: the project whose containers to show. ``picked``: the container chosen in
    the ring of CVEs. ``newest``: the newest version of an image there is, if newer. ``newer``:
    whether the registry has another image under the tag that a container runs."""
    scans = scans or {}
    projects = chosen_keys(
        "" if chosen == ALL else chosen,
        [project_key(h, p) for h, s in known if s for p in s.projects],
    )
    picks = chosen_keys(
        picked, [f"{c.name}{ON}{h.id}" for h, s in known if s for c in s.containers]
    )
    rows: list[Row] = []
    keys: list[str] = []
    stopped: list[str] = []
    counts = {"": 0, "running": 0, UNHEALTHY: 0, STANDALONE: 0}  # on the hosts shown
    for host, state in known:
        if state is None:
            continue
        for c in state.containers:
            key = f"{c.name}{ON}{host.id}"
            if chosen != ALL:
                of = state.project_of(c)
                if of is None or projects is None or project_key(host, of) not in projects:
                    continue
            if picks is not None and key not in picks:
                continue
            counts[""] += 1
            counts["running"] += c.running
            counts[UNHEALTHY] += c.unhealthy
            counts[STANDALONE] += not c.project
            if (
                (only == "running" and not c.running)
                or (only == UNHEALTHY and not c.unhealthy)
                or (only == STANDALONE and c.project)
            ):
                continue
            project = state.project_of(c)
            scan = scans.get(host.id)
            rows.append(
                [
                    Cell(text=c.status or c.state, status=_state_status(c), dot=True),
                    Cell(
                        text=c.name,
                        hint=c.service if c.service and c.service != c.name else "",
                        info=f"Runs an older image: {c.image} is now another one, after a pull "
                        f"or a build. Create the container again to use it (up, for a project). "
                        f"It runs {c.image_id[:19]}."
                        if c.outdated
                        else "",
                        below=image_line(c.image, newest, newer(c))[0],
                        below_marked=image_line(c.image, newest, newer(c))[1],
                        below_after=image_line(c.image, newest, newer(c))[2],
                        below_more="an older image" if c.outdated else "",
                    ),
                    _exposed(c.ports),
                    *fix_cells(
                        [scan.images[c.scanned_as]] if scan and c.scanned_as in scan.images else []
                    ),
                    Cell(text=project.title, href=project_href(host, project))
                    if project
                    else Cell(text=c.project or "-", muted=not c.project),
                    _host(host),
                    Button(
                        action="stop" if c.running else "start",
                        label="Stop" if c.running else "Start",
                        icon="power",
                        on=c.running,
                        params={"selected": key},
                        confirm=f"Stop {c.name}?" if c.running else "",
                    ),
                    Button(
                        action="restart_container",
                        label="Restart",
                        icon="restart",
                        params={"selected": key},
                    ),
                    Button(action="logs", label="Logs", icon="search", params={"selected": key}),
                ]
            )
            keys.append(key)
            if not c.running:
                stopped.append(key)
    names = {
        "": "All containers",
        "running": "Running",
        UNHEALTHY: "Unhealthy",
        STANDALONE: "Not in a project",
    }
    blocks: list[Block] = [*_problems(known, errors)]
    blocks.append(
        Table(
            columns=[
                *("", "Container", "Exposed ports", SEV, WITH_FIX, NO_FIX, "Project", "Host"),
                *("", "", ""),
            ],
            fixed=["Container", SEV, WITH_FIX, NO_FIX, "Project", "Host"],
            groups={"CVEs": [SEV, WITH_FIX, NO_FIX]},
            lines=2,
            rows=rows,
            keys=keys,
            search=True,
            page_size=50,
            empty="No container here is of the kind chosen." if counts[""] else "No containers.",
            note=f"Only the project {_title_of(known, chosen)}: click its row again for all."
            if chosen != ALL and projects and len(projects) == 1
            else "Only the projects chosen in the ring: click it again for all."
            if chosen != ALL
            else "Only the containers chosen in the ring of CVEs: click it again for all."
            if picks is not None
            else "",
            tools=[_refresh(known)],
            filters=[
                InputField(
                    name="only",
                    label="Show",
                    type=FieldType.SELECT,
                    choices={k: f"{v} ({counts[k]})" for k, v in names.items()},
                    default=only if only in names else "",
                )
            ],
            select=[
                Button(action="start", label="Start", icon="run"),
                Button(action="stop", label="Stop", icon="stop", confirm="Stop these containers?"),
                Button(action="restart_container", label="Restart", icon="restart"),
                Button(
                    action="remove",
                    label="Remove",
                    icon="delete",
                    danger=True,
                    confirm="Remove these containers? Their volumes stay. Running ones are "
                    "stopped first.",
                ),
            ],
        )
    )
    return PanelContent(blocks=blocks)


def _project_status(project: Project, state: HostState) -> Cell:
    running = [c for c in state.containers_of(project) if c.running]
    total = len(state.containers_of(project))
    if project.error:
        return Cell(text=project.error, status=CRITICAL, dot=True)
    if not total:
        return Cell(text="Not running", status=UNKNOWN, dot=True)
    status = OK if len(running) == total else WARNING if running else UNKNOWN
    return Cell(text=f"{len(running)} of {total} running", status=status, dot=True)


DERIVED = (
    "The compose file has no name, so this is its first service. Rename the project to write a "
    "name to the file."
)


def project_key(host: Host, project: Project) -> str:
    return f"{project.path}{ON}{host.id}"


START = "Start (docker compose up -d)"


def _in_file_order(project: Project, names: set[str]) -> list[str]:
    ordered = [s for s in project.services if s in names]
    return ordered + sorted(names - set(ordered))  # no longer in the file


def _running_services(project: Project, state: HostState) -> tuple[str, str]:
    """The second line of a project: its services that run, and those whose containers are all
    stopped or exited, in the order of the file. Services without a container are in neither."""
    containers = state.containers_of(project)
    running = {c.service for c in containers if c.running}
    stopped = {c.service for c in containers if not c.running} - running
    text = f"Running services: {', '.join(_in_file_order(project, running)) or 'none'}"
    more = f"Stopped or exited services: {', '.join(_in_file_order(project, stopped))}"
    return text, more if stopped else ""


def projects(
    known: Known,
    errors: dict[str, str],
    view: dict[str, str],
    scans: Scans | None = None,
    settings: dict[str, HostSettings] | None = None,
) -> PanelContent:
    """``settings``: of each host, by its id, to say which projects are not in the folder that
    is preferred there."""
    scans, settings = scans or {}, settings or {}
    show_running = view.get("running", "true") != "false"  # at first, only those that run
    chosen = view.get(PROJECT, ALL)
    show_stopped = view.get("stopped", "false") == "true"
    rows: list[Row] = []
    keys: list[str] = []
    counts = {True: 0, False: 0}  # projects that run, and that don't, on the hosts shown
    for host, state in known:
        if state is None:
            continue
        for p in state.projects:
            params = {"host": host.id, "path": p.path}
            key = project_key(host, p)
            running = any(c.running for c in state.containers_of(p))
            counts[running] += 1
            if not (show_running if running else show_stopped):
                continue
            derived = bool(p.name) and not p.named and not p.error
            of_host = settings.get(host.id, HostSettings())
            elsewhere = bool(relocate.destination(p, of_host))
            below, below_more = ("", "") if p.error else _running_services(p, state)
            rows.append(
                [
                    Cell(
                        text=p.title,
                        href=project_href(host, p),
                        info=" ".join(
                            [
                                *(
                                    [f"Not in the preferred project folder, {of_host.preferred}."]
                                    if elsewhere
                                    else []
                                ),
                                *([DERIVED] if derived else []),
                            ]
                        )[:200],
                        below=below,
                        below_more=below_more,
                    ),
                    _project_status(p, state),
                    # A click on the row, but not on its links or buttons, shows only the
                    # containers of the project, and a second click all of them again.
                    Cell(
                        text=str(len(p.services)),
                        muted=True,
                        filter=PROJECT,
                        value=ALL if key == chosen else key,
                        chosen=key == chosen,
                    ),
                    p.networks,
                    p.volumes,
                    *fix_cells(_project_scans(state, p, scans.get(host.id))),
                    # The path of its folder, below the host and the buttons.
                    Cell(text=host.name, href=host_href(host), below=p.directory[:300]),
                    Button(
                        action="down" if running else "up",
                        label="Stop and remove the containers (down)" if running else START,
                        icon="power",
                        on=running,
                        params=params,
                        confirm=f"Stop and remove the containers of {p.title}?" if running else "",
                    ),
                    Button(action="restart", label=RESTART_UP, icon="restart", params=params),
                    Button(action="pull", label=PULL, icon="upgrade", params=params),
                    scan_button(host, p),
                ]
            )
            keys.append(key)
    blocks: list[Block] = [
        Table(
            columns=[
                *("Project", "State", "Svcs", "Nets", "Vols", SEV, WITH_FIX, NO_FIX),
                *("Host", "", "", "", ""),
            ],
            fixed=["State", "Svcs", "Nets", "Vols", SEV, WITH_FIX, NO_FIX, "Host"],
            groups={"CVEs": [SEV, WITH_FIX, NO_FIX]},
            sort="+Project",  # running first, then stopped, then partly running and failing
            rows=rows,
            keys=keys,
            favorites=True,
            lines=2,
            search=True,
            page_size=50,
            note=others_note(view, PROJECT),
            empty="No project here is in the state that the buttons show."
            if any(s and s.projects for _, s in known)
            else "No compose projects. Docker knows none, and none are in the folders in the "
            "settings of the hosts.",
            tools=[_refresh(known)],
            filters=[
                InputField(
                    name="running",
                    label=f"Running ({counts[True]})",
                    type=FieldType.BOOL,
                    default=show_running,
                    help="Projects with a container that runs",
                ),
                InputField(
                    name="stopped",
                    label=f"Not running ({counts[False]})",
                    type=FieldType.BOOL,
                    default=show_stopped,
                    help="Projects without a container that runs",
                ),
            ],
        )
    ]
    return PanelContent(blocks=blocks)


# ------------------------------------------------------------------ what is left over, and cron
VOLUMES, IMAGES = "volumes", "images"  # in view: what the table of unused things shows
SCANNER = "Majakka uses it to scan for CVEs"


def _narrowed(view: dict[str, str]) -> bool:
    """A project or container is chosen in another panel, not only a host."""
    return any(view.get(k, "") not in ("", ALL) for k in (PROJECT, CONTAINER))


def _volume_project(volume: UnusedVolume, state: HostState) -> Project | None:
    """The project that made it. One that is down has no name in Docker: then by the name that
    compose gives it, of its file or else its folder."""
    if not volume.project:
        return None
    for p in state.projects:
        if p.docker_name == volume.project:
            return p
    for p in state.projects:
        folder = re.sub(r"[^a-z0-9_-]", "", p.directory.rpartition("/")[2].lower())
        if not p.docker_name and volume.project == (p.name if p.named else folder):
            return p
    return None


def _image_project(image: UnusedImage, state: HostState) -> Project | None:
    """The first project whose compose file names the image."""
    names = {registry.ref(n) for n in image.names} - {None}
    return next(
        (p for p in state.projects if names & {registry.ref(i) for i in p.images}),
        None,
    )


def _belongs(project: Project | None, state: HostState) -> str:
    """What to know before it is removed."""
    if project is None:
        return ""
    if not state.containers_of(project):
        return "Its project is down, and may use it when it starts"
    return "Its project has containers, but none uses it"


def unused(known: Known, errors: dict[str, str], view: dict[str, str]) -> PanelContent:
    """The volumes and images that no container uses."""
    show = view.get("kind", "")
    names = {"": "All", VOLUMES: "Volumes", IMAGES: "Images"}
    counts = {"": 0, VOLUMES: 0, IMAGES: 0}
    rows: list[Row] = []

    def add(
        kind: str, host: Host, project: Project | None, name: Cell, size: int, other: str = ""
    ) -> None:
        if _narrowed(view) and project is None:
            return
        counts[""] += 1
        counts[kind] += 1
        if show in (VOLUMES, IMAGES) and show != kind:
            return
        rows.append(
            [
                name,
                "Volume" if kind == VOLUMES else "Image",
                Links(links=[Link(text=size_text(size) if size else "-")], sort=size),
                Cell(text=project.title, href=project_href(host, project))
                if project
                else Cell(text=other or "-", muted=True),
                _host(host),
            ]
        )

    for host, state in known:
        if state is None:
            continue
        for v in state.volumes or []:
            of = _volume_project(v, state)
            about = SCANNER if v.name == VOLUME else _belongs(of, state)
            if not about and v.project:
                about = f"Its project, {v.project}, was not found on the host"[:200]
            parts = [
                "No name of its own" if v.anonymous else "",
                f"driver {v.driver}" if v.driver != "local" else "",
                f"created {v.created:%Y-%m-%d}" if v.created else "",
            ]
            text = ", ".join(p for p in parts if p)
            name = Cell(
                text=f"{v.name[:12]}…" if v.anonymous else v.name,
                tooltip=v.name if v.anonymous else "",
                below=(text[:1].upper() + text[1:] or "Volume")[:300],
                below_more=about,
            )
            add(VOLUMES, host, of, name, 0, v.project)
        for i in state.images or []:
            of = _image_project(i, state)
            built = f"Built {i.created:%Y-%m-%d}" if i.created else "Image"
            also = f", also {', '.join(i.names[1:])}" if i.names[1:] else ""
            name = Cell(
                text=i.names[0] if i.names else f"No tag ({i.id.removeprefix('sha256:')[:12]})",
                below=f"{built}{also}"[:300],
                below_more=SCANNER if TRIVY in i.names else _belongs(of, state),
            )
            add(IMAGES, host, of, name, i.size)
    not_read = [
        Text(text=f"{h.name}: read it again to see what is unused.", status=UNKNOWN)
        for h, s in known
        if s and s.volumes is None and h.id not in errors
    ]
    table = Table(
        columns=["Name", "Type", "Size", "Project", "Host"],
        fixed=["Type", "Size", "Project", "Host"],
        lines=2,
        sort="+Name",
        rows=rows,
        search=True,
        page_size=50,
        empty="Containers use every volume and image." if not counts[""] else "None of this type.",
        note=others_note(view),
        tools=[_refresh(known)],
        filters=[
            InputField(
                name="kind",
                label="Show",
                type=FieldType.SELECT,
                choices={k: f"{v} ({counts[k]})" for k, v in names.items()},
                default=show if show in names else "",
            )
        ],
    )
    return PanelContent(blocks=[*_problems(known, errors), *not_read, table])


def cron(known: Known, errors: dict[str, str], view: dict[str, str]) -> PanelContent:
    """What cron does with Docker on each host."""
    rows: list[Row] = []
    notes: list[Block] = []
    for host, state in known:
        if state is None:
            continue
        if state.cron_note:
            notes.append(Text(text=f"{host.name}: {state.cron_note}", status=UNKNOWN))
        elif state.cron is None and host.id not in errors:
            notes.append(Text(text=f"{host.name}: read it again to see its jobs.", status=UNKNOWN))
        for job in state.cron or []:
            of = [p for p in state.projects if p.path in job.projects]
            if _narrowed(view) and not of:
                continue
            rows.append(
                [
                    Cell(
                        text=job.text,
                        below=f"{job.source}, as {job.user}" if job.user else job.source,
                    ),
                    job.when,
                    Links(links=[Link(text=p.title, href=project_href(host, p)) for p in of])
                    if of
                    else Cell(text="-", muted=True),
                    _host(host),
                ]
            )
    table = Table(
        columns=["Runs", "Schedule", "Project", "Host"],
        fixed=["Schedule", "Host"],
        lines=2,
        rows=rows,
        search=True,
        page_size=50,
        empty="No crontab job that was read uses Docker.",
        note=others_note(view),
        tools=[_refresh(known)],
    )
    return PanelContent(blocks=[*_problems(known, errors), *notes, table])


# ------------------------------------------------------------------ starting a project
RESTART_UP = "Restart (down, then up -d), as the compose file now says"
PULL = "Pull new images and recreate what changed"
FORCE = "Force recreate (--force-recreate)"
FORCE_HELP = "Create all containers again, also those whose configuration and image did not change."


def question(
    action: str, host: Host, projects: list[tuple[Project, Changes]], text: str = ""
) -> Question | None:
    """Asked before an action creates containers again: which versions change, and for a project
    that builds its images, whether to force recreate. None: there is nothing to ask."""
    many = action == "update"
    changes = [
        c.model_copy(update={"name": f"{p.title} / {c.name}"}) if many else c
        for p, found in projects
        for c in found.found
    ]
    notes = []
    for p, found in projects:
        of = f"{p.title}: " if many else ""
        if found.error:
            notes.append(f"{of}The versions could not be compared: {found.error}")
        if found.unknown:
            notes.append(
                f"{of}The registry did not say if there is a newer image for "
                f"{', '.join(found.unknown)}."
            )
    built = not many and any(p.built for p, _ in projects)
    if action == "up" and not changes and not notes and not built:
        return None
    if not text:
        title = projects[0][0].title if projects else ""
        text = {
            "up": f"Build the images of {title} and start it?" if built else f"Start {title}?",
            "restart": f"Restart {title}? Its containers are removed and created again."
            + (" Its images are built again." if built else ""),
            "pull": f"Pull and build the images of {title}, and recreate its containers?"
            if built
            else f"Pull the images of {title} and recreate its containers?",
            "update": f"Pull new images on {host.name} for the running projects and containers, "
            "and recreate the containers of those projects whose image changed? Containers "
            "outside projects get the new image only when they are created again.",
        }[action]
    if changes:
        text += "\n\nThese versions change:"
    elif not notes and any(found.deployed for _, found in projects):
        text += "\n\nNo version changes."
    force = InputField(name="force_recreate", label=FORCE, type=FieldType.BOOL, help=FORCE_HELP)
    return Question(
        text=text,
        columns=("Service", "Version"),
        changes=changes,
        note=" ".join(notes),
        options=[force] if built and action != "relocate" else [],
    )


# ------------------------------------------------------------------ the page of a project
def summary(
    host: Host, project: Project, view: ProjectView, state: HostState, move_to: str = ""
) -> PanelContent:
    """Its buttons in a row, and its name. ``move_to``: the folder it should be in, if it is not.
    How much of it runs, and its CVEs, are widgets in the title bar of the page."""
    params = {"host": host.id, "path": project.path}
    buttons = [
        Button(
            action="up",
            label=f"{START}, and recreate what changed",
            icon="run",
            params=params,
        ),
        Button(action="restart", label=RESTART_UP, icon="restart", params=params),
        Button(action="pull", label=PULL, icon="upgrade", params=params),
        Button(
            action="down",
            label="Stop and remove the containers (down)",
            icon="stop",
            params=params,
            confirm=f"Stop and remove the containers of {project.title}? Volumes stay.",
        ),
        Button(
            action="read_project",
            label="Read again",
            icon="refresh",
            params=params,
            last=view.read_at,
        ),
    ]
    blocks: list[Block] = [Buttons(items=buttons)]
    if len(project.files) > 1:
        others = ", ".join(project.files[1:])
        blocks.append(Text(text=f"Also uses {others}. Changes go to the first file.", hint=True))
    if view.error:
        blocks.append(Text(text=view.error, status=CRITICAL))
    if view.config_error:
        blocks.append(Text(text=f"docker compose config: {view.config_error}", status=WARNING))
    blocks.append(Divider())
    if view.compose:
        # The name, with Update beside it.
        blocks.append(
            Form(
                inline=True,
                fields=[
                    InputField(
                        name="name",
                        label="Project name",
                        default=project.name,
                        max_length=63,
                        required=True,
                    )
                ],
                button=Button(
                    action="rename",
                    label="Update",
                    primary=True,
                    params={**params, "recreate": "false"},
                ),
            )
        )
        if not project.named:  # below, so that the button stays beside the field
            blocks.append(
                Text(text="Set a project name - it will be added to the compose file.", hint=True)
            )
    found = "builds its images" if project.builds else "released images"
    blocks.append(
        Form(
            instant=True,
            fields=[
                InputField(
                    name="type",
                    label="Project type",
                    type=FieldType.SELECT,
                    choices={
                        "": f"Detect ({found})",
                        BUILD: "Builds its images",
                        RELEASE: "Released images",
                    },
                    default=project.kind,
                    narrow=True,
                    help="One that builds its images always starts with --build, and asks whether "
                    "to force recreate. Detect looks for build in the compose file.",
                )
            ],
            button=Button(action="project_type", label="Save", params=params),
        )
    )
    if move_to:
        into, _, folder = move_to.rpartition("/")
        blocks += [
            Divider(),
            Form(
                inline=True,
                fields=[
                    InputField(
                        name="folder",
                        label=f"Move to {into}/",
                        default=folder,
                        max_length=255,
                        required=True,
                    )
                ],
                button=Button(
                    action="relocate",
                    label="Move",
                    primary=True,
                    params=params,
                ),
            ),
        ]
    return PanelContent(blocks=blocks)


def _running_of(view: ProjectView, service: str) -> list[dict[str, Any]]:
    found = []
    for c in view.containers:
        labels = (c.get("Config") or {}).get("Labels") or {}
        if labels.get("com.docker.compose.service") == service:
            found.append(c)
    return found


def _service_status(view: ProjectView, service: str) -> HealthStatus:
    found = _running_of(view, service)
    if not found:
        return UNKNOWN
    states = {str((c.get("State") or {}).get("Status", "")) for c in found}
    return OK if states == {"running"} else WARNING if "running" in states else CRITICAL


SERVICE_PICK = "of_service"  # in view: the service chosen in Services, on the page of a project


def picked_service(view: ProjectView, chosen: str) -> str:
    """The service chosen in Services, if the file still has it; or else none."""
    names = view.compose.service_names if view.compose else []
    return chosen if chosen in names else ""


def services(
    host: Host,
    project: Project,
    view: ProjectView,
    state: HostState,
    scan: HostScan | None,
    chosen: str = "",
    newest: Callable[[str], str | None] = lambda image: None,
    newer: Callable[[Container], bool] = lambda container: False,
) -> PanelContent:
    """The services of the file as Containers shows containers, with their start order above
    them if one depends on another. A click on a row shows only that service in CVEs and Best
    practice, and a second click all again."""
    if view.compose is None:
        return message(view.error or "The compose file cannot be read.", CRITICAL)
    chosen = picked_service(view, chosen)
    all_services = list(view.compose.all_services())
    step = start_order({s.name: s.depends_on for s in all_services})
    nodes = [
        Node(id=s.name, label=f"{step[s.name]}. {s.name}", status=_service_status(view, s.name))
        for s in all_services
    ]
    edges = [
        Edge(source=d, target=s.name)
        for s in all_services
        for d in s.depends_on
        if d in view.compose.service_names
    ]
    running = state.containers_of(project)
    rows: list[Row] = []
    keys: list[str] = []
    for s in all_services:
        its = [c for c in running if c.service == s.name]
        key = "\n".join(f"{c.name}{ON}{host.id}" for c in its)  # the selection sends them all
        image = its[0].image if its else view.resolved(s.image) if s.image else ""
        moved = any(newer(c) for c in its)
        line = image_line(image, newest, moved) if image else ("build" if s.build else "-", "", "")
        outdated = [c for c in its if c.outdated]
        images = sorted({c.scanned_as for c in its})
        up = any(c.running for c in its)
        rows.append(
            [
                _service_state(its),
                Cell(
                    text=s.name,
                    href=service_href(host, project, s.name),
                    info=f"Runs an older image: {image} is now another one, after a pull or a "
                    "build. Create the container again to use it (up)."
                    if outdated
                    else "",
                    below=line[0],
                    below_marked=line[1],
                    below_after=line[2],
                    below_more="an older image" if outdated else "",
                ),
                _exposed(", ".join(c.ports for c in its if c.ports)),
                *fix_cells([scan.images[i] for i in images if i in scan.images] if scan else []),
                str(len(s.volumes)),
                str(len(s.environment)),
                RESTART.get(s.restart, s.restart) if s.restart else "-",
                # Not a link, as the page has one: a click on the row chooses the service.
                Cell(
                    text=host.name,
                    muted=True,
                    filter=SERVICE_PICK,
                    value=ALL if s.name == chosen else s.name,
                    chosen=s.name == chosen,
                ),
                *(
                    [
                        Button(
                            action="stop" if up else "start",
                            label="Stop" if up else "Start",
                            icon="power",
                            on=up,
                            params={"selected": key},
                            confirm=f"Stop {s.name}?" if up else "",
                        ),
                        Button(
                            action="restart_container",
                            label="Restart",
                            icon="restart",
                            params={"selected": key},
                        ),
                        Button(
                            action="logs", label="Logs", icon="search", params={"selected": key}
                        ),
                    ]
                    if its
                    else ["", "", ""]  # not created: up, in Project Controls, creates it
                ),
            ]
        )
        keys.append(key or f"{s.name} not created")
    blocks: list[Block] = []
    if edges:  # without dependencies, all start together: nothing to draw
        blocks.append(
            Diagram(
                title="Start order: the services on the left start first. Each one waits for "
                "those it depends on, where its arrows come from, so services with the same "
                "number start together.",
                nodes=nodes,
                edges=edges,
            )
        )
    blocks.append(
        Table(
            columns=[
                *("", "Service", "Exposed ports", SEV, WITH_FIX, NO_FIX),
                *("Mounts", "Variables", "Restart", "Host", "", "", ""),
            ],
            hidden=["Mounts", "Variables", "Restart"],
            search=True,  # left of the buttons for the selected rows
            fixed=["Service", SEV, WITH_FIX, NO_FIX, "Mounts", "Variables", "Restart", "Host"],
            groups={"CVEs": [SEV, WITH_FIX, NO_FIX]},
            lines=2,
            rows=rows,
            keys=keys,
            note=f"Only {chosen} in CVEs and Best practice: click its row again for all."
            if chosen
            else "",
            select=[
                Button(action="start", label="Start", icon="run"),
                Button(action="stop", label="Stop", icon="stop", confirm="Stop these services?"),
                Button(action="restart_container", label="Restart", icon="restart"),
                Button(
                    action="remove",
                    label="Remove",
                    icon="delete",
                    danger=True,
                    confirm="Remove the containers of these services? Their volumes stay. "
                    "Running ones are stopped first.",
                ),
            ],
        )
    )
    # What the services share: names under a count, as headline numbers, below the table.
    shared = [
        Stat(label=k.capitalize(), value=len(names), note=", ".join(names)[:200])
        for k in ("networks", "volumes", "secrets")
        if (names := list(view.compose.top(k)))
    ]
    if shared:
        blocks.append(Stats(items=shared))  # below the table, whose last line divides them
    return PanelContent(blocks=blocks)


def _service_state(its: list[Container]) -> Cell:
    """As in Containers for one container; for more, how many of them run."""
    if not its:
        return Cell(text="Not created", status=UNKNOWN, dot=True)
    if len(its) == 1:
        return Cell(text=its[0].status or its[0].state, status=_state_status(its[0]), dot=True)
    up = sum(c.running for c in its)
    status = OK if up == len(its) else WARNING if up else UNKNOWN
    return Cell(text=f"{up} of {len(its)} running", status=status, dot=True)


def start_order(depends_on: dict[str, list[str]]) -> dict[str, int]:
    """The step in which compose starts each service, from 1: after every service that it depends
    on. A loop, which compose refuses, does not count."""
    step: dict[str, int] = {}

    def of(name: str, seen: frozenset[str]) -> int:
        if name not in step:
            loop = seen | {name}
            before = [d for d in depends_on.get(name, []) if d in depends_on and d not in loop]
            step[name] = 1 + max((of(d, loop) for d in before), default=0)
        return step[name]

    for name in depends_on:
        of(name, frozenset())
    return step


def compose_file(view: ProjectView, resolved: bool) -> PanelContent:
    """The compose file as it is written, or with its variables filled in as compose fills them
    in, from the environment and .env, with its comments and layout. The values of what look
    like secrets are hidden either way."""
    toggle = Filters(
        buttons=True,
        fields=[
            InputField(
                name="resolved",
                label="Resolved variables",
                type=FieldType.BOOL,
                default=resolved,
                help="With the values of its variables, from the environment and .env",
            )
        ],
    )
    if not view.text:
        return message(view.error or "The compose file cannot be read.", CRITICAL)
    values = view.values()
    secrets = [
        *(v for k, v in values.items() if is_secret(k)),
        *(v.value for f in view.env_files.values() for v in f.variables if is_secret(v.key)),
    ]
    blocks: list[Block] = [toggle]
    text = view.text
    if resolved:
        text, missing = interpolate(text, values)
        if missing:
            blocks.append(
                Text(
                    text=f"Not set, so compose uses an empty value: {', '.join(missing)}. "
                    "They are left as they are written.",
                    hint=True,
                )
            )
    blocks.append(Text(text=mask_secrets(text, secrets), code=True))
    return PanelContent(blocks=blocks, subtitle=view.project.path)


def drift(view: ProjectView, everything: bool) -> PanelContent:
    if not view.config:
        text = view.config_error or "docker compose config did not answer."
        return message(f"Cannot compare: {text}", WARNING)
    rows = differences(view)
    if not view.project.docker_name:
        return message("The project has not been started: there is nothing to compare.")
    shown = rows if everything else [r for r in rows if not r.same]
    table_rows: list[Row] = [
        [
            Cell(
                text="The same" if r.same else "Different",
                status=OK if r.same else WARNING,
                dot=True,
            ),
            r.service,
            r.setting,
            r.compose,
            r.running,
        ]
        for r in shown
    ]
    different = sum(not r.same for r in rows)
    blocks: list[Block] = [
        Text(
            text=f"{different} difference(s) between the file and what runs."
            if different
            else "What runs is as the file says.",
            status=WARNING if different else OK,
        ),
    ]
    if rows:  # also with no difference, for the button that shows what is the same
        blocks.append(
            Table(
                columns=["", "Service", "Setting", "Compose file", "Running"],
                fixed=["Service"],
                rows=table_rows,
                search=True,
                page_size=50,
                empty="No differences: show what is the same to see every setting.",
                # Beside the search, in the row that is hidden at first (PanelSpec.hide_tools).
                filters=[
                    InputField(
                        name="everything",
                        label="Show what is the same",
                        type=FieldType.BOOL,
                        default=everything,
                    )
                ],
            )
        )
    return PanelContent(blocks=blocks)


def lint(
    host: Host,
    project: Project,
    view: ProjectView,
    found: list[Finding],
    chosen: str = "",
) -> PanelContent:
    """``chosen``: the service chosen in Services, whose findings alone are shown."""
    if view.compose is None:
        return message(view.error or "The compose file cannot be read.", CRITICAL)
    chosen = picked_service(view, chosen)
    layout = any(f.level is Level.LAYOUT for f in found)
    if chosen:
        found = [f for f in found if f.service == chosen]
    rows: list[Row] = [
        [
            # Layout: a list in grey, as it is only about how the file is written.
            Cell(text="Layout", symbol="list")
            if f.level is Level.LAYOUT
            else Cell(text=_LEVELS[f.level][1], status=_LEVELS[f.level][0], icon=True),
            Cell(
                text=f.service or "The whole file",
                href=service_href(host, project, f.service) if f.service else None,
                muted=not f.service,
                below=f.text[:300],
                below_wraps=True,
            ),
        ]
        for f in sorted(found, key=lambda f: list(Level).index(f.level))
    ]
    blocks: list[Block] = []
    only = f"Only {chosen}: click it in Services again for all." if chosen else ""
    if rows:
        blocks.append(Table(columns=["", "Service and finding"], rows=rows, note=only))
    else:
        what = chosen if chosen else "The file"
        blocks.append(Text(text=f"{what} follows best practice.", status=OK))
        if only:
            blocks.append(Text(text=only, hint=True))
    if layout:
        blocks.append(
            Buttons(
                items=[
                    Button(
                        action="layout",
                        label="Suggest a standard layout",
                        params={"host": host.id, "path": project.path},
                        primary=True,
                    )
                ]
            )
        )
    return PanelContent(blocks=blocks)


def env_choices(view: ProjectView) -> dict[str, str]:
    """The files with variables that a project uses: its .env, and the env_file of services."""
    choices = {DOTENV: ".env" + ("" if view.dotenv else " (not there yet)")}
    for path in view.compose.env_files() if view.compose else []:
        if path not in choices:
            choices[path] = path + ("" if path in view.env_files else " (not there yet)")
    return choices


def env(host: Host, project: Project, view: ProjectView, chosen: str) -> PanelContent:
    choices = env_choices(view)
    chosen = chosen if chosen in choices else DOTENV
    file = view.dotenv if chosen == DOTENV else view.env_files.get(chosen)
    params = {"host": host.id, "path": project.path, "file": chosen}
    blocks: list[Block] = []
    if len(choices) > 1:
        blocks.append(
            Filters(
                fields=[
                    InputField(
                        name="file",
                        label="File",
                        type=FieldType.SELECT,
                        choices=choices,
                        default=chosen,
                        narrow=True,
                    )
                ]
            )
        )
    hint = (
        "Compose fills in ${NAME} in the compose file from the .env in its folder."
        if chosen == DOTENV
        else "The services that name this env_file get these variables."
    )
    blocks.append(Text(text=hint, hint=True))
    blocks.append(_variables(file, params, "env_remove"))
    blocks.append(_set_variable(params, "env_set"))
    return PanelContent(blocks=blocks)


def _variables(file: EnvFile | None, params: dict[str, str], remove: str) -> Table:
    rows: list[Row] = [
        [
            v.key,
            masked(v.key, v.value),
            Button(
                action=remove,
                label=f"Remove {v.key}",
                icon="delete",
                params={**params, "key": v.key},
                confirm=f"Remove {v.key}?",
            ),
        ]
        for v in (file.variables if file else [])
    ]
    return Table(
        columns=["Variable", "Value", ""],
        rows=rows,
        search=True,  # hidden at first, with the row above the table (PanelSpec.hide_tools)
        empty="No variables."
        if file
        else "The file is not there yet: setting a variable makes it.",
        note="Values of variables named like a password, a token or a key are hidden.",
    )


def _set_variable(params: dict[str, str], action: str) -> Form:
    return Form(
        fields=[
            InputField(
                name="key", label="Variable", placeholder="TZ", max_length=128, required=True
            ),
            InputField(
                name="value",
                label="Value",
                placeholder="Europe/Helsinki",
                max_length=4000,
                help="Setting a variable that is there replaces its value.",
            ),
        ],
        button=Button(action=action, label="Set", icon="add", params=params),
    )


# ------------------------------------------------------------------ the page of a service
def service(
    host: Host, project: Project, view: ProjectView, name: str, tags: list[str] | None
) -> PanelContent:
    if view.compose is None or name not in view.compose.service_names:
        return message("There is no such service in the compose file. Reload the page.", WARNING)
    s = view.compose.service(name)
    params = {"host": host.id, "path": project.path, "service": name}
    repo, tag, digest = split_image(s.image)
    blocks: list[Block] = [
        Text(
            text=f"In {project.title}, {project.path} on {host.name}.",
            hint=True,
        )
    ]
    if s.build and not s.image:
        blocks.append(Text(text="It is built from a Dockerfile, so it has no image to choose."))
    fields = [
        InputField(
            name="image",
            label="Image",
            default=repo,
            placeholder="nginx",
            max_length=255,
            help="The repository, without the tag.",
        )
    ]
    current = f"{tag}@{digest}" if digest else tag
    if tags:
        choices = dict.fromkeys(tags, "")
        choices = {
            t: t for t in ([current] if current else []) + [t for t in choices if t != current]
        }
        choices[OTHER] = "Another…"
        fields.append(
            InputField(
                name="tag",
                label="Tag",
                type=FieldType.SELECT,
                choices=choices,
                default=current or OTHER,
                help="From the registry, newest first.",
            )
        )
        fields.append(
            InputField(
                name="other_tag",
                label="Another tag",
                default="" if current in choices else current,
                when={"tag": OTHER},
                placeholder="1.27-alpine",
                max_length=200,
            )
        )
    else:
        fields.append(
            InputField(
                name="tag",
                label="Tag",
                default=current,
                placeholder="latest",
                max_length=200,
                help="The registry of this image has no list that Majakka can read."
                if tags is not None
                else "Looking up the tags…",
            )
        )
    fields += [
        InputField(
            name="restart",
            label="Restart",
            type=FieldType.SELECT,
            choices=RESTART,
            default=s.restart if s.restart in RESTART else "",
            narrow=True,
        ),
        InputField(
            name="container_name",
            label="Container name",
            default=s.container_name,
            max_length=63,
            help="Empty: compose names it after the project and the service.",
        ),
    ]
    blocks.append(Form(fields=fields, button=Button(action="edit", label="Save", params=params)))
    return PanelContent(
        blocks=blocks,
        title=f"Service {name}",
        reload_seconds=3 if tags is None else None,
    )


def _list_panel(
    view: ProjectView,
    items: list[str],
    params: dict[str, str],
    what: str,
    field: InputField,
    empty: str,
) -> PanelContent:
    rows: list[Row] = [
        [
            _resolved(view, item),
            Button(
                action="edit",
                label=f"Remove {item}",
                icon="delete",
                params={**params, "what": f"{what}_remove", "value": item},
                confirm=f"Remove {item}?",
            ),
        ]
        for item in items
    ]
    return PanelContent(
        blocks=[
            Table(columns=[field.label, ""], rows=rows, empty=empty),
            Form(
                fields=[field],
                button=Button(
                    action="edit", label="Add", icon="add", params={**params, "what": f"{what}_add"}
                ),
            ),
        ]
    )


def _resolved(view: ProjectView, written: str, key: str = "") -> Cell | str:
    """A value from the compose file with its variables filled in, and as it is written in a
    hint, if that is different. Hidden if ``key`` looks like a secret."""
    value = view.resolved(written)
    shown = masked(key, value) if key else value
    return Cell(text=shown, hint=written[:80]) if value != written else shown


def ports(host: Host, project: Project, view: ProjectView, name: str) -> PanelContent:
    if view.compose is None or name not in view.compose.service_names:
        return message("There is no such service.")
    field = InputField(
        name="value",
        label="Port",
        placeholder="8080:80",
        max_length=80,
        required=True,
        help="published:target, such as 8080:80, or address:published:target/udp.",
    )
    params = {"host": host.id, "path": project.path, "service": name}
    items = view.compose.service(name).ports
    return _list_panel(view, items, params, "port", field, "No ports.")


def mounts(host: Host, project: Project, view: ProjectView, name: str) -> PanelContent:
    if view.compose is None or name not in view.compose.service_names:
        return message("There is no such service.")
    field = InputField(
        name="value",
        label="Mount",
        placeholder="./data:/data",
        max_length=1000,
        required=True,
        help="source:/path/in/container, with :ro at the end for read-only. The source is a path "
        "on the host, or the name of a volume.",
    )
    params = {"host": host.id, "path": project.path, "service": name}
    items = view.compose.service(name).volumes
    return _list_panel(view, items, params, "volume", field, "No mounts.")


def environment(host: Host, project: Project, view: ProjectView, name: str) -> PanelContent:
    if view.compose is None or name not in view.compose.service_names:
        return message("There is no such service.")
    s = view.compose.service(name)
    params = {"host": host.id, "path": project.path, "service": name, "what": "env_remove"}
    rows: list[Row] = [
        [
            key,
            Cell(text="from the shell or .env", muted=True)
            if value is None
            else _resolved(view, value, key),
            Button(
                action="edit",
                label=f"Remove {key}",
                icon="delete",
                params={**params, "key": key},
                confirm=f"Remove {key}?",
            ),
        ]
        for key, value in s.environment
    ]
    blocks: list[Block] = [
        Table(
            columns=["Variable", "Value", ""],
            rows=rows,
            empty="No variables.",
            note="Write ${NAME} to take a value from the .env file of the project.",
        ),
        _set_variable({**params, "what": "env_set"}, "edit"),
    ]
    if s.env_files:
        text = f"It also reads {', '.join(s.env_files)}: see the variables of the project."
        blocks.insert(0, Text(text=text, hint=True))
    return PanelContent(blocks=blocks)


# ------------------------------------------------------------------ the standard layout
def layout(
    host: Host, project: Project, before: str, after: str, changes: list[str], hash_: str
) -> PanelContent:
    params = {"host": host.id, "path": project.path, "hash": hash_}
    back = Button(
        action="back",
        label="Keep the file as it is",
        params={"host": host.id, "path": project.path},
    )
    if not changes or before == after:
        return PanelContent(
            blocks=[
                Text(text="The file already has the standard layout.", status=OK),
                Buttons(items=[back]),
            ]
        )
    return PanelContent(
        blocks=[
            Text(
                text="The same services with the same settings, written the standard way. "
                "Comments stay. Nothing is changed until you apply it.",
                hint=True,
            ),
            Table(columns=["What changes"], rows=[[c] for c in changes]),
            Diff(
                before=mask_secrets(before),
                after=mask_secrets(after),
                before_title="Now",
                after_title="In the standard layout",
            ),
            Buttons(
                items=[
                    Button(
                        action="apply_layout",
                        label="Apply",
                        params=params,
                        primary=True,
                        confirm="Write the file in the standard layout? A copy of the old one "
                        "is kept next to it.",
                    ),
                    back,
                ]
            ),
        ]
    )


# ---------------------------------------------------------------------- CVEs
# How each severity looks: the status sorts the column, the colour of the dot says more.
_SEVERITY: dict[Severity, tuple[HealthStatus, Any]] = {
    Severity.CRITICAL: (CRITICAL, "red"),
    Severity.HIGH: (WARNING, "orange"),
    Severity.MEDIUM: (WARNING, "yellow"),
    Severity.LOW: (UNKNOWN, "blue"),
    Severity.UNKNOWN: (UNKNOWN, "grey"),
}


def _counted(found: Sequence[Vulnerability]) -> str:
    """ "2 critical, 5 high and 1 low": each CVE once."""
    worst: dict[str, Severity] = {}
    for v in found:
        worst[v.id] = max(worst.get(v.id, Severity.UNKNOWN), v.severity)
    parts = [
        f"{n} {s.name.lower()}"
        for s in sorted(Severity, reverse=True)
        if (n := sum(w is s for w in worst.values()))
    ]
    return ", ".join(parts[:-1]) + f" and {parts[-1]}" if len(parts) > 1 else "".join(parts)


def _project_scans(state: HostState, project: Project, scan: HostScan | None) -> list[ImageScan]:
    if scan is None:
        return []
    images = {c.scanned_as for c in state.containers_of(project)}
    return [scan.images[i] for i in sorted(images) if i in scan.images]


def _fixable(found: Sequence[ImageScan]) -> set[str]:
    """The CVEs that the user can get rid of, as in the column w/Fix: those that are not in the
    newest image they can move to, or of an image built here, those with a fixed package."""
    return {i for s in found for i in s.fixable()}


def _fix_notes(scans: Sequence[ImageScan]) -> tuple[str, str]:
    """For the tooltips of w/Fix and No fix: what to do for those, and why the others are not
    known to have a fix."""
    hows = sorted({s.how for s in scans if s.how})
    unknown = []
    if any(s.fix is None and s.found and not s.error for s in scans):
        unknown.append("scan again to see which a newer image fixes")
    unknown += sorted({f"{s.image}: {s.fix.error}" for s in scans if s.fix and s.fix.error})
    to_fix = f" To fix them: {'; '.join(hows)}." if hows else ""
    why = f" Not known for all: {'; '.join(unknown)}." if unknown else ""
    return to_fix, why


def cve_ring(known: Known, scans: Scans, by: str, fixable: bool = False) -> PanelContent:
    """The CVEs of each project, or of each container: each CVE once. ``fixable``: only those
    that a newer version of a package fixes. A click on a part shows only that one in the
    tables."""
    parts: list[tuple[str, str, int]] = []  # label, key, how many
    for host, state in known:
        scan = scans.get(host.id)
        if state is None or scan is None:
            continue
        if by == "projects":
            for p in state.projects:
                found_ = _project_scans(state, p, scan)
                ids = _fixable(found_) if fixable else {i for s in found_ for i in s.ids()}
                if ids:
                    parts.append((p.title, project_key(host, p), len(ids)))
        else:
            for c in state.containers:
                found = scan.images.get(c.scanned_as)
                ids = (_fixable([found]) if fixable else found.ids()) if found else set()
                if ids:
                    parts.append((c.name, f"{c.name}{ON}{host.id}", len(ids)))
    if not parts:
        none = "No CVEs that a newer image fixes." if fixable else "No CVEs found."
        text = none if scans else "Not scanned yet."
        return PanelContent(blocks=[Text(text=text, hint=True)])
    parts.sort(key=lambda p: (-p[2], p[0].lower()))
    chart = Chart(
        kind="ring",
        title="",
        unit="CVEs",
        labels=[p[0] for p in parts],
        keys=[p[1] for p in parts],
        filter=PROJECT if by == "projects" else CONTAINER,
        series=[Series(name="CVEs", values=[p[2] for p in parts])],
    )
    return PanelContent(blocks=[chart])


def _vulnerability_href(vid: str) -> str:
    if vid.startswith("CVE-"):
        return f"https://app.opencve.io/cve/{vid}"
    if vid.startswith("GHSA-"):
        return f"https://github.com/advisories/{vid}"
    return f"https://osv.dev/vulnerability/{quote(vid)}"


def _vulnerability_link(v: Vulnerability) -> Link:
    status, _ = _SEVERITY[v.severity]
    word = v.severity.name.lower()
    pill = f"{v.score:.1f}" if v.score is not None else word[:4].capitalize()
    note = f"{word.capitalize()}{f', CVSS {v.score:.1f}' if v.score is not None else ''}"
    if v.title:
        note += f": {v.title}"
    return Link(
        text=v.id,
        href=_vulnerability_href(v.id),
        pill=pill,
        status=status if v.severity >= Severity.HIGH else None,
        note=note,
    )


def scan_button(host: Host, project: Project, primary: bool = False) -> Button:
    return Button(
        action="scan",
        label="Scan for CVEs now" if primary else "Scan its images for CVEs now, with Trivy",
        icon=None if primary else "bug",
        primary=primary,
        params={"host": host.id, "path": project.path},
    )


SEV, WITH_FIX, NO_FIX = "Sev", "w/Fix", "No fix"  # the columns of the group CVEs


def fix_cells(scans: Sequence[ImageScan]) -> tuple[Cell, Cell, Cell]:
    """The columns of the group CVEs for these images: Sev, a dot in the colour of the worst CVE;
    and how many CVEs they have, each once: those that the user can get rid of by moving to a
    newer image, or rebuilding one built here (w/Fix), and the others (No fix): see FixCheck.
    How severe they are, and what to do, is in the tooltips. All empty if none was scanned."""
    done = [s for s in scans if not s.error]
    if not done:
        errors = "; ".join(s.error for s in scans)
        if not errors:
            empty = Cell(text="", muted=True)
            return empty, empty, empty
        why = f"Not scanned: {errors}"[:200]
        unknown = Cell(text="?", muted=True, tooltip=why)
        return Cell(text=why, status=UNKNOWN, dot=True, color="grey"), unknown, unknown
    found = [v for s in done for v in s.found]
    with_fix = _fixable(done)
    to_fix, why = _fix_notes(done)
    cells = []
    for part, more in (
        ([v for v in found if v.id in with_fix], to_fix),
        ([v for v in found if v.id not in with_fix], " No newer image fixes these yet." + why),
    ):
        n = len({v.id for v in part})
        tip = f"{_counted(part)} CVEs.{more}"[:300] if n else ""
        cells.append(Cell(text=str(n), muted=not n, tooltip=tip))
    worst = max((v.severity for v in found), default=None)
    if worst is None:
        sev = Cell(text="No known CVEs", status=OK, dot=True)
    else:
        status, color = _SEVERITY[worst]
        sev = Cell(text=f"Worst: {worst.name.lower()}", status=status, dot=True, color=color)
    return sev, cells[0], cells[1]


def project_counts(state: HostState, project: Project, scan: HostScan | None) -> dict[str, int]:
    """The numbers of the widgets of the page of a project: its containers and how many run,
    and its CVEs, each once, and of them those that a newer image fixes (w/Fix). Without a
    scan, no CVEs."""
    containers = state.containers_of(project)
    done = [s for s in _project_scans(state, project, scan) if not s.error]
    return {
        "running": sum(c.running for c in containers),
        "containers": len(containers),
        "cves": len({v.id for s in done for v in s.found}),
        "fixable": len(_fixable(done)) if done else 0,
        "scanned": len(done),
    }


def _fix_line(s: ImageScan) -> str:
    """What the user can do about the CVEs of one image."""
    if s.error or not s.found:
        return ""
    total, fixable = len(s.ids()), len(s.fixable())
    if s.fix is None:
        return f"{s.image}: scan again to see which of its CVEs a newer image fixes."
    if s.fix.error:
        return f"{s.image}: a newer image could not be looked at: {s.fix.error}"
    if fixable:
        return f"{s.image}: {s.how} to fix {fixable} of its {total} CVEs."
    if s.fix.built:
        return f"{s.image} is built here: none of its CVEs has a fixed package yet."
    return f"{s.image}: {s.fix.target} has the same CVEs: no newer image fixes them yet."


FIX = "fix"  # in view: which CVEs the CVEs of a project shows
FIX_CHOICES = {"fixable": "Fixable", "nofix": "No fix", "all": "All"}


def relative(at: datetime, now: datetime) -> str:
    """How long before or after now, rounded as people say it: 5 mins, 90 mins, 3 hours, 2 days."""
    seconds = abs((at - now).total_seconds())
    minutes = round(seconds / 60)
    if minutes < 1:
        return "less than a minute"
    if minutes <= 90:
        return f"{minutes} min{'s' if minutes != 1 else ''}"
    hours = round(seconds / 3600)
    if hours < 36:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    days = round(seconds / 86400)
    return f"{days} day{'s' if days != 1 else ''}"


def _next(next_scan: datetime | None, now: datetime) -> str:
    if next_scan is None:
        return ""
    return "due now" if next_scan <= now else f"in {relative(next_scan, now)}"


def cve_table(
    host: Host,
    state: HostState,
    project: Project,
    scan: HostScan | None,
    settings: HostSettings,
    next_scan: datetime | None,
    now: datetime,
    chosen: str = "",
    fix: str = "fixable",
) -> list[Block]:
    """Each package with CVEs in the images of the project, the worst first, as the packages of
    apt are shown: the package with its version below it, the versions that fix them, and the
    CVEs. ``chosen``: the service chosen in Services, whose images alone are shown. ``fix``:
    only the CVEs that a newer image fixes (w/Fix), only the others, or all; at first those."""
    fix = fix if fix in FIX_CHOICES else "fixable"
    found = _project_scans(state, project, scan)
    button = Buttons(items=[scan_button(host, project, primary=True)])
    if not settings.scan:
        return [Text(text="Scanning is turned off in this host's Docker settings.", hint=True)]
    only = f"Only {chosen}: click it in Services again for all." if chosen else ""
    if chosen and scan is not None and found:
        its = {c.scanned_as for c in state.containers_of(project) if c.service == chosen}
        found = [s for s in found if s.image in its]
        if not found:
            return [
                Text(text=f"{chosen} has no scanned image: it does not run.", hint=True),
                Text(text=only, hint=True),
            ]
    if scan is None or not found:
        then = f" Next scan: {_next(next_scan, now)}." if next_scan else ""
        return [Text(text=f"Not scanned yet.{then}", hint=True), button]
    services: dict[str, set[str]] = {}  # image -> the services that run it
    for c in state.containers_of(project):
        if not chosen or c.service == chosen:
            services.setdefault(c.scanned_as, set()).add(c.service or c.name)
    packages: dict[tuple[str, str], list[Vulnerability]] = {}
    users: dict[tuple[str, str], set[str]] = {}
    # A CVE that a newer image no longer has, with no fixed version listed for the package: that
    # image fixes it, such as wordpress:latest pulled again, or nginx:1.27.4.
    images: dict[tuple[str, str], dict[str, set[str]]] = {}
    for s in found:
        gone = s.fixable()
        for v in s.found:
            key = (v.package, v.installed)
            packages.setdefault(key, []).append(v)
            users.setdefault(key, set()).update(services.get(s.image, ()))
            if v.id in gone and not v.fixed and s.fix is not None and s.fix.target:
                images.setdefault(key, {}).setdefault(v.id, set()).add(s.fix.target)
    with_fix = _fixable([s for s in found if not s.error])
    counts = dict.fromkeys(FIX_CHOICES, 0)
    rows: list[Row] = []
    keys: list[str] = []
    worst_first = sorted(
        packages.items(),
        key=lambda kv: (-max(v.severity for v in kv[1]), -len(kv[1]), kv[0][0]),
    )
    for (package, installed), vs in worst_first:
        unique = {v.id: v for v in sorted(vs, key=lambda v: (v.severity, v.score or 0))}
        everything = sorted(unique.values(), key=lambda v: (v.severity, v.score or 0), reverse=True)
        parts = {
            "fixable": [v for v in everything if v.id in with_fix],
            "nofix": [v for v in everything if v.id not in with_fix],
            "all": everything,
        }
        for k, part in parts.items():
            counts[k] += bool(part)
        ordered = parts[fix]
        if not ordered:
            continue
        by_image = images.get((package, installed), {})
        versions = sorted({v.fixed for v in ordered if v.fixed})
        fixed = versions + sorted(
            {i for v in ordered if not v.fixed for i in by_image.get(v.id, ())}
        )
        kind = next((v.kind for v in ordered if v.kind), "")
        in_ = ", ".join(sorted(users[(package, installed)]))
        rows.append(
            [
                # The version below the package, in grey, with its kind and where it is.
                Cell(
                    text=package, below=" · ".join(x for x in (installed, kind, f"in {in_}") if x)
                ),
                Links(links=[Link(text=f) for f in fixed])
                if fixed
                else Cell(text="no fix yet", muted=True),
                Links(
                    links=[_vulnerability_link(v) for v in ordered], sort=float(ordered[0].severity)
                ),
            ]
        )
        keys.append(f"{package} {installed}")
    errors = [s for s in found if s.error]
    at = min(s.at for s in found)
    then = f"; next scan {_next(next_scan, now)}" if next_scan else ""
    blocks: list[Block] = [
        Text(
            text=f"In the images of {chosen if chosen else 'the project'}'s containers, "
            "including their dependencies: "
            f"{_counted([v for s in found for v in s.found]) or 'none'}. Scanned "
            f"{relative(at, now)} ago{then}.",
            hint=True,
        ),
        *[Text(text=f"{s.image} could not be scanned: {s.error}", status=WARNING) for s in errors],
        *[Text(text=_fix_line(s), hint=not s.fixable()) for s in found if _fix_line(s)],
    ]
    if packages:
        blocks.append(
            Table(
                columns=["Package", "Package fixed in", "CVEs"],
                lines=2,
                rows=rows,
                keys=keys,
                search=True,
                page_size=10,
                note=only,
                empty="No CVE here that a newer image fixes."
                if fix == "fixable"
                else "No CVE here without a fix."
                if fix == "nofix"
                else "No CVEs.",
                tools=[scan_button(host, project)],  # next to the search
                filters=[
                    InputField(
                        name=FIX,
                        label="Show",
                        type=FieldType.SELECT,
                        choices={k: f"{v} ({counts[k]})" for k, v in FIX_CHOICES.items()},
                        default=fix,
                        buttons=True,
                    )
                ],
            )
        )
    else:
        if only:
            blocks.append(Text(text=only, hint=True))
        blocks.append(button)
    return blocks
