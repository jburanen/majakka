"""How severe the CVEs are that updates resolve.

Windows Update says which CVEs an update resolves, where Microsoft lists them. The scores come from
cve.org, or from the NVD if it has none there. Those only get the numbers of the CVEs.

The same as in the apt plugin, on purpose: plugins share no code, as each can be disabled, but the
core plugins work the same way. Change both together.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel

from majakka.core.models import Connection, Host, PendingUpdate
from majakka.core.plugins import PluginContext

PREFIX = "cve:"  # of the keys in the cache. The others are ids of hosts, which have no colon
SCORES = f"{PREFIX}scores"
AGAIN = timedelta(days=1)  # until a score that was not there is asked for again
OLD = timedelta(days=14)  # a score can change
AT_ONCE = 4  # requests to cve.org
NVD_PAUSE = 6.5  # seconds: it takes 5 requests in 30 seconds
PAUSE = 3600  # seconds to wait if a service does not answer
CVE = re.compile(r"CVE-\d{4}-\d{4,}")
CVE_ORG, NVD = "cveawg.mitre.org", "services.nvd.nist.gov"


class Score(BaseModel):
    at: datetime
    score: float | None = None  # None: nobody gave it one yet
    version: str = ""  # of CVSS
    asked_nvd: bool = False


def cves_of(update: PendingUpdate) -> list[str]:
    return [c for c in update.metadata.get("cves") or [] if CVE.fullmatch(str(c))]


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
    """The scores that are known, and the task that finds out more in the background."""

    def __init__(
        self,
        ctx: PluginContext,
        enabled: Callable[[], bool],
        wanted: Callable[[], Iterable[PendingUpdate]],
        changed: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """``wanted``: the updates of all hosts. ``changed``: after more is known."""
        self._ctx = ctx
        self._enabled = enabled
        self._updates = wanted
        self._changed = changed
        self._scores: dict[str, Score] = {}
        self._scoring: asyncio.Task[None] | None = None

    async def load(self) -> None:
        try:
            if entry := await self._ctx.cache.get(SCORES):
                self._scores = {k: Score.model_validate(v) for k, v in entry.value.items()}
        except (ValueError, AttributeError):  # from another version of this plugin
            self._scores = {}

    async def close(self) -> None:
        if self._scoring:
            self._scoring.cancel()
            await asyncio.gather(self._scoring, return_exceptions=True)

    def score(self, cve: str) -> Score | None:
        return self._scores.get(cve)

    # -------------------------------------------------------------- in the background
    def score_all(self) -> None:
        if self._enabled() and (self._scoring is None or self._scoring.done()):
            self._scoring = asyncio.create_task(self._score_all())

    def _wanted(self) -> set[str]:
        return {cve for u in self._updates() for cve in cves_of(u)}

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
                self._ctx.logger.warning("msft-wu.scores_failed", error=repr(exc))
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
        try:
            value = {k: v.model_dump(mode="json") for k, v in self._scores.items()}
            await self._ctx.cache.set(SCORES, value)
        except ValueError as exc:  # too large: it stays in memory
            self._ctx.logger.warning("msft-wu.not_cached", key=SCORES, error=str(exc))
        if self._changed:
            await self._changed()
