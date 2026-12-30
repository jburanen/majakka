"""The drawers of a compose project: what is in them, and what a Save changes in its files.

One Save is about all of the project: its name, every service, and the variables in .env and the
env files. Only what the user changed is written, so the rest of the files stays as it is.
Nothing here connects.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from majakka.core.models import Host
from majakka.core.plugins import (
    Button,
    DrawerContent,
    DrawerGroup,
    DrawerPart,
    Fields,
    FieldType,
    InputField,
    Rows,
    Switch,
    Text,
    drawer_href,
    rows_of,
)

from .changes import Image, Pair
from .compose import (
    RESTART,
    SERVICE_NAME,
    Compose,
    ComposeError,
    Shared,
    check_env,
    check_project_name,
    join_image,
    split_image,
)
from .envfile import EnvFile, interpolate, is_reference, is_secret
from .state import BUILD, RELEASE, Project, ProjectView

DOTENV = ".env"
OTHER = "_other"  # the choice of a tag that is not in the list
FOLDER = re.compile(r"/[A-Za-z0-9._/-]{1,250}")  # of a new project
SECRETS = "Values of variables named like a password, a token or a key are not shown."


class Wrong(ComposeError):
    """What the user entered is not right: by the name of the field, what to say there."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__(" ".join(fields.values()))
        self.fields = fields


def params_of(host: Host, project: Project) -> dict[str, str]:
    return {"host": host.id, "path": project.path}


def href(host: Host, project: Project, service: str = "", page: str = "") -> str:
    """The address of the drawer, with this service chosen."""
    more = {"service": service} if service else {}
    return drawer_href("docker", "project", params_of(host, project) | more, page)


# ------------------------------------------------------------------ rows
def _ports(name: str, items: Sequence[str] = (), shown_for: str = "") -> Rows:
    column = InputField(name="port", label="Port", placeholder="8080:80", max_length=80)
    rows: list[list[str | None]] = [[p] for p in items]
    return Rows(name=name, columns=[column], rows=rows, add="Add port", shown_for=shown_for)


def _mounts(name: str, items: Sequence[str] = (), shown_for: str = "") -> Rows:
    column = InputField(name="mount", label="Mount", placeholder="./data:/data", max_length=1000)
    rows: list[list[str | None]] = [[v] for v in items]
    return Rows(name=name, columns=[column], rows=rows, add="Add mount", shown_for=shown_for)


def _variables(
    name: str,
    items: Sequence[tuple[str, str | None]] = (),
    shown_for: str = "",
    add: str = "Add variable",
    example: tuple[str, str] = ("TZ", "Europe/Helsinki"),
) -> Rows:
    rows: list[list[str | None]] = [[key, _shown(key, value)] for key, value in items]
    columns = [
        InputField(name="key", label="Variable", placeholder=example[0], max_length=128),
        InputField(name="value", label="Value", placeholder=example[1], max_length=4000),
    ]
    return Rows(name=name, columns=columns, rows=rows, add=add, shown_for=shown_for)


def _build_args(
    name: str, items: Sequence[tuple[str, str | None]] = (), shown_for: str = ""
) -> Rows:
    return _variables(name, items, shown_for, "Add argument", ("APP_VERSION", "1.2.0"))


def _shared(name: str, part: Shared) -> Rows:
    if part.values is None:
        return _variables(name, part.items or (), "", "Add value", ("APP_VERSION", "1.2.0"))
    column = InputField(name="value", label="Value", max_length=4000)
    rows: list[list[str | None]] = [[v] for v in part.values]
    return Rows(name=name, columns=[column], rows=rows, add="Add value")


def _shared_groups(compose: Compose) -> list[DrawerGroup]:
    """The sections x-..., by the number that their fields have."""
    groups = []
    for i, part in enumerate(compose.shared()):
        hint = f"Shared by {', '.join(part.used_by)}." if part.used_by else "No service uses it."
        if part.values and any("=" in v and is_secret(v.partition("=")[0]) for v in part.values):
            content: DrawerPart = Text(
                text="It may have secrets: change it in the file.", hint=True
            )
        else:
            content = _shared(f"x{i}", part)
        groups.append(
            DrawerGroup(title=part.title[:80], hint=hint[:500], collapsible=True, parts=[content])
        )
    return groups


def _shown(key: str, value: str | None) -> str | None:
    """None: a secret, which is not shown. One that only names a variable is."""
    if not value:
        return ""
    return None if is_secret(key) and not is_reference(value) else value


# ------------------------------------------------------------------ the drawer of a project
def files_of(view: ProjectView) -> dict[str, EnvFile | None]:
    """The files with variables, as they are named in the project: None if one is not there."""
    names = [DOTENV, *(view.compose.env_files() if view.compose else [])]
    return {n: view.dotenv if n == DOTENV else view.env_files.get(n) for n in names}


def _service_fields(at: str, view: ProjectView, name: str, tags: Sequence[str]) -> Fields:
    assert view.compose is not None
    s = view.compose.service(name)
    repo, tag = _image(s.image)
    fields = [
        InputField(
            name=f"{at}_image",
            label="Image",
            default=repo,
            placeholder="nginx",
            max_length=255,
            help="It is built from a Dockerfile. With an image, the build gets that name."
            if s.build
            else "The repository, without the tag.",
        )
    ]
    if tags:
        choices = {t: t for t in dict.fromkeys([*([tag] if tag else []), *tags])}
        choices |= {"": "Not set (latest)"} if not tag else {}
        choices[OTHER] = "Another…"
        fields += [
            InputField(
                name=f"{at}_tag",
                label="Tag",
                type=FieldType.SELECT,
                choices=choices,
                default=tag,
                help="From the registry, newest first.",
            ),
            InputField(
                name=f"{at}_other",
                label="Another tag",
                when={f"{at}_tag": OTHER},
                placeholder="1.27-alpine",
                max_length=200,
            ),
        ]
    else:
        fields.append(
            InputField(
                name=f"{at}_tag", label="Tag", default=tag, placeholder="latest", max_length=200
            )
        )
    policies = dict(RESTART)
    if s.restart not in policies:  # such as on-failure:5
        policies[s.restart] = s.restart
    fields += [
        InputField(
            name=f"{at}_restart",
            label="Restart",
            type=FieldType.SELECT,
            choices=policies,
            default=s.restart,
            narrow=True,
        ),
        InputField(
            name=f"{at}_container",
            label="Container name",
            default=s.container_name,
            max_length=200,
            help="Empty: compose names it after the project and the service.",
        ),
    ]
    return Fields(fields=fields, shown_for=name)


def _image(image: str) -> tuple[str, str]:
    """The repository, and the tag, with the digest if it is pinned to one."""
    repo, tag, digest = split_image(image)
    return repo, f"{tag}@{digest}" if tag and digest else digest or tag


def project(
    host: Host,
    p: Project,
    view: ProjectView,
    tags: Mapping[str, Sequence[str]],
    seen: str,
    move_to: str = "",
    service: str = "",
) -> DrawerContent:
    """``tags``: of the image of each service, by the name of the service. ``seen``: what says that
    the files are still those that the user saw. ``move_to``: the folder it should be in, if it is
    not."""
    compose = view.compose
    if compose is None:
        raise ComposeError(view.error or "The compose file cannot be read.")
    names = compose.service_names
    found = "builds its images" if p.builds else "released images"
    fields = [
        InputField(
            name="name",
            label="Project name",
            default=compose.name_in_file,
            placeholder=p.title,
            max_length=63,
            help="" if p.named else "It has none in its compose file yet.",
        ),
        InputField(
            name="type",
            label="Project type",
            type=FieldType.SELECT,
            choices={
                "": f"Detect ({found})",
                BUILD: "Builds its images",
                RELEASE: "Released images",
            },
            default=p.kind,
            help="One that builds its images always starts with --build.",
        ),
    ]
    facts: list[DrawerPart] = [
        Text(label="Host", text=host.name),
        Text(label="Compose file", text=p.path),
    ]
    if len(p.files) > 1:
        more = ", ".join(p.files[1:])
        facts.append(Text(text=f"Also uses {more}. Changes go to the first file.", hint=True))
    if move_to:
        into, _, folder = move_to.rpartition("/")
        fields += [
            InputField(
                name="move",
                label="Location",
                type=FieldType.SELECT,
                choices={"": f"Stays in {p.directory}", "true": f"Move to {into}/"},
                help=f"The preferred project folder of the host is {into}. If the project runs, "
                "it stops while it is moved.",
            ),
            InputField(
                name="folder",
                label="New folder name",
                default=folder,
                max_length=255,
                when={"move": "true"},
            ),
        ]
    left = [DrawerGroup(title="Project", parts=[*facts, Fields(fields=fields)])]
    for i, (name, file) in enumerate(files_of(view).items()):
        left.append(
            DrawerGroup(
                title=f"Variables in {name}"[:80],
                hint=("Compose fills in ${NAME} with these. " if name == DOTENV else "")
                + ("" if file else "The file is not there yet: a variable makes it. ")
                + (SECRETS if i == 0 else ""),
                collapsible=i > 0,
                parts=[
                    _variables(f"file{i}", [(v.key, v.value) for v in file.variables])
                    if file
                    else _variables(f"file{i}")
                ],
            )
        )
    left += _shared_groups(compose)
    its = [(f"s{i}", name, compose.service(name)) for i, name in enumerate(names)]
    build_args: list[DrawerPart] = [
        _build_args(f"{at}_args", s.build_args, n) for at, n, s in its if s.build
    ]
    chooser: list[DrawerPart] = [
        Switch(
            label="Service",
            choices={n: n for n in names},
            default=service if service in names else names[0],
        )
    ]
    return DrawerContent(
        name=p.title,
        columns=[
            left,
            [
                DrawerGroup(
                    title="Service",
                    parts=[
                        *chooser,
                        *(_service_fields(at, view, n, tags.get(n, ())) for at, n, _ in its),
                    ],
                )
            ],
            [
                DrawerGroup(
                    title="Ports",
                    hint="published:target, or address:published:target/udp.",
                    parts=[_ports(f"{at}_ports", s.ports, n) for at, n, s in its],
                ),
                DrawerGroup(
                    title="Mounts",
                    hint="A path or volume, then the path in the container. With :ro: read-only.",
                    parts=[_mounts(f"{at}_mounts", s.volumes, n) for at, n, s in its],
                ),
                DrawerGroup(
                    title="Environment",
                    hint="${NAME} takes a value from .env.",
                    parts=[_variables(f"{at}_env", s.environment, n) for at, n, s in its],
                ),
                *(
                    [
                        DrawerGroup(
                            title="Build arguments",
                            hint="For ARG in the Dockerfile, when the image is built. "
                            "${NAME} takes a value from .env.",
                            parts=build_args,
                        )
                    ]
                    if build_args
                    else []
                ),
            ],
        ],
        save=Button(
            action="edit", label="Save", primary=True, params={**params_of(host, p), "seen": seen}
        ),
        more=[
            Button(
                action="edit_up",
                label="Save and recreate",
                params={**params_of(host, p), "seen": seen},
            )
        ],
    )


@dataclass(slots=True)
class Edited:
    """The files as they should be, and what else to do."""

    compose: Compose
    files: dict[str, EnvFile] = field(default_factory=dict)  # those that change, by their names
    renamed: str = ""

    def values(self, view: ProjectView) -> dict[str, str]:
        dotenv = self.files.get(DOTENV, view.dotenv)
        return {v.key: v.value for v in dotenv.variables} if dotenv else {}


def _try(wrong: dict[str, str], name: str, change: Callable[[], object]) -> None:
    try:
        change()
    except ComposeError as exc:
        wrong.setdefault(name, str(exc))


def _set_list(
    c: Compose, service: str, key: str, rows: Rows, params: Mapping[str, str], wrong: dict[str, str]
) -> None:
    def one(at: int, spec: str) -> None:
        if spec in given[:at]:
            raise ComposeError("It is in the list twice.")
        c.check_item(service, key, spec)

    before = len(wrong)
    given = [str(row[0]) for row in rows_of(params, rows)]
    if given == (c.service(service).ports if key == "ports" else c.service(service).volumes):
        return
    for i, spec in enumerate(given):
        _try(wrong, f"{rows.name}.{i}", lambda i=i, spec=spec: one(i, spec))  # type: ignore[misc]
    if len(wrong) == before:
        _try(wrong, rows.name, lambda: c.set_items(service, key, given))


def _set_variables(
    now: Sequence[tuple[str, str | None]],
    rows: Rows,
    params: Mapping[str, str],
    put: Callable[[str, str], None],
    remove: Callable[[str], None],
    wrong: dict[str, str],
    check: Callable[[str, str], object] = check_env,
) -> bool:
    """Set those that changed, and remove those that are gone. Returns whether any did."""
    old = dict(now)
    sent = rows_of(params, rows)
    keys = [str(row[0] or "") for row in sent]
    todo: list[tuple[str, str]] = []
    for i, (key, value) in enumerate(zip(keys, (row[1] for row in sent), strict=True)):
        name = f"{rows.name}.{i}"
        if key in keys[:i]:
            wrong[name] = f"{key} is in the list twice."
        elif value is None:  # it was not shown, and stays
            if key not in old:
                wrong[name] = "Enter its value again: it was hidden, under another name."
        elif key in old and value == (old[key] or ""):
            continue
        else:
            _try(wrong, name, lambda key=key, value=value: check(key, value))  # type: ignore[misc]
            todo.append((key, value))
    gone = [key for key in old if key not in keys]
    if wrong:
        return False
    for key in gone:
        remove(key)
    for key, value in todo:
        put(key, value)
    return bool(gone or todo)


def _set_image(c: Compose, service: str, at: str, params: Mapping[str, str]) -> None:
    repo, tag = params.get(f"{at}_image", "").strip(), params.get(f"{at}_tag", "").strip()
    if tag == OTHER:
        tag = params.get(f"{at}_other", "").strip()
    current = c.service(service)
    if (repo, tag) == _image(current.image):
        return
    if not repo:
        raise ComposeError("Give an image.")
    # A digest alone follows an @; a tag, also one with its digest, follows a colon.
    c.set_image(service, f"{repo}@{tag}" if tag.startswith("sha256:") else join_image(repo, tag))


def edited(p: Project, view: ProjectView, params: Mapping[str, str]) -> Edited:
    """What the user entered, in the files as they are now. Raises Wrong."""
    if view.compose is None:
        raise ComposeError(view.error or "The compose file cannot be read.")
    c = Compose(view.text)
    out, shared = Edited(c), c.shared()
    wrong: dict[str, str] = {}
    name = params.get("name", c.name_in_file).strip()
    if name != c.name_in_file:
        _try(wrong, "name", lambda: c.set_name(name))
        out.renamed = name if name != p.run_name else ""
    if params.get("type", "") not in ("", BUILD, RELEASE):
        wrong["type"] = "No such type."
    for i, (file_name, file) in enumerate(files_of(view).items()):
        if f"file{i}" not in params:
            continue
        env = EnvFile(file.dump() if file else "")
        now = [(v.key, v.value) for v in env.variables]
        if _set_variables(now, _variables(f"file{i}"), params, env.set, env.remove, wrong):
            out.files[file_name] = env
    for i, service in enumerate(c.service_names):
        _edit_service(c, service, f"s{i}", params, wrong)
    # After the services: those that merge a section are compared with what it was.
    if _edit_shared(c, shared, params, wrong) and not wrong:
        out.compose = Compose(c.dump())  # so that they have what it is now
    if wrong:
        raise Wrong(wrong)
    return out


def _edit_shared(
    c: Compose, shared: Sequence[Shared], params: Mapping[str, str], wrong: dict[str, str]
) -> bool:
    """``shared``: as the user saw it. Returns whether any of it changes."""
    changed = False
    for i, part in enumerate(shared):
        rows, path = _shared(f"x{i}", part), part.path
        if rows.name not in params:
            continue
        if part.values is None:
            changed |= _set_variables(
                part.items or (),
                rows,
                params,
                lambda key, value, path=path: c.set_shared(path, key, value),  # type: ignore[misc]
                lambda key, path=path: c.remove_shared(path, key),  # type: ignore[misc]
                wrong,
                lambda key, value, path=path: c.check_shared(path, key, value),  # type: ignore[misc]
            )
            continue
        given = [str(row[0]) for row in rows_of(params, rows)]
        if given != part.values:
            changed = True
            _try(wrong, rows.name, lambda: c.set_shared_list(path, given))  # noqa: B023 - now
    return changed


def _edit_service(
    c: Compose, service: str, at: str, params: Mapping[str, str], wrong: dict[str, str]
) -> None:
    s = c.service(service)
    if f"{at}_image" in params:
        _try(wrong, f"{at}_image", lambda: _set_image(c, service, at, params))
    for key, now in (("restart", s.restart), ("container_name", s.container_name)):
        name = f"{at}_{key.removesuffix('_name')}"
        value = params.get(name, now).strip()
        if value != now:
            _try(
                wrong,
                name,
                lambda key=key, value=value: c.set_value(service, key, value),  # type: ignore[misc]
            )
    if f"{at}_ports" in params:
        _set_list(c, service, "ports", _ports(f"{at}_ports"), params, wrong)
    if f"{at}_mounts" in params:
        _set_list(c, service, "volumes", _mounts(f"{at}_mounts"), params, wrong)
    if f"{at}_env" in params:
        _set_variables(
            s.environment,
            _variables(f"{at}_env"),
            params,
            lambda key, value: c.set_env(service, key, value),
            lambda key: c.remove_env(service, key),
            wrong,
        )
    if s.build and f"{at}_args" in params:
        _set_variables(
            s.build_args,
            _build_args(f"{at}_args"),
            params,
            lambda key, value: c.set_build_arg(service, key, value),
            lambda key: c.remove_build_arg(service, key),
            wrong,
        )


def as_edited(view: ProjectView, new: Edited) -> ProjectView:
    """The project as compose will resolve it, as far as its images go: to compare versions
    before anything is written."""
    values = new.values(view) | view.shell
    services = {str(k): dict(v or {}) for k, v in (view.config.get("services") or {}).items()}
    for s in new.compose.all_services():
        if s.name in services and s.image:
            services[s.name]["image"] = interpolate(s.image, values)[0]
    return replace(view, config={**view.config, "services": services} if view.config else {})


def new_versions(view: ProjectView, new: Edited) -> list[Pair]:
    """The images that the files will name, next to those that they name now."""
    assert view.compose is not None
    values = new.values(view) | view.shell
    found = []
    for s in new.compose.all_services():
        before = view.resolved(view.compose.service(s.name).image)
        after = interpolate(s.image, values)[0]
        if before and before != after:
            found.append(Pair(s.name, Image(before), Image(after)))
    return found


# ------------------------------------------------------------------ a new project
def add(hosts: Mapping[str, str], host: str) -> DrawerContent:
    """``hosts``: the folder for new projects of each host, by its id and name."""
    params = {"new": "yes"}
    return DrawerContent(
        columns=[
            [
                DrawerGroup(
                    title="Project",
                    parts=[
                        Fields(
                            fields=[
                                InputField(
                                    name="host",
                                    label="Host",
                                    type=FieldType.SELECT,
                                    choices=dict(hosts),
                                    default=host if host in hosts else next(iter(hosts)),
                                    required=True,
                                ),
                                InputField(
                                    name="name",
                                    label="Project name",
                                    placeholder="bookstack",
                                    max_length=63,
                                    required=True,
                                ),
                                InputField(
                                    name="folder",
                                    label="Folder",
                                    placeholder="/opt/stacks/bookstack",
                                    max_length=250,
                                    help="For its compose.yaml. Empty: a folder with its name, in "
                                    "the preferred project folder of the host.",
                                ),
                            ]
                        )
                    ],
                ),
                DrawerGroup(
                    title=f"Variables in {DOTENV}",
                    hint="Compose fills in ${NAME} with these.",
                    parts=[_variables("file0")],
                ),
            ],
            [
                DrawerGroup(
                    title="Service",
                    hint="Its first one. Add others to the file on the host.",
                    parts=[
                        Fields(
                            fields=[
                                InputField(
                                    name="service",
                                    label="Service name",
                                    placeholder="app",
                                    max_length=63,
                                    required=True,
                                ),
                                InputField(
                                    name="s0_image",
                                    label="Image",
                                    placeholder="lscr.io/linuxserver/bookstack",
                                    max_length=255,
                                    required=True,
                                ),
                                InputField(
                                    name="s0_tag", label="Tag", placeholder="latest", max_length=200
                                ),
                                InputField(
                                    name="s0_restart",
                                    label="Restart",
                                    type=FieldType.SELECT,
                                    choices=RESTART,
                                    default="unless-stopped",
                                    narrow=True,
                                ),
                                InputField(
                                    name="s0_container",
                                    label="Container name",
                                    max_length=63,
                                    help="Empty: compose names it after the project and service.",
                                ),
                            ]
                        )
                    ],
                )
            ],
            [
                DrawerGroup(
                    title="Ports",
                    hint="published:target, or address:published:target/udp.",
                    parts=[_ports("s0_ports")],
                ),
                DrawerGroup(
                    title="Mounts",
                    hint="A path or volume, then the path in the container. With :ro: read-only.",
                    parts=[_mounts("s0_mounts")],
                ),
                DrawerGroup(
                    title="Environment",
                    hint="${NAME} takes a value from .env.",
                    parts=[_variables("s0_env")],
                ),
            ],
        ],
        save=Button(action="create", label="Save", primary=True, params=params),
        more=[Button(action="create_up", label="Save and start", params=params)],
    )


def created(params: Mapping[str, str]) -> Edited:
    """The files of a new project. Raises Wrong."""
    wrong: dict[str, str] = {}
    name = params.get("name", "").strip()
    _try(wrong, "name", lambda: check_project_name(name))
    service = params.get("service", "").strip()
    if not SERVICE_NAME.match(service):
        wrong["service"] = "Give a name with letters, digits, dots, dashes and underscores."
    if not params.get("s0_image", "").strip():
        wrong["s0_image"] = "Give an image."
    # The indents of the list say how those in the file will look.
    c = Compose("services:\n  app:\n    image: x\n    ports:\n      - '1'\n")
    raw = c.services.pop("app")
    del raw["ports"]
    c.services[service if "service" not in wrong else "app"] = raw
    own = c.service_names[0]
    if "name" not in wrong:
        c.set_name(name)
    _edit_service(c, own, "s0", {k: v for k, v in params.items() if v}, wrong)
    env = EnvFile("")
    _set_variables([], _variables("file0"), params, env.set, env.remove, wrong)
    for volume in c.service(own).volumes:  # one that has a name has to be defined
        source, colon, _ = volume.partition(":")
        if colon and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", source):
            c.define_volume(source)
    if wrong:
        raise Wrong(wrong)
    return Edited(c, {DOTENV: env} if env.variables else {})


def folder_of(params: Mapping[str, str], parent: str) -> str:
    """Where the new project goes. ``parent``: the folder of the host for projects."""
    given = params.get("folder", "").strip().rstrip("/")
    if not given:
        return posixpath.join(parent, params.get("name", "").strip())
    if (
        not FOLDER.fullmatch(given)
        or given != posixpath.normpath(given)
        or given.startswith("//")
        or given.count("/") < 2
    ):
        raise Wrong({"folder": "Give the full path of a folder of its own, such as /opt/web."})
    return given
