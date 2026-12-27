"""What restic did on a host: the commands that read it, and how their output is understood.

A service, timer or crontab line may have the password of a repository in it. The commands so only
print when something runs and how it went, and a crontab line only after live.py took out what may
be a secret, on the host.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError

from majakka.core.plugins import check_cron

from .live import ACCOUNT, DEFINE, SHELLS, Source, is_source, label, load, source
from .retention import (
    NICKNAMES,
    Accepted,
    Backup,
    Check,
    Forget,
    Note,
    Outcome,
    issues,
    read_command,
)

MAX_SNAPSHOTS = 3000  # the newest ones; the cache takes 4 MB for each host
MAX_FORGET = 300  # at once
MAX_COMMAND = 2000  # characters; a longer one is not run from Majakka
TAG = "majakka"  # of the snapshots that Majakka makes
NOT_SET_UP = 64  # exit status: there is nothing to run restic with
_MARK = "@@restic"
FILE = "file"  # the choice of an environment file, in the form
INCOMPLETE = 3  # exit status of restic: a snapshot, but some files could not be read

_UNIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@\\-]{0,200}\.service")
_PATH = re.compile(r"/[^\x00-\x1f\x7f]{1,500}")
_ID = re.compile(r"[0-9a-f]{64}")
_LOGIN = re.compile(r"(?<=://)[^/\s@]+@")
_CALENDAR = re.compile(r"OnCalendar=([^;]*?)\s*;")
_MONOTONIC = re.compile(r"(On\w+)=([^;]*?)\s*;")

# The messages that systemd logs when a service ends, by their ids in its catalog.
_SUCCEEDED = "7ad2d189f7e94e70a38c781354912448"
_FAILED = "d9b373ed55a64feb8242e02dbe79a49c"

# sudo may leave out the folder where restic is.
_ENV = 'export LC_ALL=C TZ=UTC PATH="$PATH:/usr/local/bin:/usr/bin:/snap/bin"; '

READ_COMMAND = (
    _ENV
    + DEFINE
    + r"""
echo @@hostname; uname -n
echo @@version; restic version 2>/dev/null | head -n 1
echo @@zone
readlink -f /etc/localtime 2>/dev/null | sed -n 's,.*/zoneinfo/,,p'
cat /etc/timezone 2>/dev/null
# b: it makes backups. k: it only removes snapshots.
kind() {
  x=$(tr '\n' ' ')
  case $x in *restic*) ;; *) return 1;; esac
  case $x in *backup*) echo b;; *forget*|*prune*) echo k;; *) return 1;; esac
}
timers() {
  for t in $(systemctl show -p TriggeredBy --value -- "$1"); do
    case $t in *.timer) ;; *) continue;; esac
    echo "@@$2 $1 $t"
    systemctl show -p ActiveState -p NextElapseUSecRealtime -p TimersCalendar \
      -p TimersMonotonic -- "$t"
  done
}
if command -v systemctl >/dev/null 2>&1; then
  for d in /etc/systemd/system /run/systemd/system /usr/local/lib/systemd/system \
    /usr/lib/systemd/system /lib/systemd/system; do
    for f in "$d"/*.service; do
      [ -f "$f" ] || continue
      u=${f##*/}
      case $u in *@.service) continue;; esac
      k=$({ echo "$u"; grep -E '^ExecStart' "$f"; } | kind) && echo "$k $u"
    done
  done | sort -u | while read -r k u; do
    if [ "$k" = k ]; then
      timers "$u" keeper
      live plan unit "$u"
      continue
    fi
    echo "@@unit $u"
    systemctl show -p Result -p ExecMainStatus -p ExecMainExitTimestamp -p ActiveState \
      -- "$u"
    if command -v journalctl >/dev/null 2>&1; then
      for m in ok:SUCCEEDED failed:FAILED; do
        at=$(journalctl -q --no-pager -r -n 1 -o short-unix "UNIT=$u" "MESSAGE_ID=${m#*:}" \
          2>/dev/null | cut -d ' ' -f 1)
        echo "Last_${m%%:*}=$at"
      done
    fi
    timers "$u" timer
    live names unit "$u"
    live plan unit "$u"
  done
fi
echo @@cron
for f in /etc/crontab /etc/cron.d/* /var/spool/cron/crontabs/* /var/spool/cron/*; do
  [ -f "$f" ] || continue
  live names crontab "$f"
  live names cron "$f" 0
  live plan cron "$f"
  echo @@cron
done
for p in hourly daily weekly monthly; do
  for f in /etc/cron.$p/*; do
    [ -x "$f" ] && [ -f "$f" ] || continue
    k=$({ echo "$f"; cat "$f"; } | kind 2>/dev/null) || continue
    [ "$k" = b ] && b=1 || b=0
    printf '%s\t@%s\t%s\t0\t1\t%s\n' "$f" "$p" "$b" "$f"
    [ "$b" = 0 ] || live names script "$f"
    live plan script "$f"
    echo @@cron
  done
done
live names login
echo @@end
""".replace("SUCCEEDED", _SUCCEEDED).replace(":FAILED", f":{_FAILED}")
)


class Schedule(BaseModel):
    """A timer or crontab line for restic."""

    source: str  # the timer, or the file
    when: str  # as it says there, such as "*-*-* 02:00:00" or "0 2 * * *"
    active: bool = True
    next_at: datetime | None = None
    unit: str = ""  # the service that a timer starts
    command: str = ""  # of a crontab line, without secrets
    backs_up: bool = True  # not one that only removes snapshots, or checks the repository
    backups: list[Backup] = Field(default_factory=list)  # what its restic commands do
    forgets: list[Forget] = Field(default_factory=list)
    outcome: Outcome | None = None  # of its last run, see retention.py
    # How Majakka runs it: "unit <service>", "script <file>", "cron <file> <number>", or an empty
    # text if it cannot, such as a line of another user than root.
    run: str = ""

    @property
    def editable(self) -> bool:
        return self.run.startswith("cron ")

    @property
    def key(self) -> str:
        """For what Majakka remembers of it. Another command is another line."""
        return f"{self.run} {self.command}"

    def last(self, runs: Runs) -> Outcome | None:
        """How its last run went, on schedule or from Majakka. None: not known."""
        found = [o for o in (self.outcome, runs.lines.get(self.key)) if o]
        last = max(found, key=lambda o: o.at, default=None)
        if last and last.about and all(any(k in runs.accepted for k in a) for a in last.about):
            return last.model_copy(update={"error": ""})
        return last


class Unit(BaseModel):
    """A systemd service that makes backups."""

    name: str
    running: bool = False
    ok_at: datetime | None = None
    failed_at: datetime | None = None


class Snapshot(BaseModel):
    id: str
    time: datetime
    hostname: str = ""
    username: str = ""
    paths: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    size: int | None = None  # bytes; restic keeps these two since 0.17
    added: int | None = None


class Usage(BaseModel):
    """What some snapshots take in the repository: data that they share counts once."""

    size: int
    of: str  # which snapshots, see HostState.to_measure()


class HostState(BaseModel):
    address: str
    read_at: datetime
    hostname: str = ""
    version: str = ""  # empty: restic is not installed
    zone: str = "UTC"  # the time zone of the host
    units: list[Unit] = Field(default_factory=list)
    schedules: list[Schedule] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)  # of the variables for restic
    shell: str = ""  # the login shell where restic works, if none of the sources do
    # None: they were never read. ``problem``: why the last try did not work.
    snapshots: list[Snapshot] | None = None
    total: int = 0  # with those beyond MAX_SNAPSHOTS
    problem: str = ""
    # In the repository, by path, and "" for all of this host. Paths can share data, so these do
    # not add up.
    usage: dict[str, Usage] = Field(default_factory=dict)
    # What was found when the snapshots were read, see retention.py.
    checks: list[Check] = Field(default_factory=list)
    notes: list[Note] = Field(default_factory=list)

    def trouble(self, accepted: dict[str, Accepted] | None = None) -> str:
        """What is wrong with the snapshots and was not accepted, or an empty text."""
        found = [i for _, own in issues(self, accepted or {}) for i in own if not i.accepted]
        missing = sum(len(i.keys) for i in found if i.kind == "missing")
        old = sum(len(i.keys) for i in found if i.kind == "old")
        never = [i for i in found if i.kind == "never"]
        parts = []
        if never:
            parts.append(f"no snapshots of {', '.join(never[0].paths)[:100]}")
        if missing:
            parts.append(f"{missing} snapshot{'' if missing == 1 else 's'} missing")
        if old:
            parts.append(f"{old} old one{'' if old == 1 else 's'} not removed")
        text = ", ".join(parts)
        return text[:1].upper() + text[1:]

    @property
    def active(self) -> list[Schedule]:
        """Those that make backups."""
        return [s for s in self.schedules if s.active and s.backs_up]

    @property
    def next_at(self) -> datetime | None:
        return min((s.next_at for s in self.active if s.next_at), default=None)

    def runnable(self, backups: bool = False) -> list[Schedule]:
        """What runs on the host by itself, and Majakka can run too: first the backups."""
        found = {s.run: s for s in self.schedules if s.active and s.run}.values()
        return sorted((s for s in found if s.backs_up or not backups), key=lambda s: not s.backs_up)

    def newest(self) -> dict[tuple[str, ...], list[Snapshot]]:
        """The snapshots of this host by what is in them, each newest first."""
        found: dict[tuple[str, ...], list[Snapshot]] = {}
        for s in self.own():  # already sorted
            found.setdefault(tuple(sorted(s.paths)), []).append(s)
        return found

    @property
    def used(self) -> int | None:
        """What the snapshots of this host take in the repository. None: not known."""
        return self.usage[""].size if "" in self.usage else None

    def sizes(self) -> dict[str, int]:
        """What the snapshots of each path take in the repository, where it is known."""
        return {path: u.size for path, u in self.usage.items() if path}

    def to_measure(self) -> dict[str, tuple[tuple[str, ...], str]]:
        """By the names in ``usage``, first the whole host: the paths, and which snapshots there
        are, as it takes long to measure and is the same until those change."""

        def which(those: list[Snapshot]) -> str:
            return hashlib.sha256(",".join(sorted(s.id for s in those)).encode()).hexdigest()

        if not (own := self.own()):
            return {}
        by_path = {", ".join(p): (p, which(those)) for p, those in self.newest().items() if p}
        return {"": ((), which(own)), **by_path}

    def own(self) -> list[Snapshot]:
        """Those of this host: others may use the same repository."""
        return [s for s in self.snapshots or [] if s.hostname == self.hostname]


class HostSettings(BaseModel):
    """What users chose for a host. Empty: what was found there is used."""

    env_file: str = ""  # used in place of ``source``
    source: str = ""  # where on the host the variables are, see live.py
    how: str = ""  # "service" or "paths", and "schedule" if what is scheduled is run
    unit: str = ""
    paths: list[str] = Field(default_factory=list)
    excludes: list[str] = Field(default_factory=list)

    @property
    def env(self) -> str:
        """Where restic gets its variables: a file, a source, or an empty text."""
        return self.env_file or self.source


class Runs(BaseModel):
    """The backups that Majakka started, which the host may not remember, and what was accepted."""

    ok_at: datetime | None = None
    failed_at: datetime | None = None
    error: str = ""
    lines: dict[str, Outcome] = Field(default_factory=dict)  # Schedule.key -> its last run
    # What is wrong with the snapshots and was accepted: a key of Issue.keys -> when and why.
    accepted: dict[str, Accepted] = Field(default_factory=dict)


def clean(text: str) -> str:
    """Output of restic without a login in the address of a repository."""
    return _LOGIN.sub("***@", text)


def check_settings(params: dict[str, str]) -> HostSettings:
    """From the form. Raises ValueError with a message for the user."""
    env_file = params.get("env_file", "").strip()
    chosen = params.get("source", FILE if env_file else "")
    if chosen == FILE:
        chosen = ""
        if not env_file:
            raise ValueError("Give the environment file, or choose another place.")
    else:
        env_file = ""
    if chosen and not is_source(chosen):
        raise ValueError("Choose from the list where the variables are.")
    if env_file and (not _PATH.fullmatch(env_file) or ".." in env_file.split("/")):
        raise ValueError("The environment file is a full path, such as /etc/restic/env.")
    how = params.get("how", "")
    if how not in ("", "service", "paths"):
        raise ValueError("Choose how to make a backup from the list.")
    unit = params.get("unit", "").strip()
    if unit and "." not in unit:
        unit += ".service"
    if how == "service" and not _UNIT.fullmatch(unit):
        raise ValueError("Give the name of a systemd service, such as restic-backup.service.")
    paths = _lines(params.get("paths", ""))
    if how == "paths":
        if not paths:
            raise ValueError("Give at least one folder to back up.")
        for p in paths:
            if not _PATH.fullmatch(p) or not p.strip("/"):
                raise ValueError(f"Not the full path of a folder, such as /etc: {p[:80]}")
    excludes = _lines(params.get("excludes", ""))
    if any(len(e) > 500 or not e.isprintable() for e in excludes):
        raise ValueError("A pattern to leave out is up to 500 plain characters.")
    return HostSettings(
        env_file=env_file,
        source=chosen,
        how=how,
        unit=unit if how == "service" else "",
        paths=paths if how == "paths" else [],
        excludes=excludes if how == "paths" else [],
    )


def _lines(text: str) -> list[str]:
    return list(dict.fromkeys(x.strip() for x in re.split(r"[,\n]", text) if x.strip()))


def snapshot_ids(text: str) -> list[str]:
    """Raises ValueError with a message for the user."""
    ids = list(dict.fromkeys(re.split(r"[\s,]+", text.strip())))
    if not ids or not all(_ID.fullmatch(i) for i in ids):
        raise ValueError("Choose the snapshots again: these are not the ids of snapshots.")
    if len(ids) > MAX_FORGET:
        raise ValueError(f"Choose no more than {MAX_FORGET} snapshots at once.")
    return ids


# ------------------------------------------------------------------ commands
_INSTALLED = (
    "command -v restic >/dev/null 2>&1 || "
    f'{{ echo "restic is not installed." >&2; exit {NOT_SET_UP}; }}; '
)


def restic(env: str, arguments: str) -> str:
    """Run restic as root with the variables that are on the host: see HostSettings.env."""
    if env.startswith("/"):
        return _with_file(env, arguments)
    if env in SHELLS:
        return _in_shell(env, arguments)
    return (
        f"{_ENV}{_INSTALLED}{load(env)}"
        '[ -n "$RESTIC_REPOSITORY$RESTIC_REPOSITORY_FILE" ] || '
        f'{{ echo "Its variables are gone from:" {shlex.quote(label(env))} >&2; '
        f"exit {NOT_SET_UP}; }}; restic {arguments}"
    )


def needs_sudo(env: str) -> bool:
    return env != ACCOUNT


def _in_shell(env: str, arguments: str) -> str:
    """In a login shell that also reads what it does for a terminal, such as ~/.bashrc. What such
    files print comes before the mark, see output()."""
    path = 'PATH="$PATH:/usr/local/bin:/usr/bin:/snap/bin"'
    inner = shlex.quote(f"export LC_ALL=C TZ=UTC {path}; echo; echo {_MARK}; restic {arguments}")
    if env == ACCOUNT:
        return f'exec </dev/null; "${{SHELL:-sh}}" -ilc {inner}'
    command = f'exec "${{SHELL:-sh}}" -ic {inner}'
    return f"su -l root -c {shlex.quote(command)}"


def output(text: str) -> str:
    """What restic printed, without what a login shell did before."""
    return text.rpartition(f"{_MARK}\n")[2]


def _with_file(env_file: str, arguments: str) -> str:
    """The file is a script to the shell, so only root may be able to change it. Its errors could
    show a password."""
    file = shlex.quote(env_file)
    return (
        f"{_ENV}f={file}; "
        f'[ -f "$f" ] || {{ echo "There is no file $f." >&2; exit {NOT_SET_UP}; }}; '
        '[ -n "$(find -L "$f" -maxdepth 0 -user 0 ! -perm -020 ! -perm -002)" ] || '
        '{ echo "$f must belong to root, and only root may be able to change it." >&2; '
        f"exit {NOT_SET_UP}; }}; "
        f"{_INSTALLED}"
        f'set -a; . "$f" >/dev/null 2>&1; set +a; restic {arguments}'
    )


def run_command(what: Schedule) -> str:
    """Run something of the schedule now, as root."""
    kind, _, rest = what.run.partition(" ")
    if kind == "unit":
        return service_command(rest)
    changed = f'{{ echo "It was changed on the host. Refresh first." >&2; exit {NOT_SET_UP}; }}; '
    if kind == "script":
        return (
            f"{_ENV}f={shlex.quote(rest)}; "
            '[ -x "$f" ] && [ -n "$(find -L "$f" -maxdepth 0 -type f -user 0 ! -perm -020 '
            f'! -perm -002)" ] || {changed}'
            'unset LC_ALL TZ; cd /; "$f"'
        )
    file, _, number = rest.rpartition(" ")
    line = shlex.join(["line", file, number, what.command])
    # cron gets variables from PAM too, so those of the login profile come first.
    return (
        f'{_ENV}{load("login")}v=$(live values {line}); [ -n "$v" ] || {changed}'
        "unset LC_ALL TZ; SHELL=/bin/sh USER=root LOGNAME=root; export SHELL USER LOGNAME; "
        'eval "$v"; unset v; cd "$HOME" || exit; printf %s "$_input" | "$SHELL" -c "$_line"'
    )


def check_line(when: str, command: str, now: str = "") -> tuple[str, str]:
    """A schedule and command that a user entered for a crontab line. An empty command: as it is.
    ``now``: the schedule that it has, which cron accepts. Raises ValueError with a message for
    the user."""
    when, command = " ".join(when.split()), command.strip()
    if when == now:
        pass
    elif when.startswith("@"):
        if when not in NICKNAMES:
            raise ValueError(f"Enter one of {', '.join(NICKNAMES)}, or five fields.")
    else:
        when = check_cron(when)
    if command:
        if not command.isprintable() or len(command) > MAX_COMMAND:
            raise ValueError(f"The command is one line of up to {MAX_COMMAND} characters.")
        if "***" in command:
            raise ValueError("Enter the whole command: *** stands for something that was hidden.")
        if not re.search(r"(^|[^A-Za-z0-9])restic", command):
            raise ValueError("The command has to run restic, or a script with that in its name.")
    return when, command


def edit_command(line: Schedule, when: str, command: str, remove: bool = False) -> str:
    """Change or remove a crontab line of root, if it still is the one that was shown. A copy of
    the crontab from before stays on the host. ``crontab`` itself checks and installs that of a
    user. Another file is replaced at once, with the same owner and permissions."""
    kind, _, rest = line.run.partition(" ")
    file, _, number = rest.rpartition(" ")
    if kind != "cron":
        raise ValueError("not a crontab line")
    spool = "/spool/cron/" in file
    user = shlex.quote(file.rpartition("/")[2])
    what = shlex.join([file, number, line.command, when, command, "remove" if remove else "edit"])
    copy = shlex.quote("majakka" + file.replace("/", "-"))
    read = f"crontab -u {user} -l" if spool else 'cat "$f"'
    install = (
        f'crontab -u {user} "$new"'
        if spool
        else 'n=${f%/*}/.majakka-new; { cp -p "$f" "$n" && cat "$new" >"$n" && mv -f "$n" "$f"; } '
        '|| { rm -f "$n"; exit 1; }'
    )
    return (
        f"{_ENV}{DEFINE}umask 077; f=$(readlink -f {shlex.quote(file)}); "
        'old=$(mktemp) && new=$(mktemp) || exit; trap \'rm -f "$old" "$new"\' EXIT; '
        f'{read} >"$old" || exit; '
        f'live values edit "$old" {what} >"$new" || '
        f'{{ echo "It was changed on the host. Refresh first." >&2; exit {NOT_SET_UP}; }}; '
        f'b=/var/backups; [ -d "$b" ] || b=/root; cp "$old" "$b"/{copy} || exit; {install}'
    )


def stats_command(env: str, id_: str) -> str:
    return restic(env, f"stats --json --no-lock --mode restore-size {id_}")


def usage_command(env: str, hostname: str, paths: Iterable[str]) -> str:
    """How much the snapshots of a host, or of some paths on it, take in the repository."""
    chosen = "".join(f" --path={shlex.quote(p)}" for p in paths)
    return restic(
        env, f"stats --json --no-lock --mode raw-data --host={shlex.quote(hostname)}{chosen}"
    )


def snapshots_command(env: str) -> str:
    return restic(env, "snapshots --json --no-lock")


def backup_command(settings: HostSettings) -> str:
    excludes = "".join(f" --exclude={shlex.quote(e)}" for e in settings.excludes)
    return restic(settings.env, f"backup --tag {TAG}{excludes} -- {shlex.join(settings.paths)}")


def service_command(unit: str) -> str:
    """Start a service and wait until it is done, and print what it logged meanwhile."""
    return (
        f"{_ENV}u={shlex.quote(unit)}; since=$(date +%s); "
        'systemctl start --wait -- "$u"; code=$?; '
        'journalctl -q --no-pager -o cat -u "$u" --since "@$since" 2>/dev/null | tail -n 200; '
        "exit $code"
    )


def forget_command(env: str, ids: list[str], prune: bool) -> str:
    return restic(env, f"forget {'--prune ' if prune else ''}-- {shlex.join(ids)}")


# ------------------------------------------------------------------ parsing
def parse(output: str, address: str, now: datetime) -> HostState:
    """What READ_COMMAND printed. Raises ValueError if it was cut off."""
    state = HostState(address=address, read_at=now)
    section, words = "", [""]
    units: dict[str, Unit] = {}
    values: dict[str, list[str]] = {}
    names: list[str] = []
    plans: dict[str, list[Backup | Forget]] = {}
    ids: list[str] = []  # of the schedules, as in the plans

    def close() -> None:
        if section == "unit":
            units[words[0]] = _unit(words[0], values)
        elif section == "timer" and len(words) == 2:
            state.schedules.append(_timer(words[1], words[0], values))
            ids.append(f"unit {words[0]}")
        elif section == "keeper" and len(words) == 2:
            state.schedules.append(_timer(words[1], words[0], values))
            state.schedules[-1].backs_up = False
            ids.append(f"unit {words[0]}")
        elif section == "env" and (variables := source(" ".join(words), names)):
            state.sources.append(variables)

    for line in output.splitlines():
        if line.startswith("@@"):
            close()
            values, names = {}, []
            section, *rest = line[2:].split(" ")
            words = rest or [""]
        elif section == "hostname":
            state.hostname = state.hostname or line.strip()
        elif section == "version" and line.startswith("restic "):
            state.version = line.split()[1][:40]
        elif section == "zone" and state.zone == "UTC":
            state.zone = _zone(line.strip())
        elif section == "cron" and "\t" in line:
            parts = line.split("\t", 5)
            if found := _crontab_line(parts):
                state.schedules.append(found)
                ids.append(
                    f"script {parts[0]}" if parts[3] == "0" else f"cron {parts[0]} {parts[3]}"
                )
        elif section == "plan":
            if command := read_command(line):
                plans.setdefault(" ".join(words), []).append(command)
        elif section == "env":
            names.append(line)
        elif section in ("unit", "timer", "keeper"):
            key, _, value = line.partition("=")
            values.setdefault(key, []).append(value.strip())
    if section != "end":
        raise ValueError("The host did not answer as expected.")
    state.units = list(units.values())
    for schedule, id_ in zip(state.schedules, ids, strict=True):
        found_there = plans.get(id_, [])
        schedule.backups = [p for p in found_there if isinstance(p, Backup)]
        schedule.forgets = [p for p in found_there if isinstance(p, Forget)]
    return state


def _zone(name: str) -> str:
    try:
        return ZoneInfo(name).key
    except (OSError, ValueError):  # not a name of a zone
        return "UTC"


def _crontab_line(parts: list[str]) -> Schedule | None:
    if len(parts) != 6:
        return None
    file, when, backs_up, number, runs, command = parts
    run = ""
    if runs == "1" and len(command) <= MAX_COMMAND:
        run = f"script {file}" if number == "0" else f"cron {file} {number}"
    return Schedule(
        source=file, when=when, command=command[:MAX_COMMAND], backs_up=backs_up != "0", run=run
    )


def _unit(name: str, values: dict[str, list[str]]) -> Unit:
    ended = _time(_first(values, "ExecMainExitTimestamp"))
    failed = _first(values, "Result") != "success"
    # systemctl reset-failed also resets the result, but not the status.
    good = not failed and _first(values, "ExecMainStatus") == "0"
    return Unit(
        name=name,
        running=_first(values, "ActiveState") in ("activating", "active", "reloading"),
        ok_at=_newest(_epoch(_first(values, "Last_ok")), ended if good else None),
        failed_at=_newest(_epoch(_first(values, "Last_failed")), ended if failed else None),
    )


def _timer(name: str, unit: str, values: dict[str, list[str]]) -> Schedule:
    text = " ".join([*values.get("TimersCalendar", []), *values.get("TimersMonotonic", [])])
    when = _CALENDAR.findall(text) or [
        f"{k.removesuffix('USec')} {v}" for k, v in _MONOTONIC.findall(text)
    ]
    return Schedule(
        source=name,
        when=", ".join(when)[:200],
        active=_first(values, "ActiveState") == "active",
        next_at=_time(_first(values, "NextElapseUSecRealtime")),
        unit=unit,
        run=f"unit {unit}",
    )


def _first(values: dict[str, list[str]], key: str) -> str:
    return next(iter(values.get(key, [])), "")


def _newest(*times: datetime | None) -> datetime | None:
    return max((t for t in times if t), default=None)


def _time(text: str) -> datetime | None:
    """As systemctl writes it: "Sat 2026-12-26 02:00:05 UTC". Empty or "n/a" if there is none."""
    try:
        return datetime.strptime(text, "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=UTC)
    except ValueError:
        return None


def _epoch(text: str) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(text), UTC).replace(microsecond=0)
    except (ValueError, OverflowError, OSError):
        return None


def parse_snapshots(printed: str) -> tuple[list[Snapshot], int]:
    """The newest snapshots, newest first, and how many there are. Raises ValueError."""
    try:
        data = json.loads(printed)
    except ValueError:
        data = ""
    if data is None:  # what older versions print for an empty repository
        data = []
    if not isinstance(data, list):
        raise ValueError("restic did not list the snapshots as expected.")
    found = [s for s in map(_snapshot, data) if s]
    found.sort(key=lambda s: s.time, reverse=True)
    return found[:MAX_SNAPSHOTS], len(found)


def parse_size(printed: str) -> int | None:
    """What stats_command() printed."""
    try:
        return int(json.loads(printed)["total_size"])
    except (KeyError, TypeError, ValueError):
        return None


def _snapshot(raw: Any) -> Snapshot | None:
    try:
        time = datetime.fromisoformat(raw["time"])
        summary = raw.get("summary") or {}
        return Snapshot(
            id=raw["id"],
            time=time.astimezone(UTC),
            hostname=raw.get("hostname") or "",
            username=raw.get("username") or "",
            paths=[str(p)[:300] for p in raw.get("paths") or []][:50],
            tags=[str(t)[:100] for t in raw.get("tags") or []][:20],
            size=summary.get("total_bytes_processed"),
            added=summary.get("data_added"),
        )
    except (AttributeError, KeyError, TypeError, ValueError, ValidationError):
        return None


def last_ok(state: HostState | None, runs: Runs) -> datetime | None:
    """A snapshot of this host counts, whoever made it."""
    if state is None:
        return runs.ok_at
    newest = max((s.time for s in state.own()), default=None)
    return _newest(runs.ok_at, newest, *(u.ok_at for u in state.units))


def last_failed(state: HostState | None, runs: Runs) -> datetime | None:
    return _newest(runs.failed_at, *(u.failed_at for u in (state.units if state else [])))
