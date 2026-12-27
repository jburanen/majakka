"""The API of Oxidized (oxidized-web), at the address in the settings of the plugin.

It has no sign-in, and HTTPS only behind a proxy. Works with the versions since 0.13, which differ
in some places.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urlsplit

from pydantic import BaseModel

_TIME = re.compile(
    r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:\.\d+)? ?(UTC|Z|[+-]\d\d:?\d\d)?", re.ASCII
)


class ApiError(RuntimeError):
    """The message is for the user."""


class Stats(BaseModel):
    """Since Oxidized started: it does not keep them."""

    runs: int = 0
    failures: int = 0
    average: float | None = None  # seconds
    last_success: datetime | None = None
    last_failure: datetime | None = None


class Version(BaseModel):
    """One that Oxidized keeps of the configuration of a node."""

    oid: str  # of the commit
    at: datetime | None = None
    author: str = ""
    message: str = ""


class Versions(BaseModel):
    count: int
    first: datetime | None = None
    newest: datetime | None = None


def a_time(value: Any) -> datetime | None:
    """As Ruby writes it: "2026-12-27 17:31:50 UTC" or "... +0200", or as ISO 8601."""
    found = _TIME.fullmatch(value.strip()) if isinstance(value, str) else None
    if not found:
        return None
    day, clock, zone = found.groups()
    zone = "+00:00" if zone in (None, "UTC", "Z") else zone
    try:
        return datetime.fromisoformat(f"{day}T{clock}{zone}").astimezone(UTC)
    except (ValueError, OverflowError):
        return None


# ------------------------------------------------------------------ asking
class Address(BaseModel):
    host: str
    port: int
    prefix: str = ""  # of the paths, such as "/oxidized"
    tls: bool = False


def parse_url(url: str) -> Address:
    """Raises ApiError."""
    try:
        found = urlsplit(url.strip())
        port = found.port
    except ValueError as exc:
        raise ApiError("The address of the API is not valid.") from exc
    if found.scheme not in ("http", "https") or not found.hostname:
        raise ApiError("The address of the API starts with http:// or https://.")
    if found.username or found.password or found.query or found.fragment:
        raise ApiError("The address of the API is only a name, a port and a path.")
    if not re.fullmatch(r"[\w./-]*", found.path, re.ASCII):
        raise ApiError("The path in the address of the API is not valid.")
    tls = found.scheme == "https"
    prefix = found.path.rstrip("/")
    return Address(host=found.hostname, port=port or (443 if tls else 80), prefix=prefix, tls=tls)


class Api:
    def __init__(self, http: Any, prefix: str) -> None:
        self._http, self._prefix = http, prefix

    async def _ask(self, path: str, seconds: int, **params: str) -> Any:
        try:
            return await self._http.request(
                "GET", self._prefix + path, params=params or None, timeout=seconds
            )
        except ConnectionError as exc:
            raise ApiError(
                f"{exc} Is oxidized-web on, and does it accept connections from Majakka?"
            ) from exc

    async def text(self, path: str, seconds: int = 30, **params: str) -> str:
        """Raises ApiError."""
        r = await self._ask(path, seconds, **params)
        if r.status != 200:
            short = len(r.text) < 1000 and "<" not in r.text
            said = " ".join(r.text.split())[:200] if short else ""
            hint = ""
            if r.status == 404 and path == "/nodes.json":
                hint = " Is the address of the API complete? If the pages of Oxidized have a path "
                hint += "in front, such as /prefix/nodes, it ends with that: /prefix."
            raise ApiError(f"Oxidized answered {r.status}{f': {said}' if said else ''}.{hint}")
        return str(r.text)

    async def data(self, path: str, seconds: int = 30, **params: str) -> Any:
        try:
            return json.loads(await self.text(path, seconds, **params))
        except ValueError as exc:
            raise ApiError("What answers there is not the API of Oxidized.") from exc

    async def back_up(self, full_name: str) -> bool:
        """Put the node at the head of the queue. Whether Oxidized accepted it."""
        # A group can have a / in it.
        r = await self._ask(f"/node/next/{quote(full_name, safe='/')}.json", 20)
        return bool(r.ok)

    async def versions(self, full_name: str) -> Versions | None:
        """How many there are, and when the first and the newest are from. None if unknown."""
        try:
            own = await self.version_list(full_name, 60)
        except ApiError:
            return None
        times = [v.at for v in own if v.at]
        return Versions(
            count=len(own), first=min(times, default=None), newest=max(times, default=None)
        )

    async def version_list(self, full_name: str, seconds: int) -> list[Version]:
        """Newest first. None for an output without versions, such as file. Raises ApiError."""
        found = await self.data("/node/version.json", seconds, node_full=full_name)
        if not isinstance(found, list):
            raise ApiError("Oxidized did not answer with a list of versions.")
        out = []
        for v in found:
            if not isinstance(v, dict):
                continue
            author = v.get("author")
            out.append(
                Version(
                    oid=str(v.get("oid") or ""),
                    at=a_time(v.get("date")) or a_time(v.get("time")),
                    author=str(author.get("name") or "") if isinstance(author, dict) else "",
                    message=str(v.get("message") or "").strip(),
                )
            )
        return out

    async def configuration(self, name: str, group: str, oid: str, seconds: int) -> str:
        """As it was in that version. Raises ApiError."""
        found = await self.data("/node/version/view.json", seconds, node=name, group=group, oid=oid)
        text = _joined(found)
        if text.strip() == "version not found":  # older versions say so with the status 200
            raise ApiError("Oxidized does not have this version.")
        return _plain(text)

    async def last_configuration(self, full_name: str, seconds: int) -> str:
        """The one it has now, also without versions. Raises ApiError."""
        path = f"/node/fetch/{quote(full_name, safe='/')}.json"
        return _joined(await self.data(path, seconds))


def _joined(found: Any) -> str:
    """A text comes as a list of its lines."""
    if not isinstance(found, list) or not all(isinstance(x, str) for x in found):
        raise ApiError("Oxidized did not answer with a configuration.")
    return "".join(found)


_ENTITIES = {"&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'", "&apos;": "'", "&amp;": "&"}


def _plain(text: str) -> str:
    """Older versions write it as for a page, with entities, also in JSON. Then no sign is left
    that has one."""
    if re.search(r'[<>"]|&(?!#?\w+;)', text):
        return text
    return re.sub("|".join(_ENTITIES), lambda m: _ENTITIES[m[0]], text)


# ------------------------------------------------------------------ statistics
def parse_stats(found: Any) -> dict[str, Stats] | None:
    """/nodes/stats.json, by the full name. None from versions up to 0.19: they have no numbers
    there, but only on their page."""
    if not isinstance(found, dict):
        return None
    if found and not all(isinstance(v, dict) for v in found.values()):
        return None
    out = {}
    for name, own in found.items():
        counter = {k: v for k, v in (own.get("counter") or {}).items() if isinstance(v, int)}
        history = {k: v for k, v in (own.get("history") or {}).items() if isinstance(v, list)}
        good = [r for r in history.get("success", []) if isinstance(r, dict)]
        bad = [r for k, v in history.items() if k != "success" for r in v if isinstance(r, dict)]
        times = [r["time"] for r in good + bad if isinstance(r.get("time"), int | float)]
        out[str(name)] = Stats(
            runs=sum(counter.values()),
            failures=sum(v for k, v in counter.items() if k != "success"),
            average=sum(times) / len(times) if times else None,
            last_success=max(filter(None, (a_time(r.get("end")) for r in good)), default=None),
            last_failure=max(filter(None, (a_time(r.get("end")) for r in bad)), default=None),
        )
    return out


class _Table(HTMLParser):
    """The text of the cells of a page with one table."""

    def __init__(self) -> None:
        super().__init__()
        self.titles: list[str] = []
        self.rows: list[list[str]] = []
        self._cell = ""

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "tr":
            self.rows.append([])
        elif tag == "th":
            self._cell = tag
            self.titles.append("")
        elif tag == "td" and self.rows:
            self._cell = tag
            self.rows[-1].append("")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("th", "td", "tr"):
            self._cell = ""

    def handle_data(self, data: str) -> None:
        if self._cell == "th":
            self.titles[-1] += data
        elif self._cell == "td":
            self.rows[-1][-1] += data


def parse_stats_page(page: str) -> dict[str, Stats]:
    """/nodes/stats, whose columns have had the same titles since 0.13."""
    table = _Table()
    table.feed(page)
    titles = [" ".join(t.split()) for t in table.titles]
    out = {}
    for row in table.rows:
        if len(row) != len(titles):
            continue
        cells = dict(zip(titles, (" ".join(c.split()) for c in row), strict=True))
        runs, failures = cells.get("Total Runs", ""), cells.get("Total Failures", "")
        if not cells.get("Name") or not runs.isdecimal() or not failures.isdecimal():
            continue
        average = re.match(r"\d+(\.\d+)?", cells.get("Average Run Time", ""))
        out[cells["Name"]] = Stats(
            runs=int(runs),
            failures=int(failures),
            average=float(average[0]) if average and int(runs) else None,
            last_success=a_time(cells.get("Last Update")),  # it is that of the last success
            last_failure=a_time(cells.get("Last Failure")),
        )
    return out
