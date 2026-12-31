"""The volumes and images on a host that no container uses, and that belong to no compose project.

Docker says which ones no container has. A project that is down has no containers either, so what
its compose file names, or what Docker labelled with its name, is not orphaned.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from pydantic import BaseModel

from .compose import split_image
from .cves import TRIVY, VOLUME

if TYPE_CHECKING:
    from .state import Project

NONE = "<none>"  # what docker says for an image without a name or tag
_ANONYMOUS = re.compile(r"[0-9a-f]{64}")

# For the command that reads a host.
READ = (
    "echo @@volumes; vols=$(docker volume ls -q -f dangling=true 2>/dev/null); "
    '[ -n "$vols" ] && docker volume inspect --format \'{{.Name}}\t{{.CreatedAt}}\t'
    '{{index .Labels "com.docker.compose.project"}}\' $vols 2>/dev/null; '
    "echo @@all_images; docker image ls --no-trunc --digests --format "
    "'{{.ID}}\t{{.Repository}}\t{{.Tag}}\t{{.Digest}}\t{{.Size}}\t{{.CreatedAt}}' 2>/dev/null; "
)


class Volume(BaseModel):
    """One that no container uses."""

    name: str
    created: str = ""  # the date
    project: str = ""  # the compose project that made it

    @property
    def anonymous(self) -> bool:
        return bool(_ANONYMOUS.fullmatch(self.name))


class StoredImage(BaseModel):
    """One that no container uses."""

    id: str
    repository: str = ""  # empty: it has no name, as when its tag moved on to a newer image
    tag: str = ""
    digest: str = ""
    size: str = ""  # as Docker says it: "187MB"
    created: str = ""  # the date

    @property
    def name(self) -> str:
        if not self.repository:
            return ""
        return self.repository + (f":{self.tag}" if self.tag else "")


def _known(text: str) -> str:
    return "" if text == NONE else text


def parse_volumes(text: str) -> list[Volume]:
    found = []
    for line in text.splitlines():
        name, _, rest = line.partition("\t")
        created, _, project = rest.partition("\t")
        if name.strip():
            found.append(Volume(name=name.strip(), created=created[:10], project=project.strip()))
    return sorted(found, key=lambda v: (v.anonymous, v.name))


def parse_images(text: str, used: Iterable[str]) -> list[StoredImage]:
    """``used``: the ids of the images that containers have, running or not."""
    in_use = set(used)
    found: dict[tuple[str, str, str], StoredImage] = {}
    for line in text.splitlines():
        cells = line.split("\t")
        if len(cells) != 6 or cells[0] in in_use:
            continue
        id_, repository, tag, digest, size, created = cells
        image = StoredImage(
            id=id_,
            repository=_known(repository),
            tag=_known(tag),
            digest=_known(digest),
            size=size,
            created=created[:10],
        )
        found.setdefault((id_, image.repository, image.tag), image)
    return sorted(found.values(), key=lambda i: (not i.name, i.name, i.id))


# ------------------------------------------------------------------ what projects need
def _names(project: Project) -> set[str]:
    """What compose may call the project. More than one if it does not run: its .env or the command
    line can say it too, but those are not read here."""
    folder = re.sub(r"[^a-z0-9_-]", "", posixpath.basename(project.directory).lower())
    return {n for n in (project.docker_name, project.name, folder.lstrip("_-")) if n}


def _fits(name: str, wanted: str) -> bool:
    """``wanted``, from a compose file, may have variables: then what is before the first counts."""
    before, variable, _ = wanted.partition("$")
    return bool(before) and name.startswith(before) if variable else name == wanted


def _repository(text: str) -> str:
    """As docker image ls says it: without the name of Docker Hub."""
    return text.removeprefix("docker.io/").removeprefix("library/")


def _needs(wanted: str, image: StoredImage) -> bool:
    if "$" in wanted:
        return _fits(image.name, _repository(wanted))
    repository, tag, digest = split_image(wanted)
    if _repository(repository) != image.repository:
        return False
    return image.digest == digest if digest else image.tag == (tag or "latest")


def orphaned_volumes(
    volumes: Sequence[Volume], projects: Sequence[Project], scans: bool
) -> list[Volume]:
    """``scans``: Majakka scans the host for CVEs, so what Trivy needs is in use."""
    names = {n for p in projects for n in _names(p)}
    named = [v for p in projects for v in p.volume_names]
    return [
        v
        for v in volumes
        if v.project not in names
        and not any(_fits(v.name, n) for n in named)
        and not (scans and v.name == VOLUME)
    ]


def orphaned_images(
    images: Sequence[StoredImage], projects: Sequence[Project], scans: bool
) -> list[StoredImage]:
    wanted = [i for p in projects for i in p.images] + ([TRIVY] if scans else [])
    # What compose calls an image that it builds, if the file gives it no name.
    built = {f"{n}{by}{s}" for p in projects for n in _names(p) for s in p.builds for by in "-_"}
    return [
        i
        for i in images
        if not i.name or not (i.repository in built or any(_needs(w, i) for w in wanted))
    ]
