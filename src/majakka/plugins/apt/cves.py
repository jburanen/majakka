"""Which CVEs an update resolves, and how severe they are.

The changelog of the new version says which ones it fixes. The host gets it with apt, so no other
service learns what is installed where. The scores come from cve.org, or from the NVD if it has
none there. Those only get the numbers of the CVEs.

The Windows Update plugin has a copy of the part that looks up the scores, on purpose: plugins
share no code, as each can be disabled, but the core plugins work the same way. Change both
together.
"""

from __future__ import annotations

import asyncio
import re
import shlex
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from pydantic import BaseModel

from majakka.core.models import Connection, Host, PendingUpdate
from majakka.core.plugins import PluginContext

from .state import LOCALE, HostState

PREFIX = "cve:"  # of the keys in the cache. The others are ids of hosts, which have no colon
FIXES, SCORES = f"{PREFIX}fixes", f"{PREFIX}scores"
BATCH = 10  # changelogs in one command
AGAIN = timedelta(days=1)  # until a changelog or score that was not there is asked for again
OLD = timedelta(days=14)  # a score can change
AT_ONCE = 4  # requests to cve.org
NVD_PAUSE = 6.5  # seconds: it takes 5 requests in 30 seconds
PAUSE = 3600  # seconds to wait if a service does not answer
CVE = re.compile(r"CVE-\d{4}-\d{4,}")
CVE_ORG, NVD = "cveawg.mitre.org", "services.nvd.nist.gov"


class Change(NamedTuple):
    """An update of a source package: all packages made from it have the same changelog."""

    source: str
    old: str  # the version of the source
    new: str
    package: str  # one of its packages, to ask apt for

    @property
    def key(self) -> str:
        return f"{self.source} {self.old} {self.new}"


class Fixes(BaseModel):
    at: datetime
    cves: list[str] | None = None  # None: there was no changelog


class Score(BaseModel):
    at: datetime
    score: float | None = None  # None: nobody gave it one yet
    version: str = ""  # of CVSS
    asked_nvd: bool = False


def change_of(update: PendingUpdate) -> Change:
    source = update.metadata.get("source") or update.package.partition(":")[0]
    old = update.metadata.get("source_version") or update.current_version or ""
    return Change(source, old, update.available_version or "", update.package)


# ------------------------------------------------------------------ on the host
# Prints "@@<number>", then "@@found" if there is a changelog, and the CVEs in the entries that are
# newer than what is installed. awk picks the lines, as the shell is slow with long texts.
_LOOK = r"""
look() {
  echo "@@$1"
  timeout 60 apt-get changelog "$2=$4" 2>/dev/null </dev/null | awk '
    /^[a-z0-9][a-z0-9+.-]* \([^)]+\) .*;/ { v = $2; gsub(/[()]/, "", v); print "v " v; next }
    { while (match($0, /CVE-[0-9]+-[0-9]+/)) {
        print "c " substr($0, RSTART, RLENGTH); $0 = substr($0, RSTART + RLENGTH) } }' |
  { first=1
    while read -r kind text; do
      if [ "$kind" = v ]; then
        [ -z "$first" ] || { echo @@found; first=; }
        dpkg --compare-versions "$text" gt "$3" || break
      elif [ -z "$first" ]; then echo "$text"; fi
    done; }
}
"""


def look_command(changes: Sequence[Change]) -> str:
    calls = [shlex.join(["look", str(i), c.package, c.old, c.new]) for i, c in enumerate(changes)]
    script = f"export {LOCALE} PAGER=cat\n{_LOOK}\n" + "\n".join(calls) + "\necho @@end\n"
    return f"sh -c {shlex.quote(script)}"


def parse_look(output: str, changes: Sequence[Change], now: datetime) -> dict[str, Fixes]:
    found: dict[str, Fixes] = {}
    current: Fixes | None = None
    for line in output.splitlines():
        if line == "@@found" and current:
            current.cves = []
        elif line.startswith("@@"):
            number = line[2:]
            if number.isdecimal() and int(number) < len(changes):
                current = found[changes[int(number)].key] = Fixes(at=now)
        elif current and current.cves is not None and CVE.fullmatch(line):
            if line not in current.cves:
                current.cves.append(line)
    return found


# ------------------------------------------------------------------ scores
_VERSIONS = ("3.1", "3.0", "4.0", "2.0")  # the first is what most have, so these compare best


def _best(found: dict[str, float]) -> tuple[float | None, str]:
    version = next((v for v in _VERSIONS if v in found), "")
    return found.get(version), version


def from_cve_org(record: Any) -> tuple[float | None, str]:
    """That of who published the CVE, or else of who added to it, such as CISA."""
    containers = record.get("containers", {})
    for part in (containers.get("cna", {}), *containers.get("adp", [])):
        found: dict[str, float] = {}
        for metric in part.get("metrics", []):
            for version in _VERSIONS:
                data = metric.get(f"cvssV{version.replace('.', '_')}") or {}
                if isinstance(data.get("baseScore"), int | float):
                    found.setdefault(version, float(data["baseScore"]))
        if found:
            return _best(found)
    return None, ""


def from_nvd(record: Any) -> tuple[float | None, str]:
    found: dict[str, float] = {}
    for item in record.get("vulnerabilities", []):
        for metrics in item.get("cve", {}).get("metrics", {}).values():
            for metric in sorted(metrics, key=lambda m: m.get("type") != "Primary"):
                data = metric.get("cvssData") or {}
                if isinstance(data.get("baseScore"), int | float):
                    found.setdefault(str(data.get("version")), float(data["baseScore"]))
    return _best(found)


def _service(name: str) -> Host:
    return Host(id=name, name=name, connection=Connection(transport="https", address=name))


class Cves:
    """What is known, and the tasks that find out more in the background."""

    def __init__(
        self,
        ctx: PluginContext,
        enabled: Callable[[], bool],
        changed: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """``changed``: after more is known."""
        self._ctx = ctx
        self._enabled = enabled
        self._changed = changed
        self._fixes: dict[str, Fixes] = {}
        self._scores: dict[str, Score] = {}
        self._looking: dict[str, asyncio.Task[None]] = {}  # by host id
        self._scoring: asyncio.Task[None] | None = None

    async def load(self) -> None:
        try:
            if entry := await self._ctx.cache.get(FIXES):
                self._fixes = {k: Fixes.model_validate(v) for k, v in entry.value.items()}
            if entry := await self._ctx.cache.get(SCORES):
                self._scores = {k: Score.model_validate(v) for k, v in entry.value.items()}
        except (ValueError, AttributeError):  # from another version of this plugin
            self._fixes, self._scores = {}, {}

    async def close(self) -> None:
        tasks = [*self._looking.values(), *([self._scoring] if self._scoring else [])]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def of(self, update: PendingUpdate) -> list[str] | None:
        """None: not known, or not yet."""
        found = self._fixes.get(change_of(update).key)
        return found.cves if found else None

    def score(self, cve: str) -> Score | None:
        return self._scores.get(cve)

    # -------------------------------------------------------------- in the background
    def look(self, host: Host, states: Callable[[], Iterable[HostState]]) -> None:
        """Find out what the updates of a host fix. ``states``: those of all hosts, to forget
        what is no longer an update of any."""
        if self._enabled() and host.id not in self._looking:
            task = asyncio.create_task(self._look(host, states))
            self._looking[host.id] = task
            task.add_done_callback(lambda _: self._looking.pop(host.id, None))

    def _missing(self, state: HostState) -> list[Change]:
        now = datetime.now(UTC)
        found: dict[str, Change] = {}
        # Those that matter most first.
        for u in sorted(state.updates, key=lambda u: u not in state.security):
            change = change_of(u)
            known = self._fixes.get(change.key)
            if known is None or (known.cves is None and now - known.at > AGAIN):
                found.setdefault(change.key, change)
        return list(found.values())

    async def _look(self, host: Host, states: Callable[[], Iterable[HostState]]) -> None:
        try:
            state = next((s for s in states() if s.address == host.connection.address), None)
            missing = self._missing(state) if state else []
            if missing:
                # Not in the way of anything else on the host: this needs no lock of apt.
                async with await self._ctx.transports.open(host) as t:
                    for start in range(0, len(missing), BATCH):
                        some = missing[start : start + BATCH]
                        result = await t.run(look_command(some), timeout=60 * BATCH + 60)
                        self._fixes |= parse_look(result.stdout, some, datetime.now(UTC))
                        self.score_all()
                current = {change_of(u).key for s in states() for u in s.updates}
                self._fixes = {k: f for k, f in self._fixes.items() if k in current}
                await self._save(FIXES, self._fixes)
                if self._changed:
                    await self._changed()
        except Exception as exc:  # noqa: BLE001 - tried again after the next refresh
            self._ctx.logger.warning("apt.changelogs_failed", host=host.id, error=repr(exc))
        self.score_all()

    def score_all(self) -> None:
        if self._enabled() and (self._scoring is None or self._scoring.done()):
            self._scoring = asyncio.create_task(self._score_all())

    def _wanted(self) -> set[str]:
        return {cve for f in self._fixes.values() for cve in f.cves or ()}

    def _unscored(self) -> list[str]:
        now = datetime.now(UTC)

        def due(cve: str) -> bool:
            known = self._scores.get(cve)
            if known is None:
                return True
            return now - known.at > (AGAIN if known.score is None else OLD)

        return sorted(filter(due, self._wanted()), reverse=True)  # the newest first

    async def _score_all(self) -> None:
        while self._enabled():
            try:
                while missing := self._unscored():
                    await self._ask_cve_org(missing[: AT_ONCE * 25])
                    await self._save_scores()
                rest = [
                    c
                    for c in sorted(self._wanted(), reverse=True)
                    if (s := self._scores.get(c)) and s.score is None and not s.asked_nvd
                ]
                if not rest:
                    return
                await self._ask_nvd(rest[:10])
                await self._save_scores()
            except Exception as exc:  # noqa: BLE001 - such as no access to the internet
                self._ctx.logger.warning("apt.scores_failed", error=repr(exc))
                await asyncio.sleep(PAUSE)

    async def _ask_cve_org(self, cves: Sequence[str]) -> None:
        limit = asyncio.Semaphore(AT_ONCE)
        async with self._ctx.transports.open_api(_service(CVE_ORG)) as api:

            async def ask(cve: str) -> None:
                async with limit:
                    r = await api.request("GET", f"/api/cve/{cve}")
                if not r.ok and r.status != 404:
                    raise ConnectionError(f"{CVE_ORG} answered {r.status}")
                score, version = from_cve_org(r.json()) if r.ok else (None, "")
                self._scores[cve] = Score(at=datetime.now(UTC), score=score, version=version)

            results = await asyncio.gather(*map(ask, cves), return_exceptions=True)
        for problem in results:
            if isinstance(problem, BaseException):
                raise problem

    async def _ask_nvd(self, cves: Sequence[str]) -> None:
        async with self._ctx.transports.open_api(_service(NVD)) as api:
            for cve in cves:
                r = await api.request("GET", "/rest/json/cves/2.0", params={"cveId": cve})
                if not r.ok and r.status != 404:
                    raise ConnectionError(f"{NVD} answered {r.status}")
                score, version = from_nvd(r.json()) if r.ok else (None, "")
                self._scores[cve] = Score(
                    at=datetime.now(UTC), score=score, version=version, asked_nvd=True
                )
                await asyncio.sleep(NVD_PAUSE)

    async def _save_scores(self) -> None:
        wanted = self._wanted()
        self._scores = {k: s for k, s in self._scores.items() if k in wanted}
        await self._save(SCORES, self._scores)
        if self._changed:
            await self._changed()

    async def _save(self, key: str, found: dict[str, Any]) -> None:
        try:
            value = {k: v.model_dump(mode="json") for k, v in found.items()}
            await self._ctx.cache.set(key, value)
        except ValueError as exc:  # too large: it stays in memory
            self._ctx.logger.warning("apt.not_cached", key=key, error=str(exc))
