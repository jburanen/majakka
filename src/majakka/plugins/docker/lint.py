"""Best practice for compose files: what a page points out, and a standard layout to propose.

``findings()`` only reports. ``standardize()`` makes a copy in the standard layout, which changes
how the file looks but not what it does: the user sees the changes and confirms them first.
"""

from __future__ import annotations

import difflib
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum

from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from .compose import Compose, ComposeError, merges, port_text, scalar, split_image
from .envfile import is_secret


class Level(StrEnum):
    WARNING = "warning"  # likely to cause trouble
    ADVICE = "advice"  # better practice
    LAYOUT = "layout"  # only how it looks: standardize() fixes it


@dataclass(frozen=True, slots=True)
class Finding:
    level: Level
    service: str  # empty: about the whole file
    text: str


# The order of the top-level keys, and of the keys of a service. Others follow in their order.
TOP_ORDER = ("name", "services", "networks", "volumes", "configs", "secrets")
SERVICE_ORDER = (
    *("image", "build", "container_name", "hostname", "restart", "depends_on", "user"),
    *("entrypoint", "command", "working_dir", "env_file", "environment", "ports", "expose"),
    *("volumes", "networks", "network_mode", "devices", "cap_add", "cap_drop", "privileged"),
    *("labels", "logging", "healthcheck", "deploy"),
)


def findings(compose: Compose, *, running_name: str = "") -> list[Finding]:
    found: list[Finding] = []
    data = compose.data
    if "version" in data:
        found.append(
            Finding(Level.LAYOUT, "", "The top-level version is obsolete: compose ignores it.")
        )
    if not compose.name_in_file:
        text = "The file has no name, so Docker names the project after its folder."
        if running_name:
            text += f" It runs as {running_name}."
        found.append(Finding(Level.LAYOUT, "", f"{text} Set one to keep the name the same."))
    if list(data) != _ordered(list(data), TOP_ORDER):
        found.append(Finding(Level.LAYOUT, "", "The top-level keys are not in the usual order."))
    published: Counter[str] = Counter()
    for name in compose.service_names:
        service = compose.service(name)
        raw = compose.services[name]
        if not isinstance(raw, CommentedMap):
            continue
        if service.image:
            _repo, tag, digest = split_image(service.image)
            if not digest and tag in ("", "latest"):
                found.append(
                    Finding(
                        Level.WARNING,
                        name,
                        f"The image {service.image} has no fixed version: pin a tag, so that "
                        "an update happens when you choose it.",
                    )
                )
        elif not service.build:
            found.append(Finding(Level.WARNING, name, "It has neither an image nor a build."))
        if not service.restart and "deploy" not in raw:
            found.append(
                Finding(
                    Level.ADVICE,
                    name,
                    "No restart policy: it stays stopped after a crash or a restart of Docker. "
                    "unless-stopped is common.",
                )
            )
        if service.container_name:
            found.append(
                Finding(
                    Level.ADVICE, name, "container_name keeps it from having more than one replica."
                )
            )
        if raw.get("privileged") is True:
            found.append(Finding(Level.WARNING, name, "It is privileged: it has root on the host."))
        if "links" in raw:
            found.append(
                Finding(
                    Level.ADVICE,
                    name,
                    "links is legacy: services on the same network reach each other by name.",
                )
            )
        if raw.get("network_mode") == "host" and service.ports:
            found.append(
                Finding(Level.WARNING, name, "With network_mode host, compose ignores the ports.")
            )
        if "healthcheck" not in raw and service.depends_on:
            found.append(
                Finding(
                    Level.ADVICE,
                    name,
                    "It depends on others: a healthcheck lets them wait until it works.",
                )
            )
        for key, value in service.environment:
            if value and is_secret(key) and "${" not in value:
                found.append(
                    Finding(
                        Level.WARNING,
                        name,
                        f"{key} is written in the file. Put it in the .env file and write "
                        f"{key}: ${{{key}}} here.",
                    )
                )
        if isinstance(raw.get("environment"), CommentedSeq):
            found.append(
                Finding(
                    Level.LAYOUT, name, "The environment is a list: a mapping is easier to read."
                )
            )
        if any(_unquoted(p) for p in raw.get("ports") or []):
            found.append(
                Finding(
                    Level.LAYOUT,
                    name,
                    "Ports are not quoted: YAML can read some, such as 22:22, as numbers.",
                )
            )
        if not merges(raw) and list(raw) != _ordered(list(raw), SERVICE_ORDER):
            found.append(Finding(Level.LAYOUT, name, "Its keys are not in the usual order."))
        for port in service.ports:
            host_side = port.rsplit(":", 1)[0] if ":" in port else ""
            if host_side:
                published[host_side] += 1
    for port, count in published.items():
        if count > 1:
            found.append(
                Finding(Level.WARNING, "", f"{count} services publish the same port {port}.")
            )
    return found


def _unquoted(port: object) -> bool:
    """A port such as 22:22 without quotes. ruamel reads quoted ones as subclasses of str."""
    return type(port) is str and ":" in port


def _ordered(keys: list[object], order: tuple[str, ...]) -> list[object]:
    """Extensions (x-...) first, as they hold the anchors that others use; then the keys in
    ``order``; then the others, as they were."""
    rank = {k: i for i, k in enumerate(order)}
    return sorted(
        keys,
        key=lambda k: (
            0 if str(k).startswith("x-") else 1 if str(k) in rank else 2,
            rank.get(str(k), 0),
        ),
    )


def _reorder(mapping: CommentedMap, order: tuple[str, ...]) -> bool:
    keys = list(mapping)
    wanted = _ordered(keys, order)
    if keys == wanted:
        return False
    for i, key in enumerate(wanted):
        value = mapping.pop(key)
        mapping.insert(i, key, value)
    return True


def standardize(compose: Compose, name: str) -> tuple[Compose, list[str]]:
    """A copy of the file in the standard layout, and what changed, for people. ``name`` is the
    project name to write if the file has none: the one Docker runs it as."""
    new = Compose(compose.dump())
    new._indent = (2, 4, 2)
    changes: list[str] = []
    data = new.data
    if "version" in data:
        del data["version"]
        changes.append("Remove the obsolete version.")
    if not new.name_in_file and name:
        new.set_name(name)
        changes.append(f"Set the project name: {name}.")
    if _reorder(data, TOP_ORDER):
        changes.append("Put the top-level keys in the usual order.")
    for service in new.service_names:
        raw = new.services[service]
        if not isinstance(raw, CommentedMap):
            continue
        env = raw.get("environment")
        if isinstance(env, CommentedSeq):
            mapping = CommentedMap()
            for entry in env:
                key, eq, value = str(entry).partition("=")
                mapping[key] = scalar(value) if eq else None
            raw["environment"] = mapping
            changes.append(f"{service}: write the environment as a mapping.")
        ports = raw.get("ports")
        if isinstance(ports, CommentedSeq) and any(_unquoted(p) for p in ports):
            for i, port in enumerate(ports):
                if _unquoted(port):
                    ports[i] = DoubleQuotedScalarString(port_text(port))
            changes.append(f"{service}: quote the ports.")
        if not merges(raw) and _reorder(raw, SERVICE_ORDER):  # merged keys would be copied
            changes.append(f"{service}: put the keys in the usual order.")
    before, after = compose.dump(), new.dump()
    if before != after and not changes:
        changes.append("Indent lists under their key, by two spaces.")
    try:
        Compose(after)  # still a compose file
    except ComposeError as exc:  # pragma: no cover - a bug if it happens
        raise ComposeError(f"The standard layout would break the file: {exc}") from exc
    return new, changes


def line_changes(before: str, after: str, context: int = 2) -> list[tuple[str, str]]:
    """The lines that change, as ("-" or "+" or " ", line), with a few lines around them."""
    rows: list[tuple[str, str]] = []
    diff = difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=context)
    for line in diff:
        if line.startswith(("---", "+++")):
            continue
        if line.startswith("@@"):
            if rows:
                rows.append(("…", ""))
            continue
        rows.append((line[:1], line[1:]))
    return rows
