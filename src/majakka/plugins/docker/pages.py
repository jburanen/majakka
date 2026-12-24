"""The contents of the plugin's panels, made from what was read before. Nothing here connects."""

from __future__ import annotations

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
    InputField,
    Link,
    Links,
    Node,
    PanelContent,
    Series,
    Stat,
    Stats,
    Table,
    Text,
    chosen_keys,
)

from .compose import RESTART, split_image
from .cves import HostScan, ImageScan, Severity, Vulnerability
from .envfile import EnvFile, interpolate, is_secret, mask_secrets, masked
from .lint import Finding, Level
from .state import Container, HostSettings, HostState, Project, ProjectView, differences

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


def host_settings(
    host: Host, settings: HostSettings, zone: str = "UTC", scanned: str = "", next_scan: str = ""
) -> PanelContent:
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
            name="preferred",
            label="Preferred project folder",
            default=settings.preferred,
            placeholder="/opt/stacks",
            max_length=500,
            help="Where the projects of this host should be. Kept for now: later, Majakka can move "
            "projects that are elsewhere into it.",
        ),
        InputField(
            name="skip_hidden",
            label="Ignore hidden folders",
            type=FieldType.BOOL,
            default=settings.skip_hidden,
            help="Leave out folders whose names start with a dot, such as .git or .trash.",
        ),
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
            max_length=100,
            help="As in crontab: minute hour day month weekday, in the time zone "
            f"{zone}. 0 1 * * 0 is Sundays at 01:00.",
        ),
    ]
    button = Button(action="host_settings", label="Save", params={"host": host.id})
    blocks: list[Block] = [Form(fields=fields, button=button)]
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
    return PanelContent(blocks=blocks)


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
            confirm=f"Pull new images on {host.name} for the running projects and containers, and "
            "recreate the containers of those projects whose image changed? Containers outside "
            "projects get the new image only when they are created again.",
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
    than its panel, only the first and "N more" for the others. All of them on hover."""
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


def image_line(image: str, newest: Callable[[str], str | None]) -> tuple[str, str, str]:
    """The second line of a container, as Cell.below, below_marked and below_after: its image,
    with the tag in the theme colour, and the newest version there is if that is newer."""
    repo, tag, digest = split_image(image)
    if not tag or digest:
        return image, "", ""
    later = newest(image)
    return f"{repo}:", tag, f" and {later} is the latest version available" if later else ""


def containers(
    known: Known,
    errors: dict[str, str],
    only: str,
    chosen: str = ALL,
    scans: Scans | None = None,
    picked: str = "",
    newest: Callable[[str], str | None] = lambda image: None,
) -> PanelContent:
    """``chosen``: the project whose containers to show. ``picked``: the container chosen in
    the ring of CVEs. ``newest``: the newest version of an image there is, if newer."""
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
                        below=image_line(c.image, newest)[0],
                        below_marked=image_line(c.image, newest)[1],
                        below_after=image_line(c.image, newest)[2],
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
    known: Known, errors: dict[str, str], view: dict[str, str], scans: Scans | None = None
) -> PanelContent:
    scans = scans or {}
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
            below, below_more = ("", "") if p.error else _running_services(p, state)
            rows.append(
                [
                    Cell(
                        text=p.title,
                        href=project_href(host, p),
                        info=DERIVED if derived else "",
                        below=below,
                        below_more=below_more,
                    ),
                    _project_status(p, state),
                    len(p.services),
                    p.networks,
                    p.volumes,
                    *fix_cells(_project_scans(state, p, scans.get(host.id))),
                    # A click on the row, but not on its links or buttons, shows only the
                    # containers of the project, and a second click all of them again.
                    Cell(
                        text=p.directory,
                        muted=True,
                        filter=PROJECT,
                        value=ALL if key == chosen else key,
                        chosen=key == chosen,
                    ),
                    _host(host),
                    Button(
                        action="down" if running else "up",
                        label="Stop and remove the containers (down)" if running else START,
                        icon="power",
                        on=running,
                        params=params,
                        confirm=f"Stop and remove the containers of {p.title}?" if running else "",
                    ),
                    Button(
                        action="restart",
                        label="Restart (down, then up -d), as the compose file now says",
                        icon="restart",
                        params=params,
                        confirm=f"Restart {p.title}? Its containers are removed and created again.",
                    ),
                    Button(
                        action="pull",
                        label="Pull new images and recreate what changed",
                        icon="upgrade",
                        params=params,
                        confirm=f"Pull the images of {p.title} and recreate its containers?",
                    ),
                    scan_button(host, p),
                ]
            )
            keys.append(key)
    blocks: list[Block] = [
        Table(
            columns=[
                *("Project", "State", "Svcs", "Nets", "Vols", SEV, WITH_FIX, NO_FIX),
                "Project path",
                *("Host", "", "", "", ""),
            ],
            fixed=["Project", "State", "Svcs", "Nets", "Vols", SEV, WITH_FIX, NO_FIX, "Host"],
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


# ------------------------------------------------------------------ the page of a project
def summary(
    host: Host, project: Project, view: ProjectView, state: HostState, cves: int | None = None
) -> PanelContent:
    """``cves``: how many high and critical CVEs it has; None if it was not scanned."""
    params = {"host": host.id, "path": project.path}
    containers = state.containers_of(project)
    running = [c for c in containers if c.running]
    up_label = f"{START}, and recreate what changed"
    buttons = [
        Button(action="up", label=up_label, icon="run", params=params),
        Button(
            action="restart",
            label="Restart (down, then up -d), as the compose file now says",
            icon="restart",
            params=params,
            confirm=f"Restart {project.title}? Its containers are removed and created again.",
        ),
        Button(
            action="pull",
            label="Pull new images and recreate what changed",
            icon="upgrade",
            params=params,
            confirm=f"Pull the images of {project.title} and recreate its containers?",
        ),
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
    blocks: list[Block] = [
        Stats(
            items=[
                Stat(
                    label="Running",
                    value=f"{len(running)} of {len(containers)}",
                    status=OK if running else None,
                ),
                Stat(
                    label="CVEs",
                    value="-" if cves is None else cves,
                    note="not scanned" if cves is None else "high or critical",
                    status=None if cves is None else CRITICAL if cves else OK,
                ),
            ],
            buttons=buttons,
        )
    ]
    if len(project.files) > 1:
        others = ", ".join(project.files[1:])
        blocks.append(Text(text=f"Also uses {others}. Changes go to the first file.", hint=True))
    if view.error:
        blocks.append(Text(text=view.error, status=CRITICAL))
    if view.config_error:
        blocks.append(Text(text=f"docker compose config: {view.config_error}", status=WARNING))
    if view.compose:
        blocks.append(Divider())
        blocks.append(
            Form(
                fields=[
                    InputField(
                        name="name",
                        label="Project name",
                        default=project.name,
                        max_length=63,
                        required=True,
                        help=""
                        if project.named
                        else "Set a project name - it will be added to the compose file.",
                    )
                ],
                button=Button(
                    action="rename",
                    label="Update",
                    primary=True,
                    params={**params, "recreate": "false"},
                ),
                more=[
                    Button(
                        action="rename",
                        label="Update and Restart"
                        if running
                        else "Update and Restart (nothing runs)",
                        outline=True,
                        disabled=not running,
                        params={**params, "recreate": "true"},
                        confirm="Update the name and restart the project under it? Its "
                        "containers are removed and created again.",
                    )
                ],
            )
        )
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


def services(host: Host, project: Project, view: ProjectView) -> PanelContent:
    if view.compose is None:
        return message(view.error or "The compose file cannot be read.", CRITICAL)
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
    rows: list[Row] = [
        [
            Cell(text=_state_text(view, s.name), status=_service_status(view, s.name), dot=True),
            Cell(text=s.name, href=service_href(host, project, s.name)),
            view.resolved(s.image) if s.image else ("build" if s.build else "-"),
            ", ".join(view.resolved(port) for port in s.ports) or "-",
            str(len(s.volumes)),
            str(len(s.environment)),
            RESTART.get(s.restart, s.restart) if s.restart else "-",
        ]
        for s in all_services
    ]
    blocks: list[Block] = []
    if len(nodes) > 1:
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
            columns=["", "Service", "Image", "Ports", "Mounts", "Variables", "Restart"],
            fixed=["Mounts", "Variables", "Restart"],
            rows=rows,
        )
    )
    extra = [f"{k}: {', '.join(view.compose.top(k))}" for k in ("networks", "volumes", "secrets")]
    extra = [e for e in extra if not e.endswith(": ")]
    if extra:
        blocks.append(Text(text=". ".join(extra) + ".", hint=True))
    return PanelContent(blocks=blocks)


def _state_text(view: ProjectView, service: str) -> str:
    found = _running_of(view, service)
    if not found:
        return "Not created"
    states = [str((c.get("State") or {}).get("Status", "")) for c in found]
    return ", ".join(sorted(set(states)))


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
        Filters(
            fields=[
                InputField(
                    name="everything",
                    label="Show what is the same",
                    type=FieldType.BOOL,
                    default=everything,
                )
            ],
            buttons=True,
        ),
        Text(
            text=f"{different} difference(s) between the file and what runs."
            if different
            else "What runs is as the file says.",
            status=WARNING if different else OK,
        ),
    ]
    if table_rows:
        blocks.append(
            Table(
                columns=["", "Service", "Setting", "Compose file", "Running"],
                fixed=["Service"],
                rows=table_rows,
                search=True,
                page_size=50,
            )
        )
    return PanelContent(blocks=blocks)


def lint(
    host: Host,
    project: Project,
    view: ProjectView,
    found: list[Finding],
) -> PanelContent:
    if view.compose is None:
        return message(view.error or "The compose file cannot be read.", CRITICAL)
    rows: list[Row] = [
        [
            Cell(text=_LEVELS[f.level][1], status=_LEVELS[f.level][0], icon=True),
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
    if rows:
        blocks.append(Table(columns=["", "Service and finding"], rows=rows))
    else:
        blocks.append(Text(text="The file follows best practice.", status=OK))
    if any(f.level is Level.LAYOUT for f in found):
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
        search=len(rows) > 10,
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


def high_and_critical(state: HostState, project: Project, scan: HostScan | None) -> int | None:
    """How many CVEs of the project are high or critical. None if it was not scanned."""
    found = _project_scans(state, project, scan)
    if not found:
        return None
    return len({v.id for s in found for v in s.found if v.severity >= Severity.HIGH})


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


def cve_table(
    host: Host,
    state: HostState,
    project: Project,
    scan: HostScan | None,
    settings: HostSettings,
    next_scan: str,
    when: Callable[[datetime], str],
) -> list[Block]:
    """Each package with CVEs in the images of the project, the worst first, as the packages of
    apt are shown: the package, its version, the version that fixes them, and the CVEs."""
    found = _project_scans(state, project, scan)
    now = Buttons(items=[scan_button(host, project, primary=True)])
    if not settings.scan:
        return [Text(text="Scanning is turned off in this host's Docker settings.", hint=True)]
    if scan is None or not found:
        then = f" Next scan: {next_scan}." if next_scan else ""
        return [Text(text=f"Not scanned yet.{then}", hint=True), now]
    services: dict[str, set[str]] = {}  # image -> the services that run it
    for c in state.containers_of(project):
        services.setdefault(c.scanned_as, set()).add(c.service or c.name)
    packages: dict[tuple[str, str], list[Vulnerability]] = {}
    users: dict[tuple[str, str], set[str]] = {}
    for s in found:
        for v in s.found:
            packages.setdefault((v.package, v.installed), []).append(v)
            users.setdefault((v.package, v.installed), set()).update(services.get(s.image, ()))
    rows: list[Row] = []
    keys: list[str] = []
    worst_first = sorted(
        packages.items(),
        key=lambda kv: (-max(v.severity for v in kv[1]), -len(kv[1]), kv[0][0]),
    )
    for (package, installed), vs in worst_first:
        unique = {v.id: v for v in sorted(vs, key=lambda v: (v.severity, v.score or 0))}
        ordered = sorted(unique.values(), key=lambda v: (v.severity, v.score or 0), reverse=True)
        fixed = sorted({v.fixed for v in ordered if v.fixed})
        kind = next((v.kind for v in ordered if v.kind), "")
        in_ = ", ".join(sorted(users[(package, installed)]))
        rows.append(
            [
                Cell(text=package, below=f"{kind} · in {in_}" if kind else f"in {in_}"),
                installed,
                ", ".join(fixed)[:200] if fixed else Cell(text="no fix yet", muted=True),
                Links(
                    links=[_vulnerability_link(v) for v in ordered], sort=float(ordered[0].severity)
                ),
            ]
        )
        keys.append(f"{package} {installed}")
    errors = [s for s in found if s.error]
    at = min(s.at for s in found)
    blocks: list[Block] = [
        Text(
            text=f"In the images of the project's containers, with their dependencies: "
            f"{_counted([v for s in found for v in s.found]) or 'none'}. Scanned "
            f"{when(at)}{f'; next scan: {next_scan}' if next_scan else ''}.",
            hint=True,
        ),
        *[Text(text=f"{s.image} could not be scanned: {s.error}", status=WARNING) for s in errors],
        *[Text(text=_fix_line(s), hint=not s.fixable()) for s in found if _fix_line(s)],
    ]
    if rows:
        blocks.append(
            Table(
                columns=["Package", "Version", "Package fixed in", "CVEs"],
                fixed=["Version"],
                lines=2,
                rows=rows,
                keys=keys,
                search=True,
                page_size=10,
                tools=[scan_button(host, project)],  # next to the search
            )
        )
    else:
        blocks.append(now)
    return blocks
