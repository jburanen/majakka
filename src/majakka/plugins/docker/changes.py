"""Which versions change when a compose project is started, restarted or updated: what its
containers run now, next to what they would run after it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from majakka.core.plugins import Change

from . import registry
from .compose import split_image
from .state import Container, HostState, Project, ProjectView

NEW_BUILD = "new build"


@dataclass(slots=True)
class Changes:
    found: list[Change] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)  # services of which it could not be seen
    error: str = ""  # why nothing could be compared
    deployed: bool = False  # it has containers now


def _short(digest: str) -> str:
    return digest.removeprefix("sha256:")[:12]


def _version(image: str, digest: str = "") -> str:
    """Its tag, and the start of its digest if that is known: "latest (3f2a91c0b7de)"."""
    _repo, tag, pinned = split_image(image)
    digest = pinned or digest
    if not tag and pinned:
        return _short(pinned)
    return f"{tag or 'latest'} ({_short(digest)})" if digest else tag or "latest"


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
            after = _version(image) if image else NEW_BUILD
            result.found.append(
                Change(name=name, detail=_repo(image), before="not deployed", after=after)
            )
            continue
        pulls = not built and (pull or wanted.get("pull_policy") == "always")
        seen: set[tuple[str, str]] = set()
        for c in running:
            change = None
            if built:
                before = _version(c.image) if image else "current build"
                tag = _version(image) if image else ""
                after = f"{tag} ({NEW_BUILD})" if tag else NEW_BUILD
                change = Change(name=name, detail=_repo(image), before=before, after=after)
            elif image and not _same(c.image, image):
                moved = registry.where(c.image) != registry.where(image)
                change = Change(
                    name=name,
                    detail="" if moved else _repo(image),
                    before=c.image if moved else _version(c.image),
                    after=image if moved else _version(image),
                )
            elif image:
                change = await _same_tag(name, image, c, pulls, remote, result)
            if change and (change.before, change.after) not in seen:
                seen.add((change.before, change.after))
                result.found.append(change)
    return result


async def _same_tag(
    name: str,
    image: str,
    c: Container,
    pulls: bool,
    remote: Callable[[str], Awaitable[str | None]],
    result: Changes,
) -> Change | None:
    """The tag stays, but may be another image: one that is on the host already, or in the
    registry."""
    mine = _digest_of(c)
    before = _version(image, mine)
    if pulls and registry.ref(image) is not None:
        now = await remote(image)
        if now is not None and mine:
            if registry.same_image(image, c.digests, now):
                return None
            return Change(name=name, detail=_repo(image), before=before, after=_version(image, now))
        if not c.outdated:
            if name not in result.unknown:
                result.unknown.append(name)
            return None
    if c.outdated:
        after = f"{_version(image)} (newer image)"
        return Change(name=name, detail=_repo(image), before=before, after=after)
    return None


def _repo(image: str) -> str:
    return split_image(image)[0] if image else ""
