"""Where Oxidized gets its nodes from, and how to change that list.

Its API cannot add, change or remove nodes, so for the source csv (router.db) the plugin changes the
file on the host. The file has the logins of the devices: the host itself hides them, before a line
gets to Majakka, and it changes only the fields that are given.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shlex
from collections.abc import Mapping
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

SEPARATORS = {":": "[:]", ";": "[;]", ",": "[,]", "|": "[|]", "\t": r"\t"}  # as awk needs them
HIDDEN = "***"
# Where the configuration is in a container: in the image of the project, and in older ones.
IN_CONTAINER = (
    "/home/oxidized/.config/oxidized/config",
    "/root/.config/oxidized/config",
    "/etc/oxidized/config",
)
_SECRET = re.compile(r"pass|secret|enable|token|key|community|auth", re.I)
_FIRST = ("name", "ip", "model", "group", "username", "password")
LABELS = {"ip": "Address", "ssh_port": "SSH port", "telnet_port": "Telnet port"}
MAX_VALUE = 255


class SourceError(ValueError):
    """The message is for the user."""


class Column(BaseModel):
    """A field of the lines in the file."""

    model_config = ConfigDict(frozen=True)

    index: int = Field(ge=0, le=200)
    key: str  # as Oxidized calls it
    variable: bool = False  # from vars_map

    @property
    def secret(self) -> bool:
        return bool(_SECRET.search(self.key))

    @property
    def label(self) -> str:
        return LABELS.get(self.key, self.key.replace("_", " ").capitalize())


class Row(BaseModel):
    """A node in the file. Secrets are "***", or empty if they are not set."""

    line: int
    fields: list[str]

    def get(self, column: Column | None) -> str:
        return self.fields[column.index] if column and column.index < len(self.fields) else ""

    @property
    def mark(self) -> str:
        """Changes when what is shown of it does."""
        return hashlib.sha256(json.dumps(self.fields).encode()).hexdigest()[:16]


class Source(BaseModel):
    kind: str = ""  # csv, jsonfile, http or sql, or "" if it is not known
    file: str = ""  # on the host
    separator: str = ""
    columns: list[Column] = Field(default_factory=list)
    problem: str = ""  # why Majakka cannot change the list

    @property
    def editable(self) -> bool:
        return not self.problem and self.kind == "csv"

    def column(self, key: str) -> Column | None:
        return next((c for c in self.columns if c.key == key and not c.variable), None)

    def full_name(self, row: Row) -> str:
        group = row.get(self.column("group"))
        return "/".join(filter(None, (group, row.get(self.column("name")))))


class Config(BaseModel):
    """What Majakka needs of the configuration of Oxidized."""

    source: Source
    interval: int | None = None  # seconds between backups; 0: none on a schedule
    port: int = 8888
    prefix: str = ""
    web: bool = True


class Container(BaseModel):
    """One with Oxidized in it."""

    mounts: dict[str, str] = Field(default_factory=dict)  # folder in it -> on the host
    address: str = ""
    ports: dict[int, str] = Field(default_factory=dict)  # in it -> where the host has it

    def on_host(self, path: str) -> str:
        """Where the host has a file of the container, or "" if it is only in there."""
        for inside in sorted(self.mounts, key=len, reverse=True):
            if path == inside or path.startswith(inside.rstrip("/") + "/"):
                rest = path[len(inside) :].lstrip("/")
                return posixpath.join(self.mounts[inside], rest) if rest else self.mounts[inside]
        return ""


# ------------------------------------------------------------------ finding it
FIND_COMMAND = (
    "export LC_ALL=C; echo @@containers; "
    "docker ps --format '{{.ID}} {{.Image}} {{.Names}}' 2>/dev/null | grep -i oxidized "
    "| cut -d' ' -f1 | while read -r id; do "
    "docker inspect --format '{{json .Mounts}}{{println}}{{json .NetworkSettings}}' \"$id\" "
    "2>/dev/null; done; "
    "echo @@configs; "
    "{ systemctl show -p Environment oxidized 2>/dev/null | grep -o 'OXIDIZED_HOME=[^ ]*' "
    "| cut -d= -f2-; echo /etc/oxidized; "
    "getent passwd | cut -d: -f6 | sort -u | sed 's#/*$#/.config/oxidized#'; } "
    '| while read -r d; do [ -f "$d/config" ] && echo "$d/config"; done; '
    "echo @@end"
)


def parse_found(text: str) -> tuple[list[Container], list[str]]:
    """The containers, and the configurations outside of them."""
    if "@@end" not in text:
        raise SourceError("The host did not say where Oxidized is.")
    first, _, rest = text.partition("@@configs\n")
    lines = first.partition("@@containers\n")[2].splitlines()
    containers = []
    for mounts, network in zip(lines[::2], lines[1::2], strict=False):
        try:
            containers.append(_container(json.loads(mounts), json.loads(network)))
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
    # There can be others with this name, such as a proxy: first the one with the configuration.
    containers.sort(key=lambda c: not any("oxidized" in m for m in c.mounts))
    return containers, [x for x in rest.partition("@@end")[0].splitlines() if x]


def _container(mounts: Any, network: Any) -> Container:
    ports = {}
    for inside, places in (network.get("Ports") or {}).items():
        number, _, protocol = inside.partition("/")
        if places and protocol == "tcp":
            address = places[0].get("HostIp") or "127.0.0.1"
            address = "127.0.0.1" if address in ("0.0.0.0", "::") else address  # noqa: S104
            ports[int(number)] = f"{_in_url(address)}:{int(places[0]['HostPort'])}"
    addresses = [n.get("IPAddress") for n in (network.get("Networks") or {}).values()]
    return Container(
        mounts={m["Destination"]: m["Source"] for m in mounts or [] if m.get("Source")},
        address=next(filter(None, addresses), ""),
        ports=ports,
    )


def _in_url(address: str) -> str:
    return f"[{address}]" if ":" in address and not address.startswith("[") else address


def api_url(config: Config, container: Container | None) -> str:
    """Where the host itself reaches the API."""
    where = f"127.0.0.1:{config.port}"
    if container and (published := container.ports.get(config.port)):
        where = published
    elif container and container.address:
        where = f"{container.address}:{config.port}"
    return f"http://{where}{config.prefix}"


# ------------------------------------------------------------------ the configuration
_KEEP = "source|extensions|rest|interval"


def config_command(path: str) -> str:
    """Only the parts that Majakka needs, and without what looks like a secret. A number stays: it
    is where the file has the password, and not the password."""
    script = (
        r"/^[^ \t#-]/ { key = $0; sub(/:.*/, "
        r'"", key); gsub(/["\047 ]/, "", key); '
        rf"keep = (key ~ /^({_KEEP})$/) }} "
        r"keep { line = $0; low = tolower(line); "
        r"if (low ~ /^[ \t]*(- )?[\"\047]?[a-z_-]*(pass|token|secret|auth|key|cookie)[a-z_-]*"
        r"[\"\047]?[ \t]*:/ && low !~ /:[ \t]*[0-9]*[ \t]*(#.*)?$/) "
        rf'sub(/:.*/, ": \"{HIDDEN}\"", line); '
        r'gsub(/\/\/[^\/@ ]*@/, "//", line); print line }'
    )
    return f"[ -f {shlex.quote(path)} ] || exit 4; LC_ALL=C awk {shlex.quote(script)} " + (
        shlex.quote(path)
    )


class _Loader(yaml.SafeLoader):
    """Ruby's own types, such as !ruby/regexp /:/, as their text."""


def _ruby(loader: yaml.SafeLoader, _: str, node: yaml.Node) -> str:
    return str(loader.construct_scalar(node)) if isinstance(node, yaml.ScalarNode) else ""


_Loader.add_multi_constructor("!ruby/", _ruby)


def parse_config(text: str, path: str, container: Container | None) -> Config:
    """``path``: of the configuration, as Oxidized sees it."""
    try:
        found = yaml.load(text, _Loader)  # noqa: S506 - it is a SafeLoader
    except yaml.YAMLError as exc:
        raise SourceError(f"The configuration {path} cannot be read.") from exc
    if not isinstance(found, dict):
        raise SourceError(f"The configuration {path} has no source.")
    port, prefix, web = _web(found)
    interval = found.get("interval", 3600)
    return Config(
        source=_source(_dict(found.get("source")), path, container),
        interval=interval if isinstance(interval, int) and interval >= 0 else None,
        port=port,
        prefix=prefix,
        web=web,
    )


def _dict(value: Any) -> dict[Any, Any]:
    return value if isinstance(value, dict) else {}


def _web(found: dict[Any, Any]) -> tuple[int, str, bool]:
    new = _dict(_dict(found.get("extensions")).get("oxidized-web"))
    if new.get("load") is True:
        port, prefix = str(new.get("port") or 8888), str(new.get("url_prefix") or "")
    elif rest := found.get("rest"):  # "127.0.0.1:8888/prefix", or only the port
        place, _, prefix = str(rest).partition("/")
        port = place.rpartition(":")[2]
    else:
        return 8888, "", False
    prefix = prefix.strip("/")
    good = re.fullmatch(r"[\w./-]*", prefix)
    return int(port) if port.isdecimal() else 8888, f"/{prefix}" if prefix and good else "", True


def _source(found: dict[Any, Any], path: str, container: Container | None) -> Source:
    kind = str(found.get("default") or "")
    if kind != "csv":
        names = {
            "http": "another system, over HTTP",
            "sql": "a database",
            "jsonfile": "a JSON file",
        }
        what = names.get(kind, "a source that Majakka does not know")
        return Source(
            kind=kind, problem=f"Oxidized gets its nodes from {what}: change the list there."
        )
    csv = _dict(found.get("csv"))
    # Without a home, "~" would be the wrong one: that of the user of Oxidized.
    home = path.partition("/.config/")[0] if "/.config/" in path else posixpath.dirname(path)
    file = str(csv.get("file") or posixpath.join(posixpath.dirname(path), "router.db"))
    file = posixpath.normpath(re.sub(r"^~(?=/)", lambda _: home, file))
    where = container.on_host(file) if container else file
    source = Source(kind=kind, file=where, separator=_separator(csv.get("delimiter")))
    try:
        source.columns = _columns(csv)
    except (ValidationError, ValueError, TypeError):
        source.columns = []
    if csv.get("gpg") is True:
        source.problem = f"{file} is encrypted with GPG, so Majakka cannot change it."
    elif not where or not where.startswith("/"):
        source.problem = f"{file} is only in the container: put it in a folder of the host."
    elif not source.separator:
        source.problem = "The delimiter of the source is not one that Majakka knows, such as /:/."
    elif source.column("name") is None:
        source.problem = "The map of the source has no name."
    return source


def _separator(value: Any) -> str:
    text = str(value if value is not None else "")
    if len(text) > 2 and text.startswith("/") and text.endswith("/"):
        text = text[1:-1]
    text = {r"\t": "\t", r"\|": "|", r"\:": ":", r"\;": ";", r"\,": ","}.get(text, text)
    return text if text in SEPARATORS else ""


def _columns(csv: dict[Any, Any]) -> list[Column]:
    found = [Column(index=i, key=str(k)) for k, i in _dict(csv.get("map")).items()]
    found += [
        Column(index=i, key=str(k), variable=True) for k, i in _dict(csv.get("vars_map")).items()
    ]
    if len({c.index for c in found}) != len(found):
        return []  # one field for two things: a form cannot show that
    order = {k: i for i, k in enumerate(_FIRST)}
    return sorted(found, key=lambda c: (c.variable, order.get(c.key, len(order)), c.index))


# ------------------------------------------------------------------ the file
def rows_command(source: Source) -> str:
    """The lines with a node, as "<number>\\037<field>\\037...", without the secrets."""
    safe = "".join(f",{c.index}" for c in source.columns if not c.secret) + ","
    file = shlex.quote(source.file)
    script = (
        r'{ sub(/\r$/, ""); if ($0 == "" || $0 ~ /^[ \t]*#/) next; '
        rf"n = split($0, f, /{SEPARATORS[source.separator]}/); line = NR; "
        r'for (i = 1; i <= n; i++) { v = f[i]; if (v != "" && index(safe, "," (i-1) ",") == 0) '
        rf'v = "{HIDDEN}"; line = line "\037" v }} print line }}'
    )
    return (
        f"[ -f {file} ] || exit 4; echo @@sum; sha256sum < {file} | cut -d' ' -f1; echo @@rows; "
        f"LC_ALL=C awk -v safe={safe} {shlex.quote(script)} {file}; echo @@end"
    )


def parse_rows(text: str) -> tuple[str, list[Row]]:
    """The checksum of the file, and its nodes."""
    head, found, rest = text.partition("@@rows\n")
    if not found or "@@end" not in rest:
        raise SourceError("The file with the nodes cannot be read.")
    rows = []
    for line in rest.rpartition("@@end")[0].split("\n"):
        number, *fields = line.split("\x1f")
        if number.isdecimal() and fields:
            rows.append(Row(line=int(number), fields=fields))
    return head.partition("@@sum\n")[2].strip(), rows


def check_values(source: Source, values: Mapping[Column, str]) -> None:
    """Raises SourceError for what the file cannot have. ``values``: only those that change."""
    for column, value in values.items():
        if len(value) > MAX_VALUE or not value.isprintable():
            raise SourceError(f"{column.label}: up to {MAX_VALUE} characters, on one line.")
        if source.separator in value:
            raise SourceError(
                f'{column.label} cannot have "{source.separator}" in it: the file uses that '
                "between its fields."
            )
        if column.variable:
            continue
        if column.key == "name" and not re.fullmatch(r"[A-Za-z0-9][\w.:-]*", value, re.ASCII):
            raise SourceError("Name: letters, numbers, dots, hyphens and underscores.")
        if column.key == "group" and not re.fullmatch(r"[\w./ @+-]*", value):
            raise SourceError("Group: letters, numbers, spaces and . _ - / @ +.")
        if column.key == "ip" and not re.fullmatch(r"[A-Za-z0-9.:_/-]*", value):
            raise SourceError("Address: an IP address or a name.")
        if column.key == "model" and not re.fullmatch(r"[A-Za-z0-9_+-]+", value):
            raise SourceError("Model: the name that Oxidized has for it, such as ios.")


def _write(source: Source, checksum: str, script: str, values: Mapping[str, str]) -> str:
    """Run awk over the file. Its owner, rights and place stay, also if it is mounted by itself,
    and the one from before is next to it. Nothing is written if it changed meanwhile."""
    file, backup = shlex.quote(source.file), shlex.quote(source.file + ".majakka.bak")
    given = " ".join(f"{k}={shlex.quote(v)}" for k, v in values.items())
    return (
        f"set -e; [ \"$(sha256sum < {file} | cut -d' ' -f1)\" = {shlex.quote(checksum)} ] "
        "|| { echo @@changed; exit 0; }; "
        f"tmp=$(mktemp {shlex.quote(source.file + '.majakka-XXXXXX')}); "
        "trap 'rm -f \"$tmp\"' EXIT; "
        f'{given} LC_ALL=C awk {shlex.quote(script)} {file} > "$tmp"; '
        f'cp -p {file} {backup}; cat "$tmp" > {file}; echo @@written'
    )


def add_command(source: Source, checksum: str, values: Mapping[Column, str]) -> str:
    fields = [""] * (max(c.index for c in source.columns) + 1)
    for column, value in values.items():
        fields[column.index] = value
    line = source.separator.join(fields)
    return _write(source, checksum, '{ print } END { print ENVIRON["LINE"] }', {"LINE": line})


def change_command(source: Source, checksum: str, line: int, values: Mapping[Column, str]) -> str:
    """Only these fields of the line change."""
    given = {f"V{c.index}": v for c, v in values.items()}
    most = max(c.index for c in values) + 1
    between = r"\t" if source.separator == "\t" else source.separator
    sets = "".join(f' f[{c.index + 1}] = ENVIRON["V{c.index}"];' for c in values)
    script = (
        rf'NR == {line} {{ end = ""; if (sub(/\r$/, "")) end = "\r"; '
        rf"n = split($0, f, /{SEPARATORS[source.separator]}/); if (n < {most}) n = {most};"
        f"{sets} out = f[1]; "
        f'for (i = 2; i <= n; i++) out = out "{between}" f[i]; print out end; next }} {{ print }}'
    )
    return _write(source, checksum, script, given)


def remove_command(source: Source, checksum: str, lines: list[int]) -> str:
    gone = "," + ",".join(str(int(n)) for n in lines) + ","
    return _write(source, checksum, f'index("{gone}", "," NR ",") == 0', {})
