"""What is in the documentation website, for the search. Majakka reads its pages when someone first
searches, and again after a day, and searches in them itself: what a user looks for is never sent
there. Pages below /docs are found by their links, so new ones need nothing here."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

from majakka.log import get_logger

log = get_logger(__name__)

SITE = "https://majakka.dev"
START = f"{SITE}/docs"
MAX_AGE = 24 * 3600.0
RETRY = 600.0  # after a failure
TIMEOUT = 8  # for each page
MAX_PAGES = 200
MAX_SIZE = 2_000_000  # bytes of a page
_AT_ONCE = 6
_HEADINGS = {"h1", "h2", "h3"}
_SKIP = {"script", "style", "nav", "header", "footer", "template"}
_BLOCKS = {"p", "li", "div", "pre", "td", "th", "tr", "br", "dt", "dd", "section"}


@dataclass(frozen=True)
class DocEntry:
    title: str
    href: str
    page: str = ""  # the title of the page, for a part of it
    text: str = ""


class _Page(HTMLParser):
    """Its headings with the text below each, and its links."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[tuple[str, list[str], list[str]]] = []  # id, heading, text
        self.links: list[tuple[str, str]] = []
        self._skip = 0
        self._heading = ""
        self._link: tuple[str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag == "a":  # also in the navigation: it can be the only way to a page
            self._link = (given.get("href") or "", [])
        if tag in _SKIP:
            self._skip += 1
        elif self._skip:
            return
        elif tag in _HEADINGS:
            self._heading = tag
            self.parts.append((given.get("id") or "", [], []))
        elif tag in _BLOCKS and self.parts:
            self.parts[-1][2].append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._link:
            href, words = self._link
            if not self._skip or _is_doc(urljoin(START, href)):
                self.links.append((href, " ".join("".join(words).split())))
            self._link = None
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == self._heading:
            self._heading = ""

    def handle_data(self, data: str) -> None:
        if self._link:
            self._link[1].append(data)
        if self.parts and not self._skip:
            _, heading, text = self.parts[-1]
            (heading if self._heading else text).append(data)


def _is_doc(address: str) -> bool:
    return address == START or address.startswith(f"{START}/")


def _clean(words: list[str]) -> str:
    return " ".join("".join(words).split())


def read_page(address: str, text: str) -> tuple[list[DocEntry], list[str]]:
    """What can be found in a page, and the other pages of the documentation that it links to."""
    page = _Page()
    page.feed(text)
    page.close()
    entries: list[DocEntry] = []
    title = ""
    for id_, heading, body in page.parts:
        name = _clean(heading)
        if not name:
            continue
        href = f"{address}#{id_}" if id_ and title else address
        entries.append(DocEntry(name[:200], href, title, _clean(body)))
        title = title or name
    more = []
    for href, name in page.links:
        whole = urldefrag(urljoin(f"{address}/" if address == SITE else address, href))[0]
        whole = whole.rstrip("/")
        if _is_doc(whole):
            if not re.search(r"\.(?!html?$)\w{1,5}$", urlsplit(whole).path):  # no pictures
                more.append(whole)
        elif name and urlsplit(whole).scheme == "https":  # such as a guide in the repository
            entries.append(DocEntry(name[:200], urljoin(address, href), title))
    return entries, list(dict.fromkeys(more))


async def fetch(address: str) -> str:
    """Raises httpx.HTTPError or ValueError."""
    async with (
        httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as http,
        http.stream("GET", address) as answer,
    ):
        answer.raise_for_status()
        if not str(answer.url).startswith(f"{SITE}/"):
            raise ValueError("it leads to another site")
        body = b""
        async for part in answer.aiter_bytes():
            body += part
            if len(body) > MAX_SIZE:
                raise ValueError("the page is too large")
        return body.decode("utf-8", "replace")


class DocSite:
    def __init__(self, get: Callable[[str], Awaitable[str]] | None = None) -> None:
        self._get = get
        self._entries: list[DocEntry] = []
        self._next = 0.0  # when to read it again, by the monotonic clock
        self._lock = asyncio.Lock()
        self.failed = False  # the last time, so that what is there may be old or nothing

    async def entries(self) -> list[DocEntry]:
        async with self._lock:
            if not self._next or time.monotonic() >= self._next:
                await self._read()
            return self._entries

    async def _read(self) -> None:
        get = self._get or fetch
        few = asyncio.Semaphore(_AT_ONCE)

        async def one(address: str) -> tuple[list[DocEntry], list[str]] | None:
            try:
                async with few:
                    return read_page(address, await get(address))
            except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
                log.warning("doc_site.not_read", page=address, error=type(exc).__name__)
                return None

        found: dict[str, DocEntry] = {}
        seen, level = {START}, [START]
        self.failed = False
        while level:
            pages = await asyncio.gather(*map(one, level))
            if level == [START] and pages[0] is None:
                self.failed = True
                self._next = time.monotonic() + RETRY
                return  # what was read before stays
            level = []
            for page in filter(None, pages):
                for entry in page[0]:
                    found.setdefault(entry.href, entry)
                for address in page[1]:
                    if address not in seen and len(seen) < MAX_PAGES:
                        seen.add(address)
                        level.append(address)
        self._entries = list(found.values())
        self._next = time.monotonic() + MAX_AGE
