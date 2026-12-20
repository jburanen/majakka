"""Installing packages on several hosts at once: search, choose, see the outcome, install.

The hosts can have other versions of their OS and other repositories. So the hosts of one
installation are in groups, and a group is split as soon as its hosts differ: into as few
groups as there are different outcomes. Each group goes on by itself. This is only kept in
memory: nothing is lost with it but the choices that were made."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

from majakka.core.models import Host

from .state import LOCALE, Found, parse_policy, parse_search, quoted

MAX_RESULTS = 200  # of a search, for all hosts together
MAX_INSTALLATIONS = 20  # kept in memory
MAX_HOSTS_AT_ONCE = 10
_QUERY = 200  # characters
_PLANNED = re.compile(r"^Inst (\S+)(?: \[([^\]]*)\])? \((\S+)", re.MULTILINE)
_UNMET = "The following packages have unmet dependencies:"
CHANGED = "This has changed meanwhile. Reload the page."

Connect = Callable[[Host], Awaitable[Any]]


class Change(NamedTuple):
    """A package that would be installed, or upgraded if there is an ``old`` version."""

    name: str
    old: str
    new: str


class Offer(NamedTuple):
    """What one host has for a package that was found."""

    installed: str  # version, or empty
    candidate: str


@dataclass(frozen=True)
class Plan:
    """What would happen on one host."""

    changes: tuple[Change, ...] = ()
    missing: tuple[str, ...] = ()  # chosen, but this host has no such package
    current: tuple[str, ...] = ()  # chosen, and already there in the newest version
    problem: str = ""  # why apt refuses

    @property
    def outcome(self) -> tuple[Any, ...]:
        """The same for hosts that can go on together. Which version is there now may differ."""
        if self.problem:
            return ("problem", self.missing)
        after = tuple((c.name, c.new, bool(c.old)) for c in self.changes)
        return ("plan", after, self.missing, self.current)


Step = Literal["searching", "choose", "planning", "ready", "nothing", "failed", "started"]


@dataclass(eq=False)
class Group:
    """Hosts that have had the same outcome so far. Every step makes new groups, with new ids,
    so that a button on a page that is out of date does nothing."""

    id: int
    hosts: list[Host]
    query: str
    step: Step = "searching"
    results: list[Found] = field(default_factory=list)  # for all of the hosts, best first
    total: int = 0  # results, also those that are left out
    offers: dict[str, dict[str, Offer]] = field(default_factory=dict)  # host id -> package
    chosen: list[str] = field(default_factory=list)
    plans: dict[str, Plan] = field(default_factory=dict)  # by host id
    problems: dict[str, str] = field(default_factory=dict)  # by host id
    job: str = ""

    @property
    def plan(self) -> Plan:
        """Of the first host: the others have the same outcome."""
        return self.plans[self.hosts[0].id]

    @property
    def packages(self) -> list[str]:
        """Those of the chosen packages that these hosts have."""
        return [n for n in self.chosen if n not in self.plan.missing]


@dataclass(eq=False)
class Installation:
    id: str
    groups: list[Group] = field(default_factory=list)
    last_id: int = 0

    def new(self, hosts: list[Host], query: str, step: Step, **more: Any) -> Group:
        self.last_id += 1
        return Group(self.last_id, hosts, query, step, **more)

    def group(self, id: str, *steps: Step) -> Group:
        """Raises ValueError if it is gone, or no longer at one of these steps."""
        found = next((g for g in self.groups if str(g.id) == id), None)
        if found is None or found.step not in steps:
            raise ValueError(CHANGED)
        return found

    def replace(self, old: Group, new: Iterable[Group]) -> None:
        """The new ones come in its place. Not if the user has cancelled it."""
        if old in self.groups:
            at = self.groups.index(old)
            self.groups[at : at + 1] = new

    @property
    def open(self) -> bool:
        return any(g.step != "started" for g in self.groups)

    @property
    def working(self) -> bool:
        return any(g.step in ("searching", "planning") for g in self.groups)


def terms(query: str) -> list[list[str]]:
    """The words of each search in "nginx, web server". Raises ValueError."""
    found = [words for part in query.split(",") if (words := part.split())]
    if not found or len(query) > _QUERY or not query.isprintable():
        raise ValueError(f"Enter up to {_QUERY} characters to search for.")
    return found


def parse_plan(output: str) -> tuple[Change, ...]:
    """What ``apt-get --simulate install`` printed."""
    return tuple(sorted({Change(*match) for match in _PLANNED.findall(output)}))


def _reason(result: Any) -> str:
    """Why apt stopped: its errors, and the dependencies that it names."""
    errors = [x.strip() for x in result.stderr.splitlines() if x.startswith("E:")]
    _, _, unmet = result.stdout.partition(_UNMET)
    details = [x.strip() for x in unmet.splitlines()[:10] if x.startswith(" ")]
    return "\n".join([*details, *errors])[:2000] or result.stderr.strip()[-500:] or "apt failed."


class Installer:
    """Keeps the installations that users are working on."""

    def __init__(self, connect: Connect, logger: Any) -> None:
        self._connect = connect
        self._logger = logger
        self._all: OrderedDict[str, Installation] = OrderedDict()
        self._tasks: set[asyncio.Task[None]] = set()
        self._at_once = asyncio.Semaphore(MAX_HOSTS_AT_ONCE)

    def get(self, id: str) -> Installation | None:
        return self._all.get(id)

    def close(self) -> None:
        for task in self._tasks:
            task.cancel()

    # ------------------------------------------------------------------ what users do
    def start(self, hosts: list[Host], query: str) -> Installation:
        terms(query)  # before anything is kept
        # Nobody can guess the id of what someone else is doing.
        new = Installation(secrets.token_urlsafe(12))
        self._all[new.id] = new
        while len(self._all) > MAX_INSTALLATIONS:
            self._all.popitem(last=False)
        group = new.new(hosts, query, "searching")
        new.groups.append(group)
        self._run(self._search(new, group), new, group)
        return new

    def search_again(self, of: Installation, id: str, query: str) -> None:
        terms(query)
        old = of.group(id, "choose", "ready", "nothing", "failed")
        group = of.new(old.hosts, query, "searching")
        of.replace(old, [group])
        self._run(self._search(of, group), of, group)

    def choose(self, of: Installation, id: str, names: list[str]) -> None:
        old = of.group(id, "choose")
        if not names:
            raise ValueError("Choose at least one package.")
        if not {f.name for f in old.results}.issuperset(names):
            raise ValueError(CHANGED)
        group = of.new(old.hosts, old.query, "planning", offers=old.offers, chosen=names)
        of.replace(old, [group])
        self._run(self._plan(of, group), of, group)

    @staticmethod
    def cancel(of: Installation, id: str) -> None:
        steps: tuple[Step, ...] = ("searching", "choose", "planning", "ready", "nothing", "failed")
        of.replace(of.group(id, *steps), [])

    # ------------------------------------------------------------------ work on the hosts
    def _run(self, work: Awaitable[None], of: Installation, group: Group) -> None:
        async def run() -> None:
            try:
                await work
            except Exception as exc:  # noqa: BLE001 - or the page would wait forever
                self._logger.error("apt.installation_failed", error=repr(exc))
                problems = {h.id: repr(exc)[:500] for h in group.hosts}
                of.replace(group, [of.new(group.hosts, group.query, "failed", problems=problems)])

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _each[T](
        self, hosts: list[Host], do: Callable[[Any, Host], Awaitable[T]]
    ) -> tuple[dict[str, T], dict[str, str]]:
        """What it gave for each host, and what went wrong on the others."""
        good: dict[str, T] = {}
        bad: dict[str, str] = {}

        async def one(host: Host) -> None:
            try:
                async with self._at_once, asyncio.timeout(120), await self._connect(host) as t:
                    good[host.id] = await do(t, host)
            except TimeoutError:
                bad[host.id] = "The host did not answer in time."
            except Exception as exc:  # noqa: BLE001 - one host must not stop the others
                bad[host.id] = str(exc)[:2000] or repr(exc)

        await asyncio.gather(*(one(h) for h in hosts))
        return good, bad

    async def _search(self, of: Installation, group: Group) -> None:
        searches = terms(group.query)

        async def search(t: Any, _: Host) -> list[list[Found]]:
            lists = []
            for words in searches:
                res = await t.run(f"{LOCALE} apt-cache search -- {quoted(words)}", timeout=60)
                if not res.ok:
                    raise RuntimeError(f"The search failed: {res.stderr.strip()[:500]}")
                lists.append(parse_search(res.stdout, words))
            return lists

        found, problems = await self._each(group.hosts, search)
        results, total = _merge(list(found.values()), searches)
        names = quoted(f.name for f in results)

        async def versions(t: Any, _: Host) -> dict[str, Offer]:
            # Of all results: a host can have a package that its own search did not give,
            # because it describes it in other words.
            res = await t.run(f"{LOCALE} apt-cache policy -- {names}", timeout=60)
            known = {n: Offer(*v) for n, v in parse_policy(res.stdout).items()}
            return {n: o for n, o in known.items() if o.candidate}

        hosts = [h for h in group.hosts if h.id in found]
        offers: dict[str, dict[str, Offer]] = {}
        if results:
            offers, more = await self._each(hosts, versions)
            problems |= more
        some = [h for h in hosts if offers.get(h.id)]
        nothing = [h for h in hosts if not offers.get(h.id) and h.id not in problems]
        failed = [h for h in group.hosts if h.id in problems]
        offered = {n for o in offers.values() for n in o}
        results = [f for f in results if f.name in offered]
        new = []
        if some:
            new.append(
                of.new(some, group.query, "choose", results=results, total=total, offers=offers)
            )
        if nothing:
            new.append(of.new(nothing, group.query, "nothing"))
        if failed:
            new.append(of.new(failed, group.query, "failed", problems=problems))
        of.replace(group, new)

    async def _plan(self, of: Installation, group: Group) -> None:
        async def plan(t: Any, host: Host) -> Plan:
            here = [n for n in group.chosen if n in group.offers[host.id]]
            missing = tuple(n for n in group.chosen if n not in here)
            if not here:
                return Plan(missing=missing)
            # A simulation needs no root.
            command = f"{LOCALE} apt-get --simulate install --no-remove -- {quoted(here)}"
            res = await t.run(command, timeout=100)
            if not res.ok:
                return Plan(missing=missing, problem=_reason(res))
            changes = parse_plan(res.stdout)
            changing = {c.name for c in changes}
            current = tuple(n for n in here if n not in changing)
            return Plan(changes, missing, current)

        plans, problems = await self._each(group.hosts, plan)
        same: dict[tuple[Any, ...], list[Host]] = {}
        for h in group.hosts:
            if h.id in plans:
                same.setdefault(plans[h.id].outcome, []).append(h)
        more = {"offers": group.offers, "chosen": group.chosen, "plans": plans}
        new = [of.new(hosts, group.query, "ready", **more) for hosts in same.values()]
        new.sort(key=lambda g: (not g.plan.changes, -len(g.hosts)))  # what can go on first
        if failed := [h for h in group.hosts if h.id in problems]:
            new.append(of.new(failed, group.query, "failed", problems=problems))
        of.replace(group, new)


def _merge(found: list[list[list[Found]]], searches: list[list[str]]) -> tuple[list[Found], int]:
    """The results of all hosts in one list, and how many there were. Every search gets its
    share if there are too many."""
    lists = []
    for i, words in enumerate(searches):
        summaries = {f.name: f.summary for of_host in found for f in of_host[i]}
        lines = "\n".join(f"{name} - {text}" for name, text in summaries.items())
        lists.append(parse_search(lines, words))
    total = len({f.name for some in lists for f in some})
    share = max(1, MAX_RESULTS // len(lists))
    merged: dict[str, Found] = {}
    for some in lists:
        for f in some[:share]:
            merged.setdefault(f.name, f)
    return list(merged.values()), total
