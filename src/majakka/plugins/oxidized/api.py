"""The API of Oxidized (oxidized-web), from the host that it runs on.

It has no sign-in and no HTTPS, so by default it only answers on that host. Majakka therefore
asks it there, with curl over SSH, and nobody has to open it to the network. Works with the versions
since 0.13, which differ in some places.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterable
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel

_STATUS = "@@status "
_CURL = "curl -sSg --noproxy '*'"
_TIME = re.compile(
    r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:\.\d+)? ?(UTC|Z|[+-]\d\d:?\d\d)?", re.ASCII
)
_IN_VERSION = re.compile(r'"(?:date|time)":"([^"]{19,40})"')


class ApiError(RuntimeError):
    """The message is for the user."""


class Stats(BaseModel):
    """Since Oxidized started: it does not keep them."""

    runs: int = 0
    failures: int = 0
    average: float | None = None  # seconds
    last_success: datetime | None = None
    last_failure: datetime | None = None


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
def get_command(url: str, path: str, seconds: int = 30) -> str:
    return (
        "command -v curl >/dev/null || exit 127; "
        f"{_CURL} -m {seconds} -w '\\n{_STATUS}%{{http_code}}' {shlex.quote(url + path)}"
    )


def answer(exit_status: int, stdout: str, stderr: str) -> str:
    """The body. Raises ApiError."""
    if exit_status == 127:
        raise ApiError(
            "The host has no curl. Install it: Majakka asks the API of Oxidized with it."
        )
    if exit_status == 28:
        raise ApiError("The API of Oxidized did not answer in time.")
    if exit_status != 0:
        said = " ".join(stderr.split())[:200]
        raise ApiError(
            f"The API of Oxidized does not answer on its host: {said or f'curl {exit_status}'}. "
            "Is oxidized-web on? Its address can be set in the settings of the plugin."
        )
    body, _, status = stdout.rpartition(f"\n{_STATUS}")
    if status.strip() != "200":
        said = " ".join(body.split())[:200] if len(body) < 1000 and "<" not in body else ""
        raise ApiError(f"Oxidized answered {status.strip()}{f': {said}' if said else ''}.")
    return body


def data(body: str) -> Any:
    try:
        return json.loads(body)
    except ValueError as exc:
        raise ApiError("What answers there is not the API of Oxidized.") from exc


def node_path(full_name: str) -> str:
    """Such as "group/name", for an address. A group can have a / in it."""
    return quote(full_name, safe="/")


def next_command(url: str, nodes: Iterable[str]) -> str:
    """Put nodes at the head of the queue. Prints the number of each that was not accepted."""
    asked = "".join(
        f"ask {i} {shlex.quote(f'{url}/node/next/{node_path(n)}.json')}; "
        for i, n in enumerate(nodes)
    )
    return (
        "command -v curl >/dev/null || exit 127; "
        f'ask() {{ {_CURL} -f -o /dev/null -m 20 "$2" 2>/dev/null || echo "@@not $1"; }}; {asked}'
    )


def versions_command(url: str, nodes: Iterable[str]) -> str:
    """Of each node, how many versions there are, and the start and end of the list, which is newest
    first and can be long."""
    asked = "".join(
        f"ask {i} {shlex.quote(f'{url}/node/version.json?node_full={quote(n, safe="")}')}; "
        for i, n in enumerate(nodes)
    )
    return (
        "export LC_ALL=C; tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT; ask() { "
        f'{_CURL} -f -m 60 -o "$tmp" "$2" 2>/dev/null || return 0; '
        'echo; echo "@@node $1 $(grep -o \'"oid":\' "$tmp" | wc -l)"; '
        'head -c 1500 "$tmp"; echo; tail -c 1500 "$tmp"; : > "$tmp"; }; '
        f"{asked}echo"
    )


def parse_versions(text: str) -> dict[int, Versions]:
    """By the number of the node. Those without an answer are left out."""
    found = {}
    for part in text.split("\n@@node ")[1:]:
        head, _, body = part.partition("\n")
        number, _, count = head.partition(" ")
        times = [t for t in map(a_time, _IN_VERSION.findall(body)) if t]
        if number.isdecimal() and count.strip().isdecimal():
            found[int(number)] = Versions(
                count=int(count),
                first=min(times, default=None),
                newest=max(times, default=None),
            )
    return found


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
