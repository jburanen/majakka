"""The tags of an image, from its public registry, so that users can choose a version, and the
digest that a tag has there now, to see if a tag such as latest has moved on to another image.

Tags: Docker Hub, GitHub (ghcr.io, also lscr.io, which serves the same images) and Quay. Others,
such as a registry in the lab, have no list: users type the tag. Digests: any public registry,
with the API that Docker uses, by a HEAD request, so that nothing is downloaded, and Docker Hub
does not count it as a pull. Versions: what the image says itself, for which its manifest is read;
Docker Hub can count that as a pull, so it is only done for images that are about to change. Only
public images: nothing is sent but the name of the image.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urljoin, urlsplit

from majakka.core.plugins import CertificateError

from .compose import split_image

MAX_TAGS = 40  # offered in the list
_NUMBERS = re.compile(r"\d+")
_VERSION = re.compile(r"^v?\d")
# What a tag can point to: a list of images, one for each platform, or a single image. With the
# lists first, the digest is the one that Docker keeps when it pulls the tag.
MANIFESTS = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
    )
)
_CHALLENGE = re.compile(r'(\w+)="([^"]*)"')
_REDIRECTS = (301, 302, 303, 307, 308)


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


def ref(image: str) -> str | None:
    """The image as its registry knows it, with its tag, such as docker.io/library/nginx:latest.
    None for one that is pinned to a digest, which never moves on."""
    _repo, tag, digest = split_image(image)
    if digest and not tag:
        return None
    registry, path = where(image)
    return f"{registry}/{path}:{tag or 'latest'}"


def same_image(image: str, repo_digests: Iterable[str], remote: str) -> bool | None:
    """Whether the registry's digest ``remote`` is that of the image on the host, from its
    RepoDigests, such as nginx@sha256:.... None if none of those is of this image's
    repository, as for one that was built on the host."""
    mine = where(image)
    local = {
        digest
        for entry in repo_digests
        for repo, _, digest in [entry.rpartition("@")]
        if repo and where(repo) == mine
    }
    return remote in local if local else None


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


async def digest(open_web_api: Callable[..., Any], image: str) -> str:
    """The digest that the tag of the image has in its registry now, such as sha256:.... Raises
    ConnectionError if the registry cannot be asked, and ValueError if it has no such public
    image, or it is pinned to a digest, or its registry is only for local networks. Follows up
    to two redirects, as to the mirror of registry.k8s.io near you, without the token."""
    key = ref(image)
    if key is None:
        raise ValueError("It is pinned to a digest.")
    registry, path = where(image)
    tag = key.rpartition(":")[2]
    url = f"{_server(registry)}/v2/{path}/manifests/{tag}"
    try:
        for _ in range(3):
            r = await _manifest(open_web_api, url)
            if r.status not in _REDIRECTS:
                break
            url = urljoin(url, str(r.headers.get("location", "")))
            if urlsplit(url).scheme != "https":
                raise ValueError(f"{registry} sends elsewhere than to HTTPS.")
    except CertificateError as exc:
        raise ConnectionError(str(exc)) from exc
    if r.status in (401, 403, 404):
        raise ValueError(f"{registry} has no such public image.")
    if not r.ok:
        raise ConnectionError(f"{registry} answered {r.status}.")
    found = str(r.headers.get("docker-content-digest", ""))
    if not found.startswith("sha256:"):
        raise ValueError(f"{registry} gives no digest.")
    return found


def _server(registry: str) -> str:
    name, _, port = registry.partition(":")
    return f"https://{'registry-1.docker.io' if registry == 'docker.io' else name}:{port or 443}"


VERSION = "org.opencontainers.image.version"
_BASE = "org.opencontainers.image.ref.name"


def version_in(labels: Any, image: str) -> str:
    """The version that the labels or annotations of an image say, or "". Not that of the Ubuntu
    it is built on, whose labels it has too if it sets none of its own."""
    if not isinstance(labels, dict):
        return ""
    found = str(labels.get(VERSION) or "").strip()
    if not re.fullmatch(r"[\w.+~:-]{1,60}", found) or not re.search(r"\d", found):
        return ""  # none, or such as "main"
    of_ubuntu = labels.get(_BASE) == "ubuntu" and re.fullmatch(r"\d\d\.\d\d", found)
    return "" if of_ubuntu and where(image)[1] != "library/ubuntu" else found


async def version(open_web_api: Callable[..., Any], image: str, digest: str) -> str:
    """The version that the image with this digest says it has, or "" if it says none: in the list
    of its images for each platform, as official images do, or else in its labels. Raises
    ConnectionError or ValueError if the registry does not answer that."""
    registry, path = where(image)
    base = f"{_server(registry)}/v2/{path}"
    auth: dict[str, str] = {}
    try:
        manifest = await _json(open_web_api, f"{base}/manifests/{digest}", auth)
        if entries := manifest.get("manifests"):
            # Those of all platforms are of one version. Not the attestations, of no platform.
            linux = [
                e
                for e in entries
                if isinstance(e, dict) and (e.get("platform") or {}).get("os") == "linux"
            ]
            linux.sort(key=lambda e: e["platform"].get("architecture") != "amd64")
            if not linux:
                return ""
            for notes in (linux[0].get("annotations"), manifest.get("annotations")):
                if found := version_in(notes, image):
                    return found
            manifest = await _json(open_web_api, f"{base}/manifests/{linux[0]['digest']}", auth)
        if found := version_in(manifest.get("annotations"), image):
            return found
        config = await _json(open_web_api, f"{base}/blobs/{manifest['config']['digest']}", auth)
        return version_in((config.get("config") or {}).get("Labels"), image)
    except CertificateError as exc:
        raise ConnectionError(str(exc)) from exc
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError(f"{registry} gave an answer that cannot be read.") from exc


async def _json(open_web_api: Callable[..., Any], url: str, auth: dict[str, str]) -> dict[str, Any]:
    """``auth``: the header with the anonymous token, once the registry wanted one. It is only for
    the registry itself, and not for where it sends on to, such as the storage of its blobs."""
    home = urlsplit(url).netloc
    for _ in range(5):
        at = urlsplit(url)
        if at.scheme != "https" or not at.hostname:
            raise ValueError("The registry sends elsewhere than to HTTPS.")
        headers = {"Accept": f"{MANIFESTS}, */*"} | (auth if at.netloc == home else {})
        async with open_web_api(at.hostname, port=at.port or 443, headers=headers) as api:
            r = await api.request("GET", f"{at.path}?{at.query}" if at.query else at.path)
        if r.status == 401 and at.netloc == home and not auth:
            token = await _token(open_web_api, str(r.headers.get("www-authenticate", "")))
            auth["Authorization"] = f"Bearer {token}"
        elif r.status in _REDIRECTS:
            url = urljoin(url, str(r.headers.get("location", "")))
        elif not r.ok:
            raise ValueError(f"The registry answered {r.status}.")
        else:
            found = r.json()
            if not isinstance(found, dict):
                raise ValueError("The registry gave an answer that cannot be read.")
            return found
    raise ValueError("The registry sends on too often.")


async def _manifest(open_web_api: Callable[..., Any], url: str) -> Any:
    """A HEAD request for a manifest, with an anonymous token if the registry wants one."""
    at = urlsplit(url)
    if not at.hostname:
        raise ValueError("No address to ask.")
    path = f"{at.path}?{at.query}" if at.query else at.path
    headers = {"Accept": MANIFESTS}
    for _ in range(2):
        async with open_web_api(at.hostname, port=at.port or 443, headers=headers) as api:
            r = await api.request("HEAD", path)
        if r.status != 401 or "Authorization" in headers:
            return r
        token = await _token(open_web_api, str(r.headers.get("www-authenticate", "")))
        headers = {**headers, "Authorization": f"Bearer {token}"}
    return r


async def _token(open_web_api: Callable[..., Any], challenge: str) -> str:
    """An anonymous token for pulling, from where the registry's answer says: "Bearer
    realm=..., service=..., scope=...". Raises ValueError if there is none."""
    kind, _, rest = challenge.partition(" ")
    asked = dict(_CHALLENGE.findall(rest))
    realm = urlsplit(asked.get("realm", ""))
    if kind.lower() != "bearer" or realm.scheme != "https" or not realm.hostname:
        raise ValueError("The registry asks for a login.")
    params = {k: asked[k] for k in ("service", "scope") if k in asked}
    async with open_web_api(realm.hostname, port=realm.port or 443) as api:
        t = await api.request("GET", realm.path or "/", params=params)
    if not t.ok:
        raise ValueError("The registry gives no token for this image.")
    body = t.json()
    token = str(body.get("token") or body.get("access_token") or "")
    if not token:
        raise ValueError("The registry gives no token for this image.")
    return token
