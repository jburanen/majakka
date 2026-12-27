"""Which snapshots there should be, by the schedule and the rules of ``restic forget`` on the host,
and what is wrong with those that there are: gaps, and old ones that were not removed.

live.py reads the restic commands on the host, also those in scripts and services. The rules are
applied as restic does it, see ApplyPolicy in its source.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from majakka.core.plugins import check_cron, next_run

if TYPE_CHECKING:
    from .state import HostState, Schedule, Snapshot

MAX_RUNS = 1500  # of a schedule, the newest: gaps from before are not looked for
SLACK = timedelta(minutes=5)  # a clock that was set back a little
_UNTIL_DONE = timedelta(hours=6)  # a backup may take this long before its snapshot is missed
_NO_RULE_DAYS = 7  # without a rule, something else may remove snapshots: look at these only

_KINDS = ("last", "hourly", "daily", "weekly", "monthly", "yearly")
_SHORT = dict(zip("lHdwmy", _KINDS, strict=True))
_DURATION = re.compile(r"(?:\d{1,5}[ymdh])+")
_NICKNAMES = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}
_CALENDAR = re.compile(r"(?:([A-Za-z.,]+) )?\*-(\S+)-(\S+) ([^:\s]+):([^:\s]+):[^:\s]+")


class Backup(BaseModel):
    """A ``restic backup`` on the host."""

    paths: list[str] = Field(default_factory=list)  # empty: only running it would tell
    host: str = ""  # the name that it gives the host, if not the usual one
    waits: bool = False  # until the repository is free


class Forget(BaseModel):
    """A ``restic forget`` on the host."""

    keep: dict[str, int] = Field(default_factory=dict)  # one of _KINDS -> how many; -1: all
    within: dict[str, str] = Field(default_factory=dict)  # the same, or "all" -> how long
    keep_tags: list[str] = Field(default_factory=list)
    hosts: list[str] = Field(default_factory=list)  # only snapshots of these
    paths: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    group: list[str] = Field(default_factory=lambda: ["host", "paths"])
    waits: bool = False
    unknown: bool = False  # a part of it could not be read


class Check(BaseModel):
    """The snapshots of the same folders."""

    paths: list[str]
    rule: str = ""  # empty: nothing removes them
    count: int = 0
    scheduled: bool = True
    missing: list[str] = Field(default_factory=list)  # days, months and so on, newest first
    overdue: list[str] = Field(default_factory=list)  # ids of those that should be gone
    overdue_days: list[str] = Field(default_factory=list)  # the oldest and the newest of them

    @property
    def wrong(self) -> bool:
        return bool(self.missing or self.overdue or (self.scheduled and not self.count))


class Outcome(BaseModel):
    """How the last run of a line of the schedule went, as far as the host or its snapshots tell:
    cron does not keep it."""

    at: datetime
    error: str = ""  # empty: it worked


class Note(BaseModel):
    text: str
    warning: bool = False


# ------------------------------------------------------------------ what the host does
def read_command(line: str) -> Backup | Forget | None:
    """From what ``live plan`` printed: the command, and its options and paths, with tabs between
    them. A question mark is what only running it would tell. None: it changes nothing."""
    name, *parts = line.split("\t")
    options: dict[str, list[str]] = {}
    plain: list[str] = []
    for part in parts:
        if part.startswith("-"):
            option, _, value = part.partition("=")
            options.setdefault(option, []).append(value)
        elif part:
            plain.append(part)
    if "--dry-run" in options:
        return None
    waits = "--retry-lock" in options
    if name == "backup":
        known = bool(plain) and "?" not in plain and "--other-paths" not in options
        paths = sorted({posixpath.normpath(p) for p in plain}) if known else []
        return Backup(paths=paths, host=options.get("--host", [""])[-1], waits=waits)
    if name != "forget":
        return None
    found = Forget(waits=waits, unknown="?" in plain)
    for option, values in options.items():
        value = values[-1]
        kind = _SHORT.get(option[1:]) or option.removeprefix("--keep-")
        if "?" in values:
            found.unknown = True
        elif option == "--group-by":
            found.group = [g.rstrip("s") for g in value.split(",") if g]
            found.group = ["paths" if g == "path" else g for g in found.group]
        elif option in ("--host", "--path", "--tag", "--keep-tag"):
            chosen = {
                "--host": found.hosts,
                "--path": found.paths,
                "--tag": found.tags,
                "--keep-tag": found.keep_tags,
            }[option]
            chosen += values
        elif kind.startswith("within"):
            if _DURATION.fullmatch(value):
                found.within[kind.removeprefix("within").lstrip("-") or "all"] = value
            else:
                found.unknown = True
        elif kind in _KINDS:
            if value in ("unlimited", "-1"):
                found.keep[kind] = -1
            elif value.isdecimal():
                found.keep[kind] = int(value)
            else:
                found.unknown = True
    if not (found.unknown or found.within or found.keep_tags or any(found.keep.values())):
        return None  # only of some snapshots by their ids, or of none
    return found


def crons(when: str) -> list[str] | None:
    """The schedule of a crontab line or timer as crontab expressions. None: it is not known when
    it runs, such as some time after the start of the host."""
    found = []
    for part in when.split(", "):
        cron = _NICKNAMES.get(part, part)
        if match := _CALENDAR.fullmatch(part):
            weekday, month, day, hour, minute = match.groups()
            if weekday and day != "*":
                return None  # cron would run on either
            fields = [(minute, "0-59"), (hour, "0-23"), (day, "1-31"), (month, "1-12")]
            cron = " ".join(_field(text, all_) for text, all_ in fields)
            cron += " " + (weekday or "*").replace("..", "-")
        try:
            found.append(check_cron(cron))
        except ValueError:
            return None
    return found


def _field(text: str, all_: str) -> str:
    """Of systemd: "00/6" is every sixth from 0 on, and "1..5" is a range."""
    parts = []
    for part in text.split(","):
        start, slash, step = part.partition("/")
        start = start.replace("..", "-")
        if slash and start.isdecimal():
            start = f"{int(start)}-{all_.partition('-')[2]}"
        parts.append(start + slash + step)
    return ",".join(parts)


def _runs(crons_: Iterable[str], zone: str, start: datetime, end: datetime) -> list[datetime]:
    """From start to end, and the first one after it. At most the newest MAX_RUNS."""
    found: set[datetime] = set()
    for cron in crons_:
        first = next_run(cron, zone, end)
        step = next_run(cron, zone, first) - first
        at = max(start, end - step * MAX_RUNS) - timedelta(seconds=1)
        while (at := next_run(cron, zone, at)) <= end:
            found.add(at)
        found.add(at)
    return sorted(found)


# ------------------------------------------------------------------ the rules of restic
def _before(at: datetime, duration: str, zone: ZoneInfo) -> datetime:
    """As AddDate() of Go: a day that the month does not have goes on into the next."""
    n = {"y": 0, "m": 0, "d": 0, "h": 0}
    for number, unit in re.findall(r"(\d+)([ymdh])", duration):
        n[unit] += int(number)
    local = at.astimezone(zone)
    months = max(local.year * 12 + local.month - 1 - n["y"] * 12 - n["m"], 12)
    try:
        day = date(months // 12, months % 12 + 1, 1) + timedelta(days=local.day - 1 - n["d"])
        day = max(day, date(2, 1, 1))
    except OverflowError:
        day = date(2, 1, 1)
    then = datetime.combine(day, local.timetz())
    return then.astimezone(UTC) - timedelta(hours=n["h"])


def _bucket(kind: str, at: datetime, number: int, zone: ZoneInfo) -> Any:
    local = at.astimezone(zone)
    if kind == "hourly":
        return (local.date(), local.hour)
    if kind == "daily":
        return local.date()
    if kind == "weekly":
        return tuple(local.isocalendar())[:2]
    if kind == "monthly":
        return (local.year, local.month)
    if kind == "yearly":
        return local.year
    return number  # "last" and "all": each is one


def _has(tags: Iterable[str], lists: list[str]) -> bool:
    """Whether it has all tags of one of the lists, as in "a,b"."""
    return any(set(filter(None, wanted.split(","))) <= set(tags) for wanted in lists)


def _kept(snapshots: list[Snapshot], rule: Forget, zone: ZoneInfo) -> set[str]:
    """The ids of what the rule keeps of a group, which is sorted, the newest first."""
    kept: set[str] = set()
    if not snapshots:
        return kept
    newest = snapshots[0].time
    left = {kind: n for kind, n in rule.keep.items() if n}
    # An hour more: one that is only just too old is no sign of anything.
    since = {k: _before(newest, t, zone) - timedelta(hours=1) for k, t in rule.within.items()}
    last: dict[tuple[str, bool], Any] = {}
    for number, s in enumerate(snapshots):
        # Newer versions also keep the oldest one while a rule has some left.
        oldest = number == len(snapshots) - 1
        if _has(s.tags, rule.keep_tags):
            kept.add(s.id)
        for kind, n in left.items():
            bucket = _bucket(kind, s.time, number, zone)
            if n and (oldest or last.get((kind, False)) != bucket):
                kept.add(s.id)
                last[kind, False] = bucket
                left[kind] = n - 1 if n > 0 else n
        for kind, start in since.items():
            bucket = _bucket(kind, s.time, number, zone)
            if s.time > start and (oldest or last.get((kind, True)) != bucket):
                kept.add(s.id)
                last[kind, True] = bucket
    return kept


def _chosen(s: Snapshot, rule: Forget) -> bool:
    return (
        (not rule.hosts or s.hostname in rule.hosts)
        and set(rule.paths) <= set(s.paths)
        and (not rule.tags or _has(s.tags, rule.tags))
    )


def _overdue(snapshots: list[Snapshot], rule: Forget, ran: datetime, zone: ZoneInfo) -> set[str]:
    """What the rule should have removed when it ran last."""
    groups: dict[Any, list[Snapshot]] = {}
    for s in snapshots:
        if s.time < ran and _chosen(s, rule):
            key = (
                s.hostname if "host" in rule.group else "",
                tuple(sorted(s.paths)) if "paths" in rule.group else (),
                tuple(sorted(s.tags)) if "tag" in rule.group else (),
            )
            groups.setdefault(key, []).append(s)
    return {s.id for group in groups.values() for s in group} - {
        id_ for group in groups.values() for id_ in _kept(group, rule, zone)
    }


# ------------------------------------------------------------------ in words
_UNITS = {"y": "year", "m": "month", "d": "day", "h": "hour"}


def describe(rule: Forget) -> str:
    """Such as "Daily for 30 days, monthly for 1 year"."""
    if rule.unknown:
        return "Could not be read"
    parts = []
    for kind in _KINDS:
        if n := rule.keep.get(kind):
            what = {"last": "newest"}.get(kind, kind)
            parts.append(f"all {what}" if n < 0 else f"{n} {what}")
    for kind in ("all", *_KINDS):
        if text := rule.within.get(kind):
            spans = [
                f"{int(n)} {_UNITS[u]}{'' if int(n) == 1 else 's'}"
                for n, u in re.findall(r"(\d+)([ymdh])", text)
            ]
            parts.append(f"{kind} for {' '.join(spans)}")
    if rule.keep_tags:
        parts.append(f"those with the tag {' or '.join(rule.keep_tags)}")
    text = ", ".join(parts)
    return text[:1].upper() + text[1:]


def _name(kind: str, run: datetime, often: bool, zone: ZoneInfo) -> str:
    """What is missing, in the time of the host."""
    local = run.astimezone(zone)
    if kind == "weekly":
        return f"week of {local.date() - timedelta(days=local.weekday())}"
    if kind == "monthly":
        return f"{local:%Y-%m}"
    if kind == "yearly":
        return str(local.year)
    return f"{local:%Y-%m-%d %H:%M}" if often else str(local.date())


# ------------------------------------------------------------------ the check
def _missing(
    runs: list[datetime],
    end: datetime,
    snapshots: list[Snapshot],
    rule: Forget | None,
    newest_only: bool,
    zone: ZoneInfo,
) -> list[str]:
    """``runs``: when it backs up, up to the first one after ``end``. A run counts as done if there
    is a snapshot from before the next one. Of the runs that a rule keeps one of, such as those of a
    month, one is enough."""
    first = snapshots[-1].time - SLACK
    after = dict(pairwise(runs))
    due = [r for r in runs if first <= r <= end and r in after]
    if not due:
        return []
    often = min(b - a for a, b in pairwise(runs)) < timedelta(hours=20)
    wanted: list[tuple[str, Callable[[datetime], bool], int]] = []  # kind, which runs, how many
    if newest_only:
        wanted.append(("last", lambda r: True, 1))
    elif rule is None:
        since = end - timedelta(days=_NO_RULE_DAYS)
        wanted.append(("last", lambda r: r > since, -1))
    else:
        wanted += [(kind, lambda r: True, n) for kind, n in rule.keep.items() if n]
        for kind, text in rule.within.items():
            start = _before(due[-1], text, zone)
            wanted.append((kind, lambda r, start=start: r > start, -1))  # type: ignore[misc]
    times = [s.time for s in snapshots]
    found: dict[str, datetime] = {}
    for kind, counts, n in wanted:
        buckets: dict[Any, list[datetime]] = {}
        for number, run in enumerate(reversed(due)):
            if counts(run):
                buckets.setdefault(_bucket(kind, run, number, zone), []).append(run)
        for group in list(buckets.values())[: n if n > 0 else None]:  # each newest first
            start, stop = group[-1] - SLACK, after[group[0]] - SLACK
            if not any(start <= t < stop for t in times):
                found.setdefault(_name(kind, group[0], often, zone), group[0])
    return sorted(found, key=lambda name: found[name], reverse=True)


def _last_run(schedule: Schedule, zone: str, end: datetime) -> datetime:
    """Of what removes snapshots. If it is not known when it runs, some days ago."""
    when = crons(schedule.when)
    for days in (40, 800) if when else ():
        runs = [r for r in _runs(when or [], zone, end - timedelta(days=days), end) if r <= end]
        if runs:
            return runs[-1]
    return end - timedelta(days=800 if when else 2)


def _outcome(
    s: Schedule,
    state: HostState,
    groups: dict[tuple[str, tuple[str, ...]], list[Snapshot]],
    overdue: dict[int, set[str]],
    zone: str,
) -> Outcome | None:
    """None: not known."""
    unit = next((u for u in state.units if s.unit and u.name == s.unit), None)
    if unit and (at := max((t for t in (unit.ok_at, unit.failed_at) if t), default=None)):
        return Outcome(at=at, error="The service failed." if at == unit.failed_at else "")
    when = crons(s.when)
    if not when:
        return None
    found: list[Outcome] = []
    for b in s.backups:
        those = groups.get((b.host or state.hostname, tuple(b.paths)), [])
        if not b.paths:
            return None
        if not those:
            # It may be new, and not have run yet.
            continue
        runs = _runs(when, zone, state.read_at - timedelta(days=800), state.read_at)
        end = state.read_at - _patience(runs, [s])
        due = [r for r in runs if r <= end]
        if not due:
            continue
        made = those[0].time >= due[-1] - SLACK
        text = f"The run of {_name('last', due[-1], True, ZoneInfo(zone))} made no snapshot"
        error = "" if made else f"{text} of {', '.join(b.paths)[:200]}."
        found.append(Outcome(at=those[0].time if made else due[-1], error=error))
    if s.forgets and not any(f.unknown for f in s.forgets):
        ran = _last_run(s, zone, state.read_at - timedelta(hours=1))
        old = len(overdue.get(id(s), ()))
        error = f"{old} old snapshots are still there after its last run." if old else ""
        found.append(Outcome(at=ran, error=error))
    return next((o for o in found if o.error), max(found, key=lambda o: o.at, default=None))


def _patience(runs: list[datetime], schedules: list[Schedule]) -> timedelta:
    """How long after a run its snapshot may still come."""
    shortest = min((b - a for a, b in pairwise(runs)), default=_UNTIL_DONE)
    # cron.daily and the like run some time that day.
    loose = any("/cron." in s.source and s.run.startswith("script") for s in schedules)
    return shortest if loose else min(shortest, _UNTIL_DONE)


def _clash(state: HostState, zone: str) -> Note | None:
    """restic forget needs the repository for itself."""

    def starts(s: Schedule) -> set[datetime]:
        found = set()
        for cron in crons(s.when) or []:
            at = state.read_at
            for _ in range(60):
                at = next_run(cron, zone, at)
                found.add(at)
        return found

    active = [s for s in state.schedules if s.active]
    for f in active:
        if not f.forgets:
            continue
        times = starts(f)
        for b in active:
            if b is f or not b.backups or not times & starts(b):
                continue
            if not (all(x.waits for x in f.forgets) and all(x.waits for x in b.backups)):
                return Note(
                    text=f"restic forget and a backup start at the same time ({f.when}). Forget "
                    "needs the repository for itself, so one of them can fail. Run forget at "
                    "another time, or after the backups in the same line.",
                    warning=True,
                )
    return None


def check(state: HostState) -> tuple[list[Check], list[Note]]:
    """Compare the snapshots of a host with what its schedule and rules say. Also sets how the last
    run of each line went."""
    if state.snapshots is None:
        return [], []
    zone_name = state.zone
    zone = ZoneInfo(zone_name)
    active = [s for s in state.schedules if s.active]
    planned: dict[tuple[str, tuple[str, ...]], list[Schedule]] = {}
    unclear = False  # some backups are of folders that are not known
    for s in active:
        unclear = unclear or (s.backs_up and not s.backups)
        for b in s.backups:
            if b.paths:
                key = (b.host or state.hostname, tuple(b.paths))
                planned.setdefault(key, []).append(s)
            else:
                unclear = True
    names = {state.hostname, *(host for host, _ in planned)}
    groups: dict[tuple[str, tuple[str, ...]], list[Snapshot]] = {}
    for snap in state.snapshots:  # sorted, the newest first
        if snap.hostname in names:
            groups.setdefault((snap.hostname, tuple(sorted(snap.paths))), []).append(snap)

    rules = [(s, f) for s in active for f in s.forgets]
    unknown = any(f.unknown for _, f in rules)
    by_line: dict[int, set[str]] = {}  # id() of the schedule -> what it did not remove
    for s, f in rules:
        if not f.unknown:
            ran = _last_run(s, zone_name, state.read_at - timedelta(hours=1))
            left = _overdue(state.snapshots, f, ran, zone)
            by_line.setdefault(id(s), set()).update(left)
    overdue = {id_ for left in by_line.values() for id_ in left}
    for s in state.schedules:
        s.outcome = _outcome(s, state, groups, by_line, zone_name) if s.active else None

    checks = []
    for key in sorted({*planned, *groups}, key=lambda k: (k not in planned, k)):
        host, paths = key
        those = groups.get(key, [])
        own: list[Forget] = []
        for _, f in rules:
            matches = (
                any(_chosen(x, f) for x in those)
                if those
                else (not f.hosts or host in f.hosts) and set(f.paths) <= set(paths)
            )
            if matches and f not in own:
                own.append(f)
        old = [x for x in those if x.id in overdue]
        days = [str(x.time.astimezone(zone).date()) for x in old]
        result = Check(
            paths=list(paths),
            rule="; ".join(describe(f) for f in own),
            count=len(those),
            scheduled=key in planned or unclear,
            overdue=[x.id for x in old],
            overdue_days=[days[-1], days[0]] if days else [],
        )
        times = [crons(s.when) for s in planned.get(key, [])]
        if key in planned and those and all(times):
            all_crons = {c for t in times for c in t or []}
            runs = _runs(all_crons, zone_name, those[-1].time - SLACK, state.read_at)
            end = state.read_at - _patience(runs, planned[key])
            # Only one of several folders is kept, or it is not known what is.
            newest_only = unknown or len(own) > 1 or any("paths" not in f.group for f in own)
            rule = own[0] if own else None
            result.missing = _missing(runs, end, those, rule, newest_only, zone)
        elif key in planned and not those:
            result.scheduled = True
        elif unclear and not those:
            continue
        checks.append(result)

    notes = [n for n in [_clash(state, zone_name)] if n]
    if unclear:
        text = "Majakka cannot tell which folders some of the backups are of, or when they run."
        notes.append(Note(text=f"{text} Gaps in those are not found."))
    if unknown:
        notes.append(Note(text="Some of the rules of restic forget could not be read."))
    elif active and not rules:
        notes.append(Note(text="Nothing on this host removes old snapshots on a schedule."))
    return checks, notes
