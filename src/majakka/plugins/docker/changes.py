"""Which versions change when a compose project is started, restarted or updated: what its
containers run now, next to what they would run after it."""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from majakka.core.plugins import Change

from . import registry
from .compose import split_image
from .state import Container, HostState, Project, ProjectView

NEW_BUILD = "new build"
_FULL = re.compile(r"v?\d+\.\d+\.\d+")  # a tag that says all of the version


@dataclass(slots=True)
class Image:
    """An image that runs, or that would run."""

    name: str
    digest: str = ""
    labels: dict[str, Any] = field(default_factory=dict)
    on_host: bool = False  # Docker uses the one on the host, if it is there, and pulls none
    version: str = ""  # what it says itself, see versions()

    def text(self, tag: bool, digest: bool) -> str:
        """Such as "latest (1.27.3)". ``tag``: only that, and not the whole name. ``digest``: add
        the start of it, too."""
        _repo, own, pinned = split_image(self.name)
        name = (own or ("" if pinned else "latest")) if tag else self.name
        more = [self.version] if self.version and not _says(own, self.version) else []
        if (digest or not name) and (known := self.digest or pinned):
            more.append(_short(known))
        return f"{name} ({', '.join(more)})" if name and more else name or ", ".join(more)


@dataclass(slots=True)
class Pair:
    service: str
    before: Image
    after: Image

    def change(self) -> Change:
        moved = registry.where(self.before.name) != registry.where(self.after.name)
        same = _same(self.before.name, self.after.name)

        def text(image: Image, digest: bool) -> str:
            return image.text(not moved, digest)

        # The digest only tells apart what has the same tag, and no version that differs.
        old = text(self.before, same and not self.before.version)
        new = text(self.after, same and not self.after.version)
        if old == new:
            old, new = text(self.before, True), text(self.after, True)
        if same and not self.after.digest and not self.after.version:
            new = f"{new} (newer image)"
        detail = "" if moved else _repo(self.after.name)
        return Change(name=self.service, detail=detail, before=old, after=new)


@dataclass(slots=True)
class Changes:
    rows: list[Change | Pair] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)  # services of which it could not be seen
    error: str = ""  # why nothing could be compared
    deployed: bool = False  # it has containers now

    @property
    def found(self) -> list[Change]:
        """Each once: containers of one service usually change in the same way."""
        found = [r.change() if isinstance(r, Pair) else r for r in self.rows]
        return [c for i, c in enumerate(found) if c not in found[:i]]

    @property
    def images(self) -> list[Image]:
        return [i for r in self.rows if isinstance(r, Pair) for i in (r.before, r.after)]


async def versions(
    image: Image,
    on_host: Callable[[str], Awaitable[tuple[dict[str, Any], str] | None]],
    remote: Callable[[str], Awaitable[str | None]],
    version: Callable[[str, str], Awaitable[str]],
) -> None:
    """Fill in what is not known of an image yet. ``on_host``: the labels and the digest of an
    image that Docker has there, or None. ``remote``: as for compare(). ``version``: what the
    image with this digest says in its registry."""
    if image.on_host and (there := await on_host(image.name)):
        image.labels, image.digest = there
    elif not image.digest:
        pinned = split_image(image.name)[2]
        if pinned or not _FULL.match(split_image(image.name)[1]):
            image.digest = pinned or await remote(image.name) or ""
    if _FULL.match(split_image(image.name)[1]):
        return
    image.version = registry.version_in(image.labels, image.name)
    if not image.version and image.digest:
        image.version = await version(image.name, image.digest)


def _says(tag: str, version: str) -> bool:
    return tag.removeprefix("v") == version.removeprefix("v")


def _short(digest: str) -> str:
    return digest.removeprefix("sha256:")[:12]


def _tag(image: str) -> str:
    return Image(image).text(True, False)


def _same(one: str, other: str) -> bool:
    """The same name, tag and digest, however they are written: nginx is nginx:latest."""
    a, b = split_image(one), split_image(other)
    return (
        registry.where(one) == registry.where(other)
        and a[2] == b[2]
        and (a[1] or (not a[2] and "latest")) == (b[1] or (not b[2] and "latest"))
    )


def _digest_of(container: Container) -> str:
    """The digest that the registry gave the image it runs, from the repository of its name."""
    mine = registry.where(container.image)
    for entry in container.digests:
        repo, _, digest = entry.rpartition("@")
        if repo and registry.where(repo) == mine:
            return digest
    return ""


async def compare(
    project: Project,
    view: ProjectView,
    state: HostState,
    pull: bool,
    remote: Callable[[str], Awaitable[str | None]],
) -> Changes:
    """``pull``: new images are pulled first. ``remote``: the digest that a tag has in its
    registry now, or None if that is not known. A project without containers changes nothing: it
    is only started."""
    result = Changes()
    containers = state.containers_of(project)
    result.deployed = bool(containers)
    if not containers:
        return result
    if view.error or not view.config:
        result.error = view.error or view.config_error or "The compose file cannot be read."
        return result
    services: dict[str, Any] = view.config.get("services") or {}
    for name, wanted in services.items():
        built = project.built and bool(wanted.get("build"))
        image = str(wanted.get("image") or "")
        running = [c for c in containers if c.service == name]
        if not running:
            after = _tag(image) if image and not built else NEW_BUILD
            result.rows.append(
                Change(name=name, detail=_repo(image), before="not deployed", after=after)
            )
            continue
        pulls = not built and (pull or wanted.get("pull_policy") == "always")
        for c in running:
            if built:
                before = _tag(c.image) if image else "current build"
                after = f"{_tag(image)} ({NEW_BUILD})" if image else NEW_BUILD
                result.rows.append(
                    Change(name=name, detail=_repo(image), before=before, after=after)
                )
                continue
            if not image:
                continue
            old = Image(c.image, _digest_of(c), _labels_of(view, c))
            new = Image(image, on_host=not pulls)
            if _same(c.image, image) and not await _same_tag(name, old, new, c, remote, result):
                continue
            result.rows.append(Pair(name, old, new))
    return result


async def _same_tag(
    name: str,
    old: Image,
    new: Image,
    c: Container,
    remote: Callable[[str], Awaitable[str | None]],
    result: Changes,
) -> bool:
    """Whether the tag, which stays, is another image now: one that is on the host already, or in
    the registry."""
    if not new.on_host and registry.ref(new.name) is not None:
        now = await remote(new.name)
        if now is not None and old.digest:
            new.digest = now
            return not registry.same_image(new.name, c.digests, now)
        if not c.outdated:
            if name not in result.unknown:
                result.unknown.append(name)
            return False
    new.on_host = True
    return c.outdated


def _labels_of(view: ProjectView, container: Container) -> dict[str, Any]:
    """Of the container, which has those of its image."""
    for c in view.containers:
        if str(c.get("Id", "")).startswith(container.id):
            return dict((c.get("Config") or {}).get("Labels") or {})
    return {}


def _repo(image: str) -> str:
    return split_image(image)[0] if image else ""


def images_command(names: list[str]) -> str:
    """What Docker has of these images on the host. It says nothing of those that it has not."""
    return "; ".join(
        f"echo {shlex.quote(f'@@image {n}')}; docker image inspect --format "
        f"'{{{{json .Config.Labels}}}}{{{{println}}}}{{{{json .RepoDigests}}}}' {shlex.quote(n)} "
        "2>/dev/null"
        for n in names
    )


def parse_images(text: str) -> dict[str, tuple[dict[str, Any], str]]:
    """The labels and the digest of each, by its name."""
    found = {}
    for part in text.split("@@image ")[1:]:
        name, *lines = part.splitlines()
        try:
            labels, digests = (json.loads(line) for line in lines[:2])
        except ValueError:  # it is not there
            continue
        mine = [
            d
            for repo, _, d in (str(x).rpartition("@") for x in digests or [])
            if repo and registry.where(repo) == registry.where(name)
        ]
        found[name] = (labels or {}, mine[0] if mine else "")
    return found
