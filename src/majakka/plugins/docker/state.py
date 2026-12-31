"""What the plugin reads from a host, and how: the commands, and parsers for what they print.

A host is read in two steps. ``read_command()`` lists the containers, the projects that Docker
knows and the compose files in the chosen folders; ``files_command()`` then reads those files, so
that the list can show the name and services of each project. Those two make the
:class:`HostState` in the cache, which holds no file contents and no variables.

``project_command()`` reads one project for its page: the files, the configuration as compose
resolves it, and its containers. That stays in memory only, as it can hold secrets.
"""

from __future__ import annotations

import base64
import binascii
import json
import posixpath
import re
import shlex
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from majakka.core.plugins import check_cron

from . import daemon, orphans
from .compose import Compose, ComposeError
from .cves import SCHEDULE
from .envfile import EnvFile, interpolate, masked

MAX_FILES = 200  # compose files of one host that the list shows
FILE_NAMES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
DEPTH = 2  # the folder, and one level of folders in it: /opt/web/compose.yaml
FOLDERS = "/opt, /srv"  # where a host has its compose projects, until the user sets others
_PATH = re.compile(r"^/[^\x00-\x1f,]{0,499}$")
_LABEL = "com.docker.compose"
_FIELDS = (
    "{{.ID}}",
    "{{.Names}}",
    "{{.Image}}",
    "{{.State}}",
    "{{.Status}}",
    "{{.Ports}}",
    f'{{{{.Label "{_LABEL}.project"}}}}',
    f'{{{{.Label "{_LABEL}.service"}}}}',
    f'{{{{.Label "{_LABEL}.project.config_files"}}}}',
    "{{.CreatedAt}}",
)
PS_FORMAT = "\t".join(_FIELDS)
_PUBLISHED = re.compile(r"(?:(.+):)?(\d{1,5})(?:-(\d{1,5}))?->[\d-]+/tcp", re.ASCII)
DENIED = "permission denied"  # what docker says without access to its socket
_ANY = ("0.0.0.0", "::")  # noqa: S104 - all addresses, of IPv4 or of IPv6


def quoted(paths: Iterable[str]) -> str:
    return " ".join(shlex.quote(p) for p in paths)


class HostSettings(BaseModel):
    """What users set for each host, on its page of the plugin. Kept in the plugin's store."""

    folders: str = FOLDERS  # with compose projects, separated by commas
    skip_hidden: bool = True  # leave out folders whose names start with a dot
    # Where the projects of the host should be. Those elsewhere can be moved there: relocate.py.
    preferred: str = ""
    scan: bool = True  # Majakka may run Trivy in a container on the host, to find CVEs
    schedule: str = SCHEDULE  # when, as in crontab, in Majakka's time zone

    @property
    def folder_list(self) -> list[str]:
        return [f.strip().rstrip("/") or "/" for f in self.folders.split(",") if f.strip()]

    @property
    def folders_to_read(self) -> list[str]:
        """Also the preferred one: a project that was moved there and does not run is only found
        by its file."""
        more = [self.preferred.rstrip("/") or "/"] if self.preferred else []
        return list(dict.fromkeys([*self.folder_list, *more]))


def check_settings(
    folders: str, skip_hidden: bool, preferred: str, scan: bool = True, schedule: str = SCHEDULE
) -> HostSettings:
    """Raises ValueError with a message for the user."""
    found = [f.strip() for f in folders.split(",") if f.strip()]
    if len(found) > 20:
        raise ValueError("Give up to 20 folders.")
    for f in found:
        if not _PATH.match(f) or "/../" in f"{f}/":
            raise ValueError(f"Not the full path of a folder: {f[:80]!r}.")
    preferred = preferred.strip()
    if preferred and (not _PATH.match(preferred) or "/../" in f"{preferred}/"):
        raise ValueError(f"Not the full path of a folder: {preferred[:80]!r}.")
    schedule = check_cron(schedule) if schedule.strip() else SCHEDULE
    return HostSettings(
        folders=", ".join(found),
        skip_hidden=skip_hidden,
        preferred=preferred,
        scan=scan,
        schedule=schedule,
    )


def read_command(folders: Sequence[str], added: Sequence[str], skip_hidden: bool = True) -> str:
    names = " -o ".join(f"-name {n}" for n in FILE_NAMES)
    # -mindepth 1: the folder itself may be hidden, as it was chosen.
    hidden = "-mindepth 1 -name '.*' -prune -o " if skip_hidden else ""
    find = (
        f'for d in {quoted(folders)}; do [ -d "$d" ] && find "$d" -maxdepth {DEPTH} '
        f"{hidden}-type f \\( {names} \\) -print 2>/dev/null; done; "
        if folders
        else ""
    )
    extra = f'for f in {quoted(added)}; do [ -f "$f" ] && echo "$f"; done; ' if added else ""
    return (
        "export LC_ALL=C; "
        "echo @@version; docker version --format '{{.Server.Version}}' 2>&1; "
        "echo @@compose; docker compose version --short 2>&1; "
        f"echo @@containers; docker ps -a --no-trunc --format {shlex.quote(PS_FORMAT)}"
        " 2>/dev/null; "
        # docker ps names an image by its id when its tag has moved on to another image: the
        # name that the container was created with is still in its configuration.
        "echo @@images; ids=$(docker ps -a --no-trunc --format '{{.ID}} {{.Image}}' 2>/dev/null"
        " | awk '$2 ~ /^sha256:/ {print $1}'); "
        "[ -n \"$ids\" ] && docker inspect --format '{{.Id}}\t{{.Config.Image}}' $ids 2>/dev/null; "
        # The image that each container runs, and the digests that its registry gave that
        # image when it was pulled: to compare with what the registry has now.
        "echo @@image_ids; cids=$(docker ps -aq --no-trunc 2>/dev/null); "
        "m=$([ -n \"$cids\" ] && docker inspect --format '{{.Id}} {{.Image}}' $cids 2>/dev/null); "
        'echo "$m"; echo @@digests; iids=$(echo "$m" | awk \'NF == 2 {print $2}\' | sort -u); '
        "[ -n \"$iids\" ] && docker image inspect --format '{{.Id}} {{json .RepoDigests}}' $iids"
        " 2>/dev/null; "
        "echo @@projects; docker compose ls -a --format json 2>/dev/null; "
        f"{orphans.READ}{daemon.READ}"
        f"echo @@files; {find}{extra}"
        "echo @@end"
    )


def files_command(paths: Sequence[str]) -> str:
    """Each file, base64-encoded so that nothing in it can look like the next section."""
    return (
        f'for f in {quoted(paths)}; do echo "@@file $f"; '
        "head -c 524288 \"$f\" 2>/dev/null | base64 | tr -d '\\n'; echo; done; echo @@end"
    )


def sections(text: str) -> dict[str, str]:
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("@@"):
            current = found.setdefault(line[2:].strip(), [])
        elif current is not None:
            current.append(line)
    return {k: "\n".join(v).strip("\n") for k, v in found.items()}  # tabs end some lines


def files(text: str) -> dict[str, str]:
    """The output of files_command(): the contents by path. Files that cannot be read are left
    out."""
    found: dict[str, str] = {}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("@@file ") and i + 1 < len(lines):
            try:
                found[line[7:]] = base64.b64decode(lines[i + 1], validate=True).decode()
            except (binascii.Error, UnicodeDecodeError):
                continue
    return found


# ------------------------------------------------------------------ the host
class Container(BaseModel):
    id: str
    name: str
    image: str
    state: str  # running, exited, created, paused, restarting, dead
    status: str  # "Up 3 hours", as Docker says it
    ports: str = ""
    project: str = ""  # the compose project, if it is in one
    service: str = ""
    config_files: str = ""
    created: str = ""
    # The id of the image, if its name now belongs to another one, as after a pull or a build:
    # the container runs an older image than its name says, until it is created again.
    image_id: str = ""
    # The digests that the registry gave the image it runs, such as nginx@sha256:...; empty for
    # one built on the host. See registry.same_image().
    digests: list[str] = Field(default_factory=list)

    @property
    def running(self) -> bool:
        return self.state == "running"

    @property
    def published(self) -> tuple[int, ...]:
        """The TCP ports of the host that lead to it, from ``ports``: "8080->80/tcp". Not those
        that only the host itself can reach."""
        found: set[int] = set()
        for part in self.ports.split(", "):
            m = _PUBLISHED.fullmatch(part)
            if m and not (m[1] or "").startswith(("127.", "[::1]", "::1")):
                found |= set(range(int(m[2]), min(int(m[3] or m[2]), 65535) + 1))
        return tuple(sorted(found))

    @property
    def scanned_as(self) -> str:
        """The image that a scan for CVEs looks at: the one it runs, even an older one."""
        return self.image_id or self.image

    @property
    def unhealthy(self) -> bool:
        # docker ps: "Up 2 hours (unhealthy)", when its health check fails.
        return self.running and "(unhealthy)" in self.status

    @property
    def outdated(self) -> bool:
        return bool(self.image_id)


BUILD = "build"
RELEASE = "release"


class Project(BaseModel):
    path: str  # the first compose file: what Majakka changes
    files: list[str] = Field(default_factory=list)  # all, also overrides, for docker compose -f
    docker_name: str = ""  # what Docker runs it as; empty if it never ran
    status: str = ""  # from docker compose ls, such as "running(2)"
    name: str = ""  # the name in the file, or else the first service
    named: bool = False  # the file has a name of its own
    services: list[str] = Field(default_factory=list)
    images: list[str] = Field(default_factory=list)
    builds: list[str] = Field(default_factory=list)  # the services built from a Dockerfile
    kind: str = ""  # BUILD or RELEASE, if a user said so; empty: as its file says
    networks: int = 0  # that the services use
    volumes: int = 0  # defined at the top of the file
    # Those with a name of their own there, and external ones. Docker names the others after the
    # project, and labels them with it.
    volume_names: list[str] = Field(default_factory=list)
    error: str = ""  # why the file could not be read

    @property
    def directory(self) -> str:
        return posixpath.dirname(self.path)

    @property
    def title(self) -> str:
        return self.name or self.docker_name or posixpath.basename(self.directory)

    @property
    def built(self) -> bool:
        """Its images are built on the host, so that every start has to build them again."""
        return self.kind == BUILD or (not self.kind and bool(self.builds))

    def up_command(self, force: bool = False) -> str:
        """The end of the docker compose command that starts it, always in the background."""
        build = " --build" if self.built else ""
        return f"up -d{build}{' --force-recreate' if force else ''}"

    @property
    def pull_command(self) -> str:
        """Without the images that are built: a registry may not have them, which would fail."""
        return "pull --ignore-buildable" if self.built else "pull"

    @property
    def run_name(self) -> str:
        """The name for docker compose -p: as it runs, or else Majakka's name."""
        return self.docker_name or self.name

    def compose_args(self, running: bool = True) -> str:
        """The files, and -p only for the name Docker already runs the project as. Otherwise
        compose names it as it does on the command line, from the file's name, the
        COMPOSE_PROJECT_NAME of its .env, or else its folder, so that someone at the host can
        still reach its containers. With ``running`` False, never -p: for a project created
        again, which then gets that name even if it ran as another."""
        args = " ".join(f"-f {shlex.quote(f)}" for f in self.files or [self.path])
        if running and self.docker_name:
            return f"{args} -p {shlex.quote(self.docker_name)}"
        return args


class HostState(BaseModel):
    address: str
    read_at: datetime
    version: str = ""  # of the Docker engine
    compose: str = ""  # of the compose plugin; empty if it is missing
    containers: list[Container] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    logging: daemon.Logging | None = None  # where the logs of its containers go
    # Those that no container uses. None: not read yet, by a version that did not look for them.
    spare_volumes: list[orphans.Volume] | None = None
    spare_images: list[orphans.StoredImage] | None = None

    def project(self, path: str) -> Project | None:
        return next((p for p in self.projects if p.path == path), None)

    def project_of(self, container: Container) -> Project | None:
        if not container.project:
            return None
        return next((p for p in self.projects if p.docker_name == container.project), None)

    def containers_of(self, project: Project) -> list[Container]:
        if not project.docker_name:
            return []
        return [c for c in self.containers if c.project == project.docker_name]

    @property
    def standalone(self) -> list[Container]:
        return [c for c in self.containers if not c.project]

    def container_commands(self, verb: str, names: Sequence[str]) -> list[str]:
        """Commands that start, stop or restart these containers: those of a compose project with
        docker compose, by service, so that compose knows; the others with docker."""
        loose: list[str] = []
        by_project: dict[str, tuple[str, list[str]]] = {}
        for name in names:
            c = next((c for c in self.containers if c.name == name), None)
            if c is None or not c.project or not c.service:
                loose.append(name)
                continue
            project = self.project_of(c)
            # The project's files if they can be read; or else only its name, which is enough
            # for compose to find the containers by their labels.
            args = (
                project.compose_args()
                if project and project.files and not project.error
                else f"-p {shlex.quote(c.project)}"
            )
            by_project.setdefault(c.project, (args, []))[1].append(c.service)
        commands = [
            f"docker compose {args} {verb} {' '.join(shlex.quote(s) for s in services)}"
            for args, services in by_project.values()
        ]
        if loose:
            commands.append(f"docker {verb} {' '.join(shlex.quote(n) for n in loose)}")
        return commands


def _ports(text: str) -> str:
    """Docker lists each port for IPv4 and IPv6: once is enough."""
    seen: list[str] = []
    for part in (p.strip() for p in text.split(",")):
        short = re.sub(r"^(0\.0\.0\.0|\[::\]|::):", "", part)
        if part and short not in seen:
            seen.append(short)
    return ", ".join(seen)


def _digests(image_ids: str, digests: str) -> dict[str, list[str]]:
    """The digests of the image of each container, by the id of the container: from what
    ``docker inspect`` printed, "<container id> <image id>" by line, and ``docker image inspect``,
    "<image id> <RepoDigests as JSON>"."""
    of_image: dict[str, list[str]] = {}
    for line in digests.splitlines():
        image_id, _, raw = line.strip().partition(" ")
        try:
            found = json.loads(raw or "null")
        except ValueError:
            continue
        if isinstance(found, list):
            of_image[image_id] = [str(d) for d in found if isinstance(d, str) and "@" in d]
    result: dict[str, list[str]] = {}
    for line in image_ids.splitlines():
        cid, _, image_id = line.strip().partition(" ")
        if image_id in of_image:
            result[cid] = of_image[image_id]
    return result


def parse_containers(
    text: str, images: str = "", image_ids: str = "", digests: str = ""
) -> list[Container]:
    """``images``: the id of a container and the name of its image, by line, for those that
    docker ps names by the id of their image. ``image_ids`` and ``digests``: see _digests()."""
    names_of = dict(line.split("\t", 1) for line in images.splitlines() if "\t" in line)
    digests_of = _digests(image_ids, digests)
    found = []
    for line in text.splitlines():
        cells = line.split("\t")
        if len(cells) != len(_FIELDS):
            continue
        cid, names, image, state, status, ports, project, service, configs, created = cells
        image_id = ""
        named = names_of.get(cid, "").strip()
        if image.startswith("sha256:") and named and not named.startswith("sha256:"):
            image, image_id = named, image
        found.append(
            Container(
                id=cid[:64],
                name=names.split(",")[0],
                image=image,
                state=state.lower(),
                status=status,
                ports=_ports(ports),
                project=project,
                service=service,
                config_files=configs,
                created=created,
                image_id=image_id,
                digests=digests_of.get(cid, []),
            )
        )
    return sorted(found, key=lambda c: (c.project, c.name))


def parse_projects(text: str) -> list[Project]:
    try:
        raw = json.loads(text or "[]")
    except ValueError:
        return []
    projects = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        configs = [f.strip() for f in str(item.get("ConfigFiles", "")).split(",") if f.strip()]
        if not configs:
            continue
        projects.append(
            Project(
                path=configs[0],
                files=configs,
                docker_name=str(item.get("Name", "")),
                status=str(item.get("Status", "")),
            )
        )
    return projects


def _version(text: str) -> str:
    first = (text.splitlines() or [""])[0].strip()
    return first if re.fullmatch(r"v?[0-9][\w.+-]*", first) else ""


def parse(text: str, address: str, now: datetime) -> HostState:
    """What read_command() printed. Raises RuntimeError if Docker cannot be reached."""
    parts = sections(text)
    if "end" not in parts:
        raise RuntimeError("The host did not answer completely. Try again.")
    version = _version(parts.get("version", ""))
    if not version:
        said = parts.get("version", "").strip()
        if "not found" in said:
            raise RuntimeError("Docker is not installed on this host.")
        raise RuntimeError(f"Cannot reach Docker: {said[:300] or 'no answer'}")
    projects = {p.path: p for p in parse_projects(parts.get("projects", ""))}
    for path in parts.get("files", "").splitlines():
        path = path.strip()
        if path.startswith("/") and path not in projects:
            projects[path] = Project(path=path, files=[path])
    return HostState(
        address=address,
        read_at=now,
        version=version,
        compose=_version(parts.get("compose", "")),
        containers=parse_containers(
            parts.get("containers", ""),
            parts.get("images", ""),
            parts.get("image_ids", ""),
            parts.get("digests", ""),
        ),
        projects=sorted(projects.values(), key=lambda p: p.path)[:MAX_FILES],
        logging=daemon.parse(parts),
        spare_volumes=orphans.parse_volumes(parts.get("volumes", "")),
        spare_images=orphans.parse_images(
            parts.get("all_images", ""),
            (line.partition(" ")[2].strip() for line in parts.get("image_ids", "").splitlines()),
        ),
    )


def describe(project: Project, text: str | None) -> None:
    """Fill in what the list shows about a project, from its compose file."""
    if text is None:
        project.error = "The file cannot be read."
        return
    try:
        compose = Compose(text)
    except ComposeError as exc:
        project.error = str(exc)
        return
    project.error = ""
    project.name = compose.project_name
    project.named = bool(compose.name_in_file)
    project.services = compose.service_names
    project.images = [s.image for s in compose.all_services() if s.image]
    project.builds = [s.name for s in compose.all_services() if s.build]
    project.networks = len(compose.networks_used())
    project.volumes = len(compose.top("volumes"))
    project.volume_names = compose.volume_names()


# ------------------------------------------------------------------ one project
NOT_COMMENT = "^[[:space:]]*#"
VARIABLE = "[$][{]?[A-Za-z_][A-Za-z0-9_]*"
NL = "'\\n'"  # for tr, which reads it as a new line


def project_command(project: Project) -> str:
    """The files of a project, and how compose and Docker see it."""
    directory = shlex.quote(project.directory)
    args = project.compose_args()
    if project.docker_name:
        label = shlex.quote(f"label={_LABEL}.project={project.docker_name}")
        inspect = f'ids=$(docker ps -aq --filter {label}); [ -n "$ids" ] && docker inspect $ids'
    else:
        inspect = ":"
    return (
        "export LC_ALL=C; "
        f"echo @@compose; base64 < {shlex.quote(project.path)} | tr -d '\\n'; echo; "
        f"echo @@dotenv; [ -f {directory}/.env ] && base64 < {directory}/.env | tr -d '\\n'; "
        "echo; "
        # Compose takes a variable from the environment before .env: of those that the file
        # uses, the ones that are set, each with its value in base64.
        f"echo @@shell; for v in $(grep -v {shlex.quote(NOT_COMMENT)} {shlex.quote(project.path)} "
        f"| grep -oE {shlex.quote(VARIABLE)} | tr -d {shlex.quote('${')} | sort -u); do "
        f'printenv "$v" >/dev/null && echo "$v $(printenv "$v" | base64 | tr -d {NL})"; '
        "done; "
        # Only the JSON, without the warnings that compose writes next to it; if compose fails,
        # only its error, which -q prints without the configuration.
        f"echo @@config; docker compose {args} config --format json 2>/dev/null "
        f"|| docker compose {args} config -q 2>&1; "
        f"echo @@hash; docker compose {args} config --hash '*' 2>/dev/null; "
        f"echo @@inspect; {inspect} 2>/dev/null; "
        "echo @@end"
    )


@dataclass(slots=True)
class ProjectView:
    """What the pages of a project show, read when one is opened. In memory only."""

    project: Project
    read_at: datetime
    text: str = ""
    compose: Compose | None = None
    error: str = ""
    dotenv: EnvFile | None = None  # the .env in the folder of the project
    shell: dict[str, str] = field(default_factory=dict)  # set where compose runs, if it uses them
    env_files: dict[str, EnvFile] = field(default_factory=dict)  # by the path in the file
    config: dict[str, Any] = field(default_factory=dict)  # as compose resolves it
    config_error: str = ""
    hashes: dict[str, str] = field(default_factory=dict)
    containers: list[dict[str, Any]] = field(default_factory=list)  # docker inspect

    def values(self) -> dict[str, str]:
        """The variables that compose fills in: from the environment before .env."""
        found = {v.key: v.value for v in self.dotenv.variables} if self.dotenv else {}
        return found | self.shell

    def resolved(self, text: str) -> str:
        """Text from the compose file with its variables filled in."""
        return interpolate(text, self.values())[0]


def _decode(text: str) -> str | None:
    try:
        return base64.b64decode(text.strip(), validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return None


def _config(text: str) -> tuple[dict[str, Any], str]:
    """What docker compose config printed: the configuration, or else the error to show. The
    configuration has the values of secrets in it, so it is never the error."""
    start = text.find("{")
    if start >= 0:
        try:
            loaded, _end = json.JSONDecoder().raw_decode(text[start:])  # anything after: ignored
        except ValueError:
            loaded = None
        if isinstance(loaded, dict):
            return loaded, ""
        return {}, "docker compose config printed a configuration that cannot be read."
    said = [line.strip() for line in text.splitlines() if line.strip()]
    return {}, " ".join(said)[:300] or "docker compose config did not answer."


def parse_project(text: str, project: Project, now: datetime) -> ProjectView:
    parts = sections(text)
    view = ProjectView(project=project, read_at=now)
    if "end" not in parts:
        view.error = "The host did not answer completely. Try again."
        return view
    raw = parts.get("compose", "")
    content = _decode(raw) if raw else None
    if content is None:
        view.error = "The compose file cannot be read."
        return view
    view.text = content
    try:
        view.compose = Compose(content)
    except ComposeError as exc:
        view.error = str(exc)
    dotenv = parts.get("dotenv", "")
    if dotenv and (decoded := _decode(dotenv)) is not None:
        view.dotenv = EnvFile(decoded)
    for line in parts.get("shell", "").splitlines():
        name, _, value = line.strip().partition(" ")
        if name and (decoded := _decode(value) if value else "") is not None:
            view.shell[name] = decoded.removesuffix("\n")
    view.config, view.config_error = _config(parts.get("config", ""))
    for line in parts.get("hash", "").splitlines():
        service, _, value = line.strip().partition(" ")
        if value:
            view.hashes[service] = value.strip()
    try:
        inspected = json.loads(parts.get("inspect") or "[]")
    except ValueError:
        inspected = []
    view.containers = (
        [c for c in inspected if isinstance(c, dict)] if isinstance(inspected, list) else []
    )
    return view


def env_files_command(directory: str, paths: Iterable[str]) -> str:
    """The env files that the services name, relative to the folder of the project."""
    full = [
        p if p.startswith("/") else posixpath.normpath(posixpath.join(directory, p)) for p in paths
    ]
    return files_command(full)


def resolve(directory: str, path: str) -> str:
    return path if path.startswith("/") else posixpath.normpath(posixpath.join(directory, path))


# ------------------------------------------------------------------ running vs compose
@dataclass(frozen=True, slots=True)
class Difference:
    service: str
    setting: str
    compose: str
    running: str
    same: bool


def _labels(container: dict[str, Any]) -> dict[str, str]:
    return dict((container.get("Config") or {}).get("Labels") or {})


def _wanted_ports(service: dict[str, Any]) -> set[str]:
    found = set()
    for p in service.get("ports") or []:
        if not isinstance(p, dict):
            continue
        published = str(p.get("published") or "")
        ip = str(p.get("host_ip") or "")
        target = f"{p.get('target')}/{p.get('protocol') or 'tcp'}"
        host = f"{ip}:{published}" if ip else published
        found.add(f"{host}->{target}" if published else target)
    return found


def _running_ports(container: dict[str, Any], wanted: set[str]) -> set[str]:
    """0.0.0.0 stays, as a file that names it wants no IPv6. For a port that the file gives without
    an address, it is the same as none."""
    found = set()
    bindings = (container.get("HostConfig") or {}).get("PortBindings") or {}
    for target, binds in bindings.items():
        for b in binds or [{}]:
            published = str(b.get("HostPort") or "")
            ip = str(b.get("HostIp") or "")
            bare = f"{published}->{target}" if published else target
            if not ip or not published or (ip in _ANY and bare in wanted):
                found.add(bare)
            else:
                found.add(f"{ip}:{bare}")
    return found


def _wanted_mounts(service: dict[str, Any], volumes: dict[str, Any]) -> dict[str, str]:
    found = {}
    for v in service.get("volumes") or []:
        if not isinstance(v, dict) or not v.get("target"):
            continue
        source = str(v.get("source") or "")
        if v.get("type") == "volume" and source in volumes:
            source = str((volumes[source] or {}).get("name") or source)
        found[str(v["target"])] = f"{source}{' (ro)' if v.get('read_only') else ''}"
    return found


def _running_mounts(container: dict[str, Any]) -> dict[str, str]:
    found = {}
    for m in container.get("Mounts") or []:
        if m.get("Type") == "volume" and not m.get("Name"):
            continue
        source = str(m.get("Name") if m.get("Type") == "volume" else m.get("Source") or "")
        if m.get("Type") == "volume" and len(source) == 64 and source.isalnum():
            continue  # an anonymous volume of the image
        found[str(m.get("Destination"))] = f"{source}{'' if m.get('RW', True) else ' (ro)'}"
    return found


def _text_set(values: Iterable[str]) -> str:
    return ", ".join(sorted(values)) or "none"


def differences(view: ProjectView) -> list[Difference]:
    """What Docker runs, setting by setting, next to what the compose file says."""
    services: dict[str, Any] = view.config.get("services") or {}
    volumes: dict[str, Any] = view.config.get("volumes") or {}
    by_service: dict[str, list[dict[str, Any]]] = {}
    for c in view.containers:
        by_service.setdefault(_labels(c).get(f"{_LABEL}.service", ""), []).append(c)
    rows: list[Difference] = []
    for name, wanted in services.items():
        containers = by_service.pop(name, [])
        if not containers:
            rows.append(Difference(name, "Container", "1 or more", "none", False))
            continue
        for c in containers:
            label = (
                name if len(containers) == 1 else f"{name} ({str(c.get('Name', '')).lstrip('/')})"
            )
            rows.extend(_compare(label, wanted, c, volumes, view.hashes.get(name, "")))
    for name, containers in by_service.items():
        for c in containers:
            rows.append(
                Difference(
                    name or "?",
                    "Container",
                    "not in the file",
                    str(c.get("Name", "")).lstrip("/"),
                    False,
                )
            )
    return rows


def _compare(
    name: str, wanted: dict[str, Any], c: dict[str, Any], volumes: dict[str, Any], hash_: str
) -> list[Difference]:
    config = c.get("Config") or {}
    host = c.get("HostConfig") or {}
    state = str((c.get("State") or {}).get("Status", ""))
    rows = [Difference(name, "State", "running", state or "unknown", state == "running")]
    running_hash = _labels(c).get(f"{_LABEL}.config-hash", "")
    if hash_ and running_hash:
        same = hash_ == running_hash
        rows.append(
            Difference(
                name,
                "Configuration",
                "as in the file",
                "the same" if same else "older: up recreates it",
                same,
            )
        )
    image = str(wanted.get("image") or "")
    if image:
        rows.append(
            Difference(
                name, "Image", image, str(config.get("Image", "")), image == config.get("Image")
            )
        )
    want = _wanted_ports(wanted)
    have = _running_ports(c, want)
    rows.append(Difference(name, "Ports", _text_set(want), _text_set(have), want == have))
    want_m, have_m = _wanted_mounts(wanted, volumes), _running_mounts(c)
    for target in sorted(set(want_m) | set(have_m)):
        w, h = want_m.get(target, "none"), have_m.get(target, "none")
        rows.append(Difference(name, f"Mount {target}", w, h, w == h))
    restart = str(wanted.get("restart") or "no")
    actual = str((host.get("RestartPolicy") or {}).get("Name") or "no")
    rows.append(Difference(name, "Restart", restart, actual, restart == actual))
    env: dict[str, str] = {}
    for entry in config.get("Env") or []:
        key, _, value = str(entry).partition("=")
        env[key] = value
    for key, value in (wanted.get("environment") or {}).items():
        w = "" if value is None else str(value)
        found = env.get(key)
        rows.append(
            Difference(
                name,
                f"Variable {key}",
                masked(key, w),
                "not set" if found is None else masked(key, found),
                found == w,
            )
        )
    return rows
