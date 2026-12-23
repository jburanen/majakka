"""The tags of an image, from its public registry, so that users can choose a version.

Docker Hub, GitHub (ghcr.io, also lscr.io, which serves the same images) and Quay. Others, such as
a registry in the lab, have no list: users type the tag. Only public images: nothing is sent but
the name of the image.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from majakka.core.plugins import CertificateError

from .compose import split_image

MAX_TAGS = 40  # offered in the list
_NUMBERS = re.compile(r"\d+")
_VERSION = re.compile(r"^v?\d")


def where(image: str) -> tuple[str, str]:
    """The registry and the repository of an image, such as ("docker.io", "library/nginx")."""
    repo, _tag, _digest = split_image(image)
    first, slash, rest = repo.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        registry, path = first.lower(), rest
    else:
        registry, path = "docker.io", repo
    if registry in ("docker.io", "index.docker.io", "registry-1.docker.io"):
        registry = "docker.io"
        if "/" not in path:
            path = f"library/{path}"
    if registry == "lscr.io":
        registry = "ghcr.io"
    return registry, path.lower()


def listed(image: str) -> bool:
    """Whether the registry of this image has a list of tags that Majakka can read."""
    return where(image)[0] in ("docker.io", "ghcr.io", "quay.io")


def _version_key(tag: str) -> list[int]:
    return [int(n) for n in _NUMBERS.findall(tag)[:4]]


def newest_first(tags: list[str]) -> list[str]:
    """Tags that are versions, such as 1.27 or v2.3.0-alpine, by their numbers, newest first; then
    the others, such as latest or stable, as they came."""
    numbered = sorted((t for t in tags if _VERSION.match(t)), key=_version_key, reverse=True)
    return [*numbered, *(t for t in tags if not _VERSION.match(t))]


_LINE = re.compile(r"^(v?)(\d+(?:\.\d+)*)(.*)$")


def _line(tag: str) -> tuple[str, list[int], str, list[int]] | None:
    """ "v", the numbers, what is after them with its numbers as #, and those numbers."""
    found = _LINE.match(tag)
    if not found:
        return None
    rest = found[3]
    numbers = [int(n) for n in found[2].split(".")]
    return found[1], numbers, _NUMBERS.sub("#", rest), [int(n) for n in _NUMBERS.findall(rest)]


def newest_in_line(tag: str, tags: list[str]) -> str | None:
    """The newest tag in the same line of versions as ``tag``, if it is newer: as many numbers,
    the same first one, and the same suffix but for its numbers, such as 1.27.4-alpine3.20 for
    1.27.1-alpine3.19. None for a tag such as latest, or one with only a major version, as 16:
    that tag itself moves on."""
    mine = _line(tag)
    if mine is None or len(mine[1]) < 2:
        return None
    best: tuple[list[int], list[int], str] | None = None
    for other in tags:
        theirs = _line(other)
        if theirs is None or (theirs[0], theirs[2]) != (mine[0], mine[2]):
            continue
        if len(theirs[1]) != len(mine[1]) or theirs[1][0] != mine[1][0]:
            continue
        if (theirs[1], theirs[3]) <= (mine[1], mine[3]):
            continue
        if best is None or (theirs[1], theirs[3]) > (best[0], best[1]):
            best = (theirs[1], theirs[3], other)
    return best[2] if best else None


def newest_version(tag: str, tags: list[str]) -> str | None:
    """The newest version there is of an image, if it is newer than ``tag``: with the same "v"
    and the same suffix but for its numbers, in any line, such as 2026.12.1 for 2026.11, or
    17.2-alpine for 16-alpine. None for a tag such as latest, which is no version."""
    mine = _line(tag)
    if mine is None:
        return None
    best: tuple[list[int], list[int], str] | None = None
    for other in tags:
        theirs = _line(other)
        if theirs is None or (theirs[0], theirs[2]) != (mine[0], mine[2]):
            continue
        if (theirs[1], theirs[3]) <= (mine[1], mine[3]):
            continue
        if best is None or (theirs[1], theirs[3]) > (best[0], best[1]):
            best = (theirs[1], theirs[3], other)
    return best[2] if best else None


async def tags(open_web_api: Callable[..., Any], image: str) -> list[str]:
    """The tags, newest first, at most MAX_TAGS. Raises ConnectionError if the registry cannot
    be asked, and ValueError if it has no such image."""
    registry, path = where(image)
    try:
        if registry == "docker.io":
            found = await _docker_hub(open_web_api, path)
        elif registry == "ghcr.io":
            found = await _ghcr(open_web_api, path)
        elif registry == "quay.io":
            found = await _quay(open_web_api, path)
        else:
            return []
    except CertificateError as exc:
        raise ConnectionError(str(exc)) from exc
    return newest_first(list(dict.fromkeys(found)))[:MAX_TAGS]


async def _docker_hub(open_web_api: Callable[..., Any], path: str) -> list[str]:
    async with open_web_api("hub.docker.com") as api:
        r = await api.request(
            "GET",
            f"/v2/repositories/{path}/tags",
            params={"page_size": 100, "ordering": "last_updated"},
        )
    if r.status == 404:
        raise ValueError("Docker Hub has no such image.")
    if not r.ok:
        raise ConnectionError(f"Docker Hub answered {r.status}.")
    results = r.json().get("results") or []
    return [str(x["name"]) for x in results if isinstance(x, dict) and x.get("name")]


async def _ghcr(open_web_api: Callable[..., Any], path: str) -> list[str]:
    async with open_web_api("ghcr.io") as api:
        t = await api.request(
            "GET", "/token", params={"scope": f"repository:{path}:pull", "service": "ghcr.io"}
        )
        if not t.ok:
            raise ValueError("GitHub has no such public image.")
        token = str(t.json().get("token", ""))
    async with open_web_api("ghcr.io", headers={"Authorization": f"Bearer {token}"}) as api:
        r = await api.request("GET", f"/v2/{path}/tags/list", params={"n": 1000})
    if not r.ok:
        raise ValueError("GitHub has no such public image.")
    return [str(x) for x in r.json().get("tags") or []]


async def _quay(open_web_api: Callable[..., Any], path: str) -> list[str]:
    async with open_web_api("quay.io") as api:
        r = await api.request(
            "GET",
            f"/api/v1/repository/{path}/tag/",
            params={"limit": 100, "onlyActiveTags": "true"},
        )
    if not r.ok:
        raise ValueError("Quay has no such public image.")
    return [str(x["name"]) for x in r.json().get("tags") or [] if isinstance(x, dict)]
