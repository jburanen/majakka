"""Volumes and images that no container uses, not even a stopped one: what is left over on a host.

They are only shown. A volume can hold the only copy of data, and one of a project that is down
is used again when the project starts, so that is said next to it.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from pydantic import BaseModel, Field

MAX_ITEMS = 1000  # of each kind, for one host
_PROJECT = "com.docker.compose.project"
_ANONYMOUS = re.compile(r"[0-9a-f]{64}")
_SIZE = re.compile(r"([0-9.]+)\s*([kKMGTP]?)i?B")
_UNITS = {"": 1, "K": 10**3, "M": 10**6, "G": 10**9, "T": 10**12, "P": 10**15}

# For the command that reads a host. Not the options of a volume: they can have the password of a
# network share. Images without a tag are asked for on their own: newer versions of Docker leave
# them out of the list, and with --all older ones add the steps of builds to it.
READ = (
    "echo @@unused_volumes; vols=$(docker volume ls -q -f dangling=true 2>/dev/null); "
    '[ -n "$vols" ] && docker volume inspect --format '
    "'{{.Name}}\t{{.Driver}}\t{{.CreatedAt}}\t{{json .Labels}}' $vols 2>/dev/null; "
    "echo @@all_images; for only in '' '-f dangling=true'; do docker image ls --no-trunc $only "
    "--format '{{.ID}}\t{{.Repository}}\t{{.Tag}}\t{{.Size}}\t{{.CreatedAt}}' 2>/dev/null; done; "
)


class UnusedVolume(BaseModel):
    name: str
    driver: str = "local"
    created: datetime | None = None
    project: str = ""  # the name of the compose project that made it

    @property
    def anonymous(self) -> bool:
        """Docker made up its name: nobody gave it one."""
        return bool(_ANONYMOUS.fullmatch(self.name))


class UnusedImage(BaseModel):
    id: str
    names: list[str] = Field(default_factory=list)  # with their tags; empty for one without
    size: int = 0  # bytes, with the layers that it shares with other images
    created: datetime | None = None  # when it was built, not when it was pulled


def _time(text: str) -> datetime | None:
    """2026-12-22T10:00:00+02:00, or as docker image ls says it: 2026-12-22 10:00:00 +0200 EET."""
    try:
        found = datetime.fromisoformat(" ".join(text.split()[:3]))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _bytes(text: str) -> int:
    match = _SIZE.match(text.strip())
    try:
        return int(float(match[1]) * _UNITS[match[2].upper()]) if match else 0
    except ValueError:
        return 0


def size_text(size: int) -> str:
    """As Docker writes it, in powers of 1000, in whole numbers from a megabyte up to a gigabyte."""
    if size >= 10**9:
        return f"{size / 10**9:.1f} GB"
    if size >= 10**6:
        return f"{size / 10**6:.0f} MB"
    return f"{size / 10**3:.0f} kB"


def parse_volumes(text: str) -> list[UnusedVolume]:
    found = []
    for line in text.splitlines():
        cells = line.split("\t")
        if len(cells) != 4 or not cells[0]:
            continue
        name, driver, created, raw = cells
        try:
            labels = json.loads(raw)
        except ValueError:
            labels = None
        project = labels.get(_PROJECT, "") if isinstance(labels, dict) else ""
        found.append(
            UnusedVolume(name=name, driver=driver, created=_time(created), project=str(project))
        )
    return sorted(found, key=lambda v: v.name)[:MAX_ITEMS]


def parse_images(text: str, image_ids: str) -> list[UnusedImage]:
    """``image_ids``: the id of each container and that of its image, by line."""
    used = {line.split()[-1] for line in image_ids.splitlines() if line.strip()}
    found: dict[str, UnusedImage] = {}
    for line in text.splitlines():
        cells = line.split("\t")
        if len(cells) != 5 or not cells[0] or cells[0] in used:
            continue
        image_id, repo, tag, size, created = cells
        image = found.setdefault(
            image_id, UnusedImage(id=image_id, size=_bytes(size), created=_time(created))
        )
        if repo != "<none>":
            name = repo if tag == "<none>" else f"{repo}:{tag}"
            if name not in image.names:
                image.names.append(name)
    return sorted(found.values(), key=lambda i: (not i.names, i.names, i.id))[:MAX_ITEMS]
