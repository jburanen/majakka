"""Downloads public repositories from GitHub, to import plugins. Only from GitHub's own servers."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

import httpx

API = "https://api.github.com"
DOWNLOADS = "https://codeload.github.com"
HOSTS = {"api.github.com", "codeload.github.com"}
TIMEOUT = 30
MAX_REF_PARTS = 6  # of the name of a branch, as in "feat/a/b"
_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_PART = re.compile(r"[^\x00-\x1f\x7f\\?#:*\[~^]{1,200}")
EXAMPLE = "https://github.com/example/my-plugin"


class GitHubError(ValueError):
    """For the user."""


@dataclass(frozen=True)
class GitHubLink:
    owner: str
    repo: str
    # What follows /tree/: a branch, tag or commit, and maybe a folder. Only GitHub knows where the
    # one ends and the other starts. Empty: the default branch.
    rest: tuple[str, ...] = ()
    whole: bool = False  # all of ``rest`` is the tag or commit

    @property
    def name(self) -> str:
        return f"{self.owner}/{self.repo}"


@dataclass(frozen=True)
class Download:
    data: bytes  # a .tar.gz with one folder, which has the repository in it
    commit: str
    ref: str  # the branch, tag or commit of the link, or "" for the default branch
    folder: str  # in the repository, or ""


@dataclass(frozen=True)
class Newest:
    ref: str  # the branch or release, or "" for the default branch
    commit: str


def parse_link(link: str) -> GitHubLink:
    """Raises GitHubError."""
    link = link.strip()
    if "://" not in link:
        link = f"https://{link}"
    wrong = GitHubError(f"This is not a link to a repository on GitHub, such as {EXAMPLE}")
    try:
        url = urlsplit(link)
        port = url.port
    except ValueError:
        raise wrong from None
    if (
        url.scheme != "https"
        or url.hostname not in ("github.com", "www.github.com")
        or port
        or url.username is not None
    ):
        raise wrong
    parts = [p for p in unquote(url.path).split("/") if p]
    if len(parts) < 2:
        raise wrong
    owner, repo, *more = parts
    repo = repo.removesuffix(".git")
    if not _OWNER.fullmatch(owner) or not _REPO.fullmatch(repo) or not repo.strip("."):
        raise wrong
    if any(not _PART.fullmatch(p) or p in (".", "..") for p in more):
        raise wrong
    match more:
        case []:
            return GitHubLink(owner, repo)
        case ["tree", _, *_]:
            return GitHubLink(owner, repo, tuple(more[1:]))
        case ["commit", _]:
            return GitHubLink(owner, repo, (more[1],), whole=True)
        case ["releases", "tag", _, *_]:
            return GitHubLink(owner, repo, tuple(more[2:]), whole=True)
    raise GitHubError(
        "Link to the repository itself, or to a branch, tag, commit, release or folder in it."
    )


async def _only_github(request: httpx.Request) -> None:
    """Also for redirects, such as after a repository was renamed."""
    if request.url.scheme != "https" or request.url.host not in HOSTS:
        raise GitHubError("GitHub sent Majakka to another site. Nothing was downloaded.")


def _refused(status: int) -> GitHubError:
    if status in (403, 429):
        return GitHubError(
            "GitHub answers no more requests for now: without an account it allows 60 an hour. "
            "Try again later, or download the plugin and upload it as a file."
        )
    return GitHubError(f"GitHub answered with an error ({status}). Try again later.")


def _tag(release: httpx.Response) -> str:
    try:
        tag = release.json()["tag_name"]
    except (ValueError, KeyError, TypeError):
        tag = None
    if not isinstance(tag, str) or not all(
        _PART.fullmatch(p) and p not in (".", "..") for p in tag.split("/")
    ):
        raise GitHubError("GitHub gave an answer that Majakka does not understand.")
    return tag


class GitHub:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport  # for tests

    @asynccontextmanager
    async def _http(self) -> AsyncIterator[httpx.AsyncClient]:
        try:
            async with httpx.AsyncClient(
                timeout=TIMEOUT,
                follow_redirects=True,
                transport=self._transport,
                event_hooks={"request": [_only_github]},
            ) as http:
                yield http
        except httpx.HTTPError as exc:
            raise GitHubError(f"Majakka cannot reach GitHub ({type(exc).__name__}).") from None

    async def newest(self, link: GitHubLink, ref: str, commit: str) -> Newest | None:
        """What there is now for something that was downloaded before, from this ``ref`` and
        ``commit``: the last commit of the same branch, or the latest release if it was a tag.
        None: it was one commit, or a tag in a repository without releases, which stay as they
        are. Raises GitHubError."""
        if len(ref) >= 7 and commit.startswith(ref.lower()):
            return None
        repo = f"{API}/repos/{link.owner}/{link.repo}"
        async with self._http() as http:
            if ref:
                branch = await http.get(f"{repo}/git/ref/heads/{quote(ref)}")
                if branch.status_code == 404:
                    latest = await http.get(f"{repo}/releases/latest")
                    if latest.status_code == 404:
                        return None
                    if latest.status_code != 200:
                        raise _refused(latest.status_code)
                    ref = _tag(latest)
                elif branch.status_code != 200:
                    raise _refused(branch.status_code)
            rest = tuple(ref.split("/")) if ref else ()
            found, _ = await self._commit(
                http, GitHubLink(link.owner, link.repo, rest, whole=bool(rest))
            )
        return Newest(ref, found)

    async def at(self, link: GitHubLink, commit: str, limit: int) -> bytes:
        """The archive of one commit, as in Download.data. Raises GitHubError."""
        async with self._http() as http:
            return await self._archive(http, link, commit, limit)

    async def download(self, link: GitHubLink, limit: int) -> Download:
        """Raises GitHubError. ``limit``: bytes."""
        async with self._http() as http:
            commit, used = await self._commit(http, link)
            data = await self._archive(http, link, commit, limit)
        return Download(data, commit, "/".join(link.rest[:used]), "/".join(link.rest[used:]))

    async def _commit(self, http: httpx.AsyncClient, link: GitHubLink) -> tuple[str, int]:
        """The commit, and how many parts of the link are the name of the branch or tag."""
        repo = f"{API}/repos/{link.owner}/{link.repo}"
        most = len(link.rest)
        if not link.rest:
            tries = [0]
        elif link.whole:
            tries = [most]
        else:  # a branch "a" cannot be there next to a branch "a/b", so the first one is right
            tries = list(range(1, min(most, MAX_REF_PARTS) + 1))
        for used in tries:
            ref = "/".join(link.rest[:used]) or "HEAD"
            answer = await http.get(
                f"{repo}/commits/{quote(ref)}", headers={"Accept": "application/vnd.github.sha"}
            )
            if answer.status_code == 200:
                commit = answer.text.strip()
                if not _COMMIT.fullmatch(commit):
                    raise GitHubError("GitHub gave an answer that Majakka does not understand.")
                return commit, used
            if answer.status_code == 409:
                raise GitHubError(f"The repository {link.name} is empty.")
            if answer.status_code not in (404, 422):
                raise _refused(answer.status_code)
        if link.rest and (await http.get(repo)).status_code == 200:
            raise GitHubError(
                f"The repository {link.name} has no branch, tag or commit "
                f"{'/'.join(link.rest[: tries[-1]])!r}."
            )
        raise GitHubError(
            f"There is no public repository {link.name} on GitHub. If it is private, download the "
            "plugin and upload it as a file."
        )

    async def _archive(
        self, http: httpx.AsyncClient, link: GitHubLink, commit: str, limit: int
    ) -> bytes:
        address = f"{DOWNLOADS}/{link.owner}/{link.repo}/tar.gz/{commit}"
        # The archive is compressed itself: read it as it is.
        plain = {"Accept-Encoding": "identity"}
        async with http.stream("GET", address, headers=plain) as answer:
            if answer.status_code != 200:
                raise _refused(answer.status_code)
            data = bytearray()
            async for part in answer.aiter_raw():
                data += part
                if len(data) > limit:
                    raise GitHubError(
                        f"The repository is larger than {limit // 1_000_000} MB. Upload only the "
                        "folder of the plugin, as a file."
                    )
            return bytes(data)
