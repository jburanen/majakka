"""nginx in a container: finding it, and where the host has its files.

Majakka only needs SSH to the host that runs Docker, never the network of the container. It looks
into the container with ``docker exec``, and lets nginx in there test and load. Files are written on
the host, in the folders and volumes of the container: what is only in the container is lost when it
is made again, and a volume can be read-only for the container.
"""

from __future__ import annotations

import json
import posixpath
import shlex
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field


class Mount(BaseModel):
    inside: str
    source: str = ""  # on the host; empty: it is only in memory
    file: bool = False  # a single file


@dataclass(frozen=True, slots=True)
class Spot:
    """Where something is on the host."""

    path: str
    # Of a container: the folder on the host that it must stay in. The container can put links in
    # there, and Majakka is root on the host.
    within: str = ""
    guard: str = ""  # shell: stop if the container is another one now


class Container(BaseModel):
    id: str
    name: str
    status: str = "running"
    mounts: list[Mount] = Field(default_factory=list)
    ports: dict[int, list[int]] = Field(default_factory=dict)  # in it -> on the host
    host_network: bool = False
    gateways: list[str] = Field(default_factory=list)  # Docker itself, as nginx sees it

    def mount(self, path: str) -> Mount | None:
        """What has this path, or None if it is only in the container."""
        for m in sorted(self.mounts, key=lambda m: len(m.inside), reverse=True):
            if path == m.inside or (
                not m.file and path.startswith(f"{m.inside.rstrip('/')}/") and m.inside
            ):
                return m if m.source else None
        return None

    def spot(self, path: str) -> Spot | None:
        found = self.mount(path)
        if found is None:
            return None
        rest = path[len(found.inside) :].lstrip("/")
        there = posixpath.join(found.source, rest) if rest else found.source
        return Spot(there, found.source, self.guard("{ echo @@replaced; exit 0; }"))

    def guard(self, otherwise: str) -> str:
        """The folders are those of this container, not of a new one with its name."""
        name, id_ = shlex.quote(self.name), shlex.quote(self.id)
        return (
            f"[ \"$(docker inspect --type container -f '{{{{.Id}}}}' {name} 2>/dev/null)\" = {id_} "
            f"] || {otherwise}; "
        )

    def outside(self, port: int) -> int | None:
        """The port of the host that leads to this one, or None if Majakka knows of none."""
        if self.host_network:
            return port
        found = self.ports.get(port, [])
        return next((p for p in found if p in (80, 443)), found[0] if found else None)


_ABOUT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"status":{{json .State.Status}},'
    '"mounts":{{json .Mounts}},"ports":{{json .NetworkSettings.Ports}},'
    '"mode":{{json .HostConfig.NetworkMode}},"networks":{{json .NetworkSettings.Networks}}}'
)


def find_command(look: str) -> str:
    """Every container whose main process is nginx, or that is called so and runs it. ``look``: the
    script that reads its configuration, in there. What it says is in base64, so that a container
    can only speak for itself."""
    q = shlex.quote
    return (
        # A container can be removed meanwhile: that is no error.
        "{ if command -v docker >/dev/null; then docker ps -aq --no-trunc 2>/dev/null "
        "| xargs -r docker inspect --type container "
        "-f '{{.Id}} {{.State.Pid}} {{.State.Status}} {{.Name}} {{.Config.Image}}' 2>/dev/null "
        "| while read -r id pid status name image; do named=; "
        # The first has a plugin of its own, and the other only counts.
        'case "$name $image" in *nginx-proxy-manager*|*exporter*) continue;; '
        "*nginx*) named=yes;; esac; "
        'if [ "$status" = running ]; then '
        "case \"$(tr '\\0' ' ' < /proc/$pid/cmdline 2>/dev/null)\" in 'nginx: master'*) ;; "
        '*) [ -n "$named" ] && docker top "$id" 2>/dev/null </dev/null '
        "| grep -q 'nginx: master' || continue;; esac; "
        'elif [ -z "$named" ]; then continue; fi; '
        f'echo @@container; docker inspect --type container -f {q(_ABOUT)} "$id" </dev/null; '
        "docker inspect --type container -f '{{range .Mounts}}{{println .Source}}{{end}}' \"$id\" "
        "</dev/null | while IFS= read -r f; do "
        '[ -n "$f" ] && [ -f "$f" ] && printf \'@@single %s\\n\' "$f"; done; '
        'if [ "$status" = running ]; then echo @@inside; '
        f'timeout 30 docker exec "$id" sh -c {q(look)} 2>/dev/null </dev/null '
        "| base64 | tr -d '\\n'; echo; fi; done; fi; } 2>/dev/null; "
    )


def parse_about(text: str, single: list[str]) -> Container:
    """Raises ValueError. ``single``: the sources of mounts that are one file."""
    try:
        said: dict[str, Any] = json.loads(text)
        ports: dict[int, list[int]] = {}
        for inside, there in (said.get("ports") or {}).items():
            number, _, kind = inside.partition("/")
            if kind == "tcp" and there:
                found = [int(x["HostPort"]) for x in there if x.get("HostPort")]
                ports[int(number)] = list(dict.fromkeys(found))
        networks = (said.get("networks") or {}).values()
        gateways = [n.get(k) for n in networks for k in ("Gateway", "IPv6Gateway")]
        return Container(
            id=said["id"],
            name=said["name"].lstrip("/"),
            status=said["status"],
            mounts=[
                Mount(
                    inside=posixpath.normpath(m["Destination"]),
                    source=m.get("Source") or "",
                    file=m.get("Source") in single,
                )
                for m in said.get("mounts") or []
            ],
            ports=ports,
            host_network=said.get("mode") == "host",
            gateways=[g for g in gateways if g],
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Docker did not say what this container is.") from exc
