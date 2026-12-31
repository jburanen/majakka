"""A compose file, read and changed with ruamel.yaml so that what is not changed stays as it was:
comments, the order of keys, quotes and indentation.

Every change is one method of :class:`Compose`. Each checks what it is given, and raises
:class:`ComposeError` with a message for the user.
"""

from __future__ import annotations

import io
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarbool import ScalarBoolean
from ruamel.yaml.scalarint import ScalarInt
from ruamel.yaml.scalarstring import (
    DoubleQuotedScalarString,
    PlainScalarString,
    ScalarString,
    SingleQuotedScalarString,
)
from ruamel.yaml.util import load_yaml_guess_indent

MAX_SIZE = 512 * 1024  # bytes: larger files are not compose files we can show
# The compose specification: lower case letters, digits, dashes and underscores.
PROJECT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
SERVICE_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}$")
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}$")
# [[address:]published[-range]:]target[-range][/protocol]
PORT = re.compile(
    r"^(?:(?:(?P<ip>\[[0-9a-fA-F:.]+\]|[0-9.]+):)?(?P<published>\d{1,5}(?:-\d{1,5})?)?:)?"
    r"(?P<target>\d{1,5}(?:-\d{1,5})?)(?:/(?P<protocol>tcp|udp|sctp))?$"
)
# source:target[:mode], or only a target. Paths and names, no spaces at the ends.
VOLUME = re.compile(r"^(?:(?P<source>[^:\s][^:]*):)?(?P<target>/[^:]*)(?::(?P<mode>[a-z,]+))?$")
RESTART = {
    "": "Not set (no)",
    "no": "Never (no)",
    "always": "Always",
    "unless-stopped": "Unless stopped",
    "on-failure": "On failure",
}
# A tag or digest at the end of an image reference, after the last "/".
# A tag may be a variable, or have one in it: ${APP_TAG:-1.2}, $APP_TAG or v${MAJOR}.
_TAG_PART = r"(?:[\w.-]|\$\{[^}]{1,200}\}|\$\w+)"
_TAG = re.compile(
    rf"^(?P<repo>.+?)(?::(?P<tag>(?=[\w$]){_TAG_PART}{{1,128}}))?(?:@(?P<digest>\S+))?$"
)
IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/:@-]{0,254}$", re.IGNORECASE)


SHARED = "x-"  # how a section starts that compose skips, for parts that services share
SHARED_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./@-]{0,127}$")
MAX_VALUE = 4000  # characters of a value that the forms can change


class ComposeError(ValueError):
    """The file is not one we can work with, or a change is not valid. Says why, for the user."""


def _yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096  # never fold long lines that were not folded
    return y


def split_image(image: str) -> tuple[str, str, str]:
    """An image reference as (repository, tag, digest). An empty tag means latest."""
    head, slash, last = image.rpartition("/")
    match = _TAG.match(last)
    if not match:
        return image, "", ""
    repo = f"{head}{slash}{match['repo']}"
    return repo, match["tag"] or "", match["digest"] or ""


def join_image(repo: str, tag: str) -> str:
    return f"{repo}:{tag}" if tag else repo


def check_image(image: str) -> str:
    image = image.strip()
    if not IMAGE.match(image) or "//" in image or image.endswith((":", "/", "@")):
        raise ComposeError(f"Not an image reference: {image[:80]!r}.")
    return image


def check_project_name(name: str) -> str:
    name = name.strip()
    if not PROJECT_NAME.match(name):
        raise ComposeError(
            "A project name has lower case letters, digits, dashes and underscores, and starts "
            "with a letter or digit."
        )
    return name


def check_port(spec: str) -> str:
    spec = spec.strip()
    match = PORT.match(spec)
    if not match:
        raise ComposeError(
            f"Not a port: {spec[:40]!r}. Use target, published:target or address:published:target, "
            "such as 8080:80 or 127.0.0.1:8080:80/tcp."
        )
    for part in (match["published"], match["target"]):
        for number in (part or "").split("-"):
            if number and not 1 <= int(number) <= 65535:
                raise ComposeError(f"A port is between 1 and 65535, not {number}.")
    return spec


def check_volume(spec: str) -> str:
    spec = spec.strip()
    if not VOLUME.match(spec) or any(c in spec for c in "\n\r\t"):
        raise ComposeError(
            f"Not a mount: {spec[:80]!r}. Use source:/path/in/container[:ro], where the source is "
            "a path on the host or the name of a volume."
        )
    return spec


def check_env(key: str, value: str) -> tuple[str, str]:
    key = key.strip()
    if not ENV_KEY.match(key):
        raise ComposeError(
            "A variable has letters, digits and underscores, and does not start with a digit."
        )
    if "\n" in value or "\r" in value:
        raise ComposeError("The value of a variable is one line.")
    return key, value


def _text(value: Any) -> str:
    """A value from the file as text, for people."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _plain(value: Any) -> Any:
    """A value from ruamel as plain Python, for comparing and for JSON."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, str):
        return str(value)
    return value


def port_text(port: Any) -> str:
    """A port in the short syntax, also one in the long syntax."""
    if isinstance(port, dict):
        target = _text(port.get("target"))
        published = _text(port.get("published"))
        ip = _text(port.get("host_ip"))
        text = ":".join(x for x in (ip, published, target) if x)
        protocol = _text(port.get("protocol"))
        return f"{text}/{protocol}" if protocol and protocol != "tcp" else text
    return _text(port)


def volume_text(volume: Any) -> str:
    if isinstance(volume, dict):
        source, target = _text(volume.get("source")), _text(volume.get("target"))
        text = f"{source}:{target}" if source else target
        return f"{text}:ro" if volume.get("read_only") else text
    return _text(volume)


def env_items(environment: Any) -> list[tuple[str, str | None]]:
    """The variables of a service, in either syntax. None: taken from where compose runs."""
    if isinstance(environment, dict):
        return [(str(k), None if v is None else _text(v)) for k, v in environment.items()]
    items: list[tuple[str, str | None]] = []
    for entry in environment or []:
        key, eq, value = _text(entry).partition("=")
        items.append((key, value if eq else None))
    return items


def names(value: Any) -> list[str]:
    """depends_on, networks, env_file: a list, or a mapping whose keys are the names."""
    if isinstance(value, dict):
        return [str(k) for k in value]
    if isinstance(value, list):
        return [_text(v.get("path") if isinstance(v, dict) else v) for v in value]
    return [_text(value)] if value else []


@dataclass(slots=True)
class Service:
    """What a page shows about a service."""

    name: str
    image: str = ""
    build: bool = False
    build_args: list[tuple[str, str | None]] = field(default_factory=list)
    container_name: str = ""
    restart: str = ""
    ports: list[str] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)
    environment: list[tuple[str, str | None]] = field(default_factory=list)
    env_files: list[str] = field(default_factory=list)
    depends_on: list[str] = field(default_factory=list)
    networks: list[str] = field(default_factory=list)
    network_mode: str = ""
    command: str = ""


@dataclass(slots=True)
class Shared:
    """A mapping or a list in a section x-..., with its values of one line. What else is in it is
    left alone."""

    path: tuple[str, ...]  # ("x-build", "args"), or () for the sections that are one value
    used_by: list[str]  # services
    # One of these two: a list such as KEY=value has names too.
    items: list[tuple[str, str | None]] | None = None
    values: list[str] | None = None

    @property
    def title(self) -> str:
        return " / ".join(self.path) or "Shared values"


class Compose:
    """One compose file, in memory."""

    def __init__(self, text: str) -> None:
        if len(text.encode()) > MAX_SIZE:
            raise ComposeError(f"The file is larger than {MAX_SIZE // 1024} KiB.")
        try:
            data, indent, offset = load_yaml_guess_indent(text, yaml=_yaml())
        except YAMLError as exc:
            raise ComposeError(f"The file is not valid YAML: {str(exc)[:300]}") from None
        if not isinstance(data, CommentedMap):
            raise ComposeError("The file has no services: it is not a compose file.")
        services = data.get("services")
        if not isinstance(services, CommentedMap) or not services:
            raise ComposeError("The file has no services: it is not a compose file.")
        self.data: CommentedMap = data
        # How the file indents, so that a change does not change the other lines. ruamel guesses
        # how lists are indented, and the first indented line says it for mappings.
        found = re.search(r"^[^\s#][^\n]*:[ \t]*\n(?:[ \t]*(?:#[^\n]*)?\n)*( +)[^\s#-]", text, re.M)
        mapping = len(found[1]) if found else 2
        offset = offset or 0
        self._indent = (mapping, max(indent or 2, offset + 2), offset)

    # ------------------------------------------------------------------ reading
    @property
    def name_in_file(self) -> str:
        return _text(self.data.get("name")).strip()

    @property
    def project_name(self) -> str:
        """The top-level ``name``, or else the first service, as Majakka names a project."""
        return self.name_in_file or self.service_names[0]

    @property
    def services(self) -> CommentedMap:
        return self.data["services"]  # type: ignore[no-any-return]

    @property
    def service_names(self) -> list[str]:
        return [str(s) for s in self.services]

    def service(self, name: str) -> Service:
        raw = self._raw(name)
        image = _text(raw.get("image"))
        command = raw.get("command")
        build = raw.get("build")
        return Service(
            name=name,
            image=image,
            build="build" in raw,
            build_args=env_items(build.get("args")) if isinstance(build, dict) else [],
            container_name=_text(raw.get("container_name")),
            restart=_text(raw.get("restart")),
            ports=[port_text(p) for p in raw.get("ports") or []],
            volumes=[volume_text(v) for v in raw.get("volumes") or []],
            environment=env_items(raw.get("environment")),
            env_files=names(raw.get("env_file")),
            depends_on=names(raw.get("depends_on")),
            networks=names(raw.get("networks")),
            network_mode=_text(raw.get("network_mode")),
            command=" ".join(map(_text, command)) if isinstance(command, list) else _text(command),
        )

    def all_services(self) -> Iterator[Service]:
        for name in self.service_names:
            yield self.service(name)

    def top(self, key: str) -> list[str]:
        """The names under a top-level key, such as volumes or networks."""
        return names(self.data.get(key))

    def volume_names(self) -> list[str]:
        """What Docker calls the volumes that the file names itself: those with ``name``, and
        external ones."""
        volumes = self.data.get("volumes")
        found = []
        for key, value in volumes.items() if isinstance(volumes, dict) else ():
            if not isinstance(value, dict):
                continue
            external = value.get("external")
            own = value.get("name") or (external.get("name") if isinstance(external, dict) else "")
            if own or external:
                found.append(_text(own or key))
        return found

    def networks_used(self) -> list[str]:
        """The networks that the services are on: those they name, and "default" for a service
        that names none, as compose then puts it on the default network of the project."""
        used: dict[str, None] = {}
        for s in self.all_services():
            if s.network_mode:
                continue
            for n in s.networks or ["default"]:
                used[n] = None
        return list(used)

    def env_files(self) -> list[str]:
        """Every env_file of every service, once, in the order they come."""
        return list(dict.fromkeys(f for s in self.all_services() for f in s.env_files if f))

    def plain(self) -> dict[str, Any]:
        return _plain(self.data)  # type: ignore[no-any-return]

    def _raw(self, name: str) -> CommentedMap:
        raw = self.services.get(name)
        if raw is None:
            raise ComposeError(f"There is no service {name[:80]!r} in the file.")
        if not isinstance(raw, CommentedMap):
            # A service with nothing in it: give it a mapping so it can be changed.
            raw = CommentedMap()
            self.services[name] = raw
        return raw

    # ------------------------------------------------------------------ writing
    def dump(self) -> str:
        y = _yaml()
        mapping, sequence, offset = self._indent
        y.indent(mapping=mapping, sequence=sequence, offset=offset)
        out = io.StringIO()
        y.dump(self.data, out)
        return out.getvalue()

    def set_name(self, name: str) -> None:
        name = check_project_name(name)
        if "name" in self.data:
            self.data["name"] = name
        else:
            self.data.insert(0, "name", name)

    def set_image(self, service: str, image: str) -> None:
        raw = self._raw(service)
        image = check_image(image)
        if "image" in raw:
            raw["image"] = image
        else:
            raw.insert(0, "image", image)

    def set_value(self, service: str, key: str, value: str) -> None:
        """A simple setting, such as restart or container_name. Empty removes it."""
        if key not in ("restart", "container_name"):
            raise ComposeError(f"{key} cannot be set here.")
        raw = self._raw(service)
        value = value.strip()
        if key == "restart" and value not in RESTART:
            raise ComposeError(f"Not a restart policy: {value[:40]!r}.")
        if key == "container_name" and value and not SERVICE_NAME.match(value):
            raise ComposeError("A container name has letters, digits, dots, dashes, underscores.")
        if not value:
            raw.pop(key, None)
            return
        given: Any = scalar(value)  # "no" needs quotes: unquoted, it would mean false
        if key in raw:
            raw[key] = given
        else:
            raw.insert(_after(raw, "image", "build", "container_name"), key, given)

    def _list(self, service: str, key: str) -> CommentedSeq:
        raw = self._raw(service)
        found = raw.get(key)
        if isinstance(found, CommentedSeq):
            return found
        if found is not None:
            raise ComposeError(f"The {key} of {service} are not a list.")
        seq = CommentedSeq()
        raw[key] = seq
        return seq

    def check_item(self, service: str, key: str, spec: str) -> None:
        """A port or mount (``key``: ports or volumes) as set_items() takes it. What the file has
        already is right, whatever it is, such as ${PORT}:80."""
        as_text, check = _ITEMS[key]
        if spec not in map(as_text, self._raw(service).get(key) or []):
            check(spec)

    def set_items(self, service: str, key: str, specs: list[str]) -> None:
        """All ports or mounts of a service. Those that stay are not touched, with their comments
        and, in the long syntax, all that is not in their short form."""
        as_text, check = _ITEMS[key]
        now = [as_text(x) for x in self._raw(service).get(key) or []]
        if now == specs:
            return
        items = self._list(service, key)
        steps = SequenceMatcher(None, now, specs, autojunk=False).get_opcodes()
        for step, start, end, first, last in reversed(steps):  # from the end: indexes stay right
            if step == "equal":
                continue
            new = [check(s) for s in specs[first:last]]
            # Quoted: unquoted, YAML 1.1 reads the port 22:22 as a number in base 60.
            values = [DoubleQuotedScalarString(s) if key == "ports" else s for s in new]
            both = min(end - start, len(values))
            for i in range(both):
                items[start + i] = values[i]
            for _ in range(end - start - both):
                del items[start + both]
            for i, value in enumerate(values[both:]):
                items.insert(start + both + i, value)
        if not items:
            del self._raw(service)[key]

    def define_volume(self, name: str) -> None:
        volumes = self.data.setdefault("volumes", CommentedMap())
        if isinstance(volumes, CommentedMap):
            volumes.setdefault(name, None)

    def set_env(self, service: str, key: str, value: str) -> None:
        _set_variable(self._raw(service), "environment", key, value, service)

    def remove_env(self, service: str, key: str) -> None:
        _remove_variable(self._raw(service), "environment", key, service)

    def set_build_arg(self, service: str, key: str, value: str) -> None:
        _set_variable(self._build(service), "args", key, value, service)

    def remove_build_arg(self, service: str, key: str) -> None:
        _remove_variable(self._build(service), "args", key, service)

    # ------------------------------------------------------------------ sections x-...
    def shared(self) -> list[Shared]:
        """The mappings and lists of the sections x-..., each followed by those in it. One that is
        an alias of another is only there once."""
        found: list[Shared] = []
        seen: set[int] = set()
        uses = {name: _reached(raw) for name, raw in self.services.items()}

        def users(node: Any) -> list[str]:
            inside = _reached(node)
            return [str(name) for name, its in uses.items() if its & inside]

        def add(path: tuple[str, ...], node: Any) -> None:
            if id(node) in seen:
                return
            seen.add(id(node))
            if isinstance(node, CommentedMap):
                items = [(str(k), _one_line(node[k])) for k in _own(node) if _is_value(node[k])]
                found.append(Shared(path, users(node), items=items))
                for key in _own(node):
                    if isinstance(node[key], CommentedMap | CommentedSeq):
                        add((*path, str(key)), node[key])
            elif isinstance(node, CommentedSeq) and node and all(map(_is_value, node)):
                texts = [_text(v) for v in node]
                if all(ENV_KEY.match(t.partition("=")[0]) for t in texts) and "=" in "".join(texts):
                    found.append(Shared(path, users(node), items=env_items(node)))
                else:
                    found.append(Shared(path, users(node), values=texts))

        sections = [k for k in self.data if str(k).startswith(SHARED)]
        if single := [k for k in sections if _is_value(self.data[k])]:
            named = [s for s, its in uses.items() if any(id(self.data[k]) in its for k in single)]
            items = [(str(k), _one_line(self.data[k])) for k in single]
            found.append(Shared((), list(map(str, named)), items=items))
        for key in sections:
            add((str(key),), self.data[key])
        return found

    def _shared(self, path: tuple[str, ...]) -> Any:
        node: Any = self.data
        for key in path:
            node = node.get(key) if isinstance(node, CommentedMap) else None
        if not isinstance(node, CommentedMap | CommentedSeq):
            raise ComposeError(f"There is no {' / '.join(path)[:80]} in the file.")
        return node

    def check_shared(self, path: tuple[str, ...], key: str, value: str) -> None:
        node = self._shared(path)
        there = _own(node) if isinstance(node, CommentedMap) else []
        if key in there and not _is_value(node[key]):
            raise ComposeError(f"{key} is there already, with more than one line in it.")
        if key not in there and not SHARED_KEY.match(key):
            raise ComposeError("A name has letters, digits and _ . / @ - and no spaces.")
        if not path and not key.startswith(SHARED):
            raise ComposeError(f"The name of a shared value starts with {SHARED}.")
        if isinstance(node, CommentedSeq):
            check_env(key, value)
        if "\n" in value or "\r" in value:
            raise ComposeError("A value is one line.")

    def set_shared(self, path: tuple[str, ...], key: str, value: str) -> None:
        """A number or true stays one, and an anchor stays with its value."""
        self.check_shared(path, key, value)
        node = self._shared(path)
        if isinstance(node, CommentedSeq):
            for i, item in enumerate(node):
                if _text(item).partition("=")[0] == key:
                    node[i] = self._instead(item, f"{key}={value}")
                    return
            node.append(_bare(f"{key}={value}"))
        elif key in _own(node):
            node[key] = self._instead(node[key], value)
        else:
            node[key] = _bare(value)

    def remove_shared(self, path: tuple[str, ...], key: str) -> None:
        node = self._shared(path)
        if isinstance(node, CommentedMap) and key in _own(node):
            del node[key]
            return
        if isinstance(node, CommentedSeq):
            for i, item in enumerate(node):
                if _text(item).partition("=")[0] == key:
                    del node[i]
                    return
        raise ComposeError(f"There is no {key[:80]!r} any more. Reload the page.")

    def set_shared_list(self, path: tuple[str, ...], values: list[str]) -> None:
        items = self._shared(path)
        if any("\n" in v or "\r" in v for v in values):
            raise ComposeError("A value is one line.")
        now = [_text(x) for x in items]
        steps = SequenceMatcher(None, now, values, autojunk=False).get_opcodes()
        for step, start, end, first, last in reversed(steps):  # from the end: indexes stay right
            if step == "equal":
                continue
            new, both = values[first:last], min(end - start, last - first)
            for i in range(both):
                items[start + i] = self._instead(items[start + i], new[i])
            for _ in range(end - start - both):
                del items[start + both]
            for i, value in enumerate(new[both:]):
                items.insert(start + both + i, _bare(value))

    def _instead(self, old: Any, text: str) -> Any:
        """This value in place of ``old``, also where aliases name it."""
        new = _like(old, text)
        anchor = getattr(old, "anchor", None)
        if anchor is None or not anchor.value:
            return new
        new = _anchored(new, anchor.value)
        _swap(self.data, old, new, set())
        return new

    def _build(self, service: str) -> CommentedMap:
        """How a service is built, to change it. The short form, a folder, becomes a mapping."""
        raw = self._raw(service)
        build = raw.get("build")
        if isinstance(build, str) and build:
            mapping = CommentedMap()
            mapping["context"] = build
            raw["build"] = mapping
            return mapping
        if not isinstance(build, CommentedMap):
            raise ComposeError(f"{service} is not built from a Dockerfile.")
        # With a YAML anchor, a change for one service would be one for the others too.
        args = build.get("args")
        for name, other in self.services.items():
            its = other.get("build") if name != service and isinstance(other, dict) else None
            if its is build or (
                isinstance(its, dict)
                and build.get("args") is not None
                and its.get("args") is build["args"]
            ):
                titles = {id(self._shared(x.path)): x.title for x in self.shared() if x.path}
                where = titles.get(id(args)) or titles.get(id(build))
                raise ComposeError(
                    f"{service} and {name} share their build arguments with a YAML anchor. Change "
                    f"them in {where or 'the file on the host'}."
                )
        return build


def _set_variable(parent: CommentedMap, name: str, key: str, value: str, service: str) -> None:
    """Set a variable in the mapping or list ``name`` of ``parent``, in the syntax it has."""
    key, value = check_env(key, value)
    variables = parent.get(name)
    if variables is None:
        variables = CommentedMap()
        parent[name] = variables
    if isinstance(variables, CommentedMap):
        variables[key] = scalar(value)
        return
    if not isinstance(variables, CommentedSeq):
        raise ComposeError(f"The {name} of {service} is neither a list nor a mapping.")
    entry = f"{key}={value}"
    for i, item in enumerate(variables):
        if _text(item).partition("=")[0] == key:
            variables[i] = entry
            return
    variables.append(entry)


def _remove_variable(parent: CommentedMap, name: str, key: str, service: str) -> None:
    variables = parent.get(name)
    if isinstance(variables, CommentedMap) and key in variables:
        del variables[key]
    elif isinstance(variables, CommentedSeq) and (
        found := [i for i, x in enumerate(variables) if _text(x).partition("=")[0] == key]
    ):
        del variables[found[0]]
    else:
        raise ComposeError(f"{service} has no variable {key[:80]!r}. Reload the page.")
    if not variables:
        del parent[name]


# Of a service: how to write an item as text, and what checks a new one.
_ITEMS: dict[str, tuple[Callable[[Any], str], Callable[[str], str]]] = {
    "ports": (port_text, check_port),
    "volumes": (volume_text, check_volume),
}


def merges(mapping: CommentedMap) -> bool:
    return bool(getattr(mapping, "merge", None))


def _own(mapping: CommentedMap) -> list[Any]:
    """Its keys, without those that it merges from others with <<."""
    if not merges(mapping):
        return list(mapping)
    return [k for k in mapping if k in mapping._ok]


def _is_value(value: Any) -> bool:
    """One that a form can show in one line."""
    if isinstance(value, dict | list):
        return False
    text = _text(value)
    return "\n" not in text and len(text) <= MAX_VALUE


def _one_line(value: Any) -> str | None:
    return None if value is None else _text(value)


def _reached(node: Any, found: set[int] | None = None) -> set[int]:
    """The ids of all that is in it, also by aliases and merges. Only mappings, lists and values
    with an anchor: Python may have others, such as true, only once."""
    found = set() if found is None else found
    if id(node) in found:
        return found
    if isinstance(node, dict):
        found.add(id(node))
        for value in (*node.values(), *(getattr(node, "merge", None) or ())):
            _reached(value, found)
    elif isinstance(node, list):
        found.add(id(node))
        for value in node:
            _reached(value, found)
    elif (anchor := getattr(node, "anchor", None)) is not None and anchor.value:
        found.add(id(node))
    return found


def _swap(node: Any, old: Any, new: Any, seen: set[int]) -> None:
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, CommentedMap):
        places: list[Any] = _own(node)
    elif isinstance(node, CommentedSeq):
        places = list(range(len(node)))
    else:
        return
    for at in places:
        if node[at] is old:
            node[at] = new
        else:
            _swap(node[at], old, new, seen)


def _like(old: Any, text: str) -> Any:
    """The text as a value of the type that ``old`` has, or else in its quotes."""
    if isinstance(old, bool | ScalarBoolean) and text in ("true", "false"):
        return text == "true"
    if isinstance(old, int) and re.fullmatch(r"-?(0|[1-9]\d{0,17})", text):
        return int(text)
    if isinstance(old, float) and re.fullmatch(r"-?(0|[1-9]\d{0,8})\.\d{1,6}", text):
        return float(text)
    if isinstance(old, DoubleQuotedScalarString | SingleQuotedScalarString):
        return type(old)(text)
    return _bare(text)


def _bare(text: str) -> Any:
    """Without quotes, if it cannot be anything but text. ruamel adds those that YAML needs."""
    if re.match(r"[A-Za-z_/$]|\.{1,2}(/|$)", text) and text.lower() not in _WORDS:
        return text
    return scalar(text)


def _anchored(value: Any, name: str) -> Any:
    if isinstance(value, bool):
        return ScalarBoolean(value, anchor=name)
    if isinstance(value, int):
        return ScalarInt(value, anchor=name)
    kind = type(value) if isinstance(value, ScalarString) else PlainScalarString
    if isinstance(value, float):
        kind = DoubleQuotedScalarString
    return kind(str(value), anchor=name)


def _after(mapping: CommentedMap, *keys: str) -> int:
    """Where to insert a key: after the last of these keys that is there, or at the start."""
    places = [i for i, k in enumerate(mapping) if k in keys]
    return max(places) + 1 if places else 0


def scalar(value: str) -> Any:
    """A value that YAML 1.1, as compose reads it, could take for something else gets quotes:
    a number, a date, yes, no, on, off, null, or one with characters that mean something."""
    if _SAFE.fullmatch(value) and value.lower() not in _WORDS:
        return value
    return DoubleQuotedScalarString(value)


_SAFE = re.compile(r"[A-Za-z_/][A-Za-z0-9_./@+-]*")
_WORDS = {"y", "n", "yes", "no", "on", "off", "true", "false", "null", "nan", "inf"}
