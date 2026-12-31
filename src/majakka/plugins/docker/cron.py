"""The cron jobs of a host that run the docker command, themselves or in a shell script. A path or
name with "docker" in it does not count.

The host picks them, so that its other jobs never leave it. Commands can hold passwords: they are
kept in memory only, and what looks like a secret is hidden before that.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime

from .envfile import HIDDEN, is_reference, is_secret

MAX_JOBS = 200
_FIELD = r"[0-9A-Za-z*,/~?#-]+"
_JOB = re.compile(rf"(?P<when>@[a-z]+|[0-9*]{_FIELD[:-1]}*(?:\s+{_FIELD}){{4}})\s+(?P<rest>\S.*)")
_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s;&|]+)"""
_SET = re.compile(rf"(?P<head>(?P<key>[A-Za-z_-][\w.-]*)\s*[=:]\s*)(?P<value>{_VALUE})")
_OPTION = re.compile(rf"(?P<head>--(?P<key>[a-z][\w-]*)\s+)(?P<value>(?!-){_VALUE})", re.I)
_LOGIN = re.compile(r"(?<=://)[^\s/@]+(?=@)")
_HEADER = re.compile(r"\b(Bearer|Basic)\s+[^\s\"']+", re.I)
_MYSQL = re.compile(r"mysql|mariadb", re.I)
_SHORT = re.compile(rf"(?<=\s)-p{_VALUE}")
_USER = re.compile(r"(?<=\s)(-u\s*)([^\s:]+):\S+")

# Where docker is the command that runs, and not an argument or part of a path. Both grep -E and
# Python read it, so it has plain spaces and tabs, and no classes such as \s.
_W = "[^ \t;&|]"  # a character of a word
_S = "[ \t]+"
_ARG = f"(-{_W}+({_S}[^- \t;&|]{_W}*)?|[0-9]{_W}*)"  # "-n 10", or the 60 of "timeout 60"
_ASSIGN = """[A-Za-z_][A-Za-z0-9_]*=("[^"]*"|'[^']*'|[^ \t;&|"']*)"""
_WRAPPERS = (
    "sudo|doas|nice|ionice|timeout|env|nohup|time|exec|command|chronic|xargs|setsid|stdbuf|"
    "systemd-run|systemd-cat"
)
_BEFORE = (
    f"(!|[{{]|if|then|else|elif|do|while|until|{_ASSIGN}|({_W}*/)?({_WRAPPERS})({_S}{_ARG})*|"
    f"({_W}*/)?flock({_S}({_ARG}|/{_W}*))*){_S}"
)
RUNS = (
    f"""(^|[;&|()`]|[ \t]-[a-z]*c{_S}["'])[ \t]*({_BEFORE})*"""
    f"""({_W}*/)?docker(-compose)?([ \t;&|)`"']|$)"""
)

# Reads lines of a crontab, and prints those that run docker: "<file> TAB <user> TAB <line>". The
# user is empty if the line itself says it. A shell script counts by what is in it, without its
# comments, and not the files that a command writes to.
_SCRIPT = r"""export LC_ALL=C; set -f
about() {
  printf '%s\n' "$1" | grep -Eq "$runs" && return 0
  to=
  for w in $1; do
    if [ -n "$to" ]; then to=; continue; fi
    case $w in *'>') to=1; continue;; *'>'*) continue;; esac
    w=${w#[\"\'\(]}; w=${w%%[\"\'\;\&\|\)]*}
    case $w in /*) ;; *) continue;; esac
    [ -f "$w" ] && [ -r "$w" ] || continue
    case $w in *.sh) ;; *) head -n 1 "$w" | tr -d '\0' | grep -Eq '^#!.*sh( |$)' || continue;; esac
    head -c 262144 "$w" | grep -v '^[[:space:]]*#' | grep -Eq "$runs" && return 0
  done
  return 1
}
show() {
  while read -r l || [ -n "$l" ]; do
    case $l in ''|'#'*) continue;; esac
    case $l in @*) n=1;; *) n=5;; esac
    [ -n "$2" ] || n=$((n + 1))
    c=$(printf '%s\n' "$l" | sed -E "s/^([^[:space:]]+[[:space:]]+){$n}//")
    about "$c" && printf '%s\t%s\t%s\n' "$1" "$2" "$l"
  done
}
in_folder() {
  find -H "$1" -mindepth 1 -maxdepth 1 \( -type f -o -type l \) ! -name '.*' ! -name '*~' \
    ! -name '*.dpkg-*' ! -name '*.rpm*' ! -name 'tmp.*'
}
echo @@jobs
[ -r /etc/crontab ] && show /etc/crontab '' < /etc/crontab
for f in $(in_folder /etc/cron.d); do [ -r "$f" ] && show "$f" '' < "$f"; done
for p in hourly daily weekly monthly; do
  for f in $(in_folder /etc/cron.$p); do [ -x "$f" ] && echo "@$p $f" | show "$f" root; done
done
if [ "$(id -u)" = 0 ]; then
  for d in /var/spool/cron /var/spool/cron/crontabs /var/spool/cron/tabs; do
    for f in $(in_folder $d); do show "$f" "${f##*/}" < "$f"; done
  done
else
  crontab -l | show crontab "$(id -un)"
fi
echo @@end
"""
COMMAND = f"{{ runs={shlex.quote(RUNS)}\n{_SCRIPT}}} 2>/dev/null"


@dataclass(frozen=True, slots=True)
class CronJob:
    when: str  # as in the crontab: "0 3 * * *", or "@daily"
    user: str
    command: str  # without secrets
    file: str


@dataclass(frozen=True, slots=True)
class CronJobs:
    """Those of one host."""

    read_at: datetime
    jobs: list[CronJob] = field(default_factory=list)
    as_root: bool = True  # False: without the crontabs of other users
    error: str = ""


def hide(command: str) -> str:
    """The command with what looks like a secret hidden."""

    def value(m: re.Match[str]) -> str:
        shown = not is_secret(m["key"]) or is_reference(m["value"])
        return m[0] if shown else m["head"] + HIDDEN

    command = _LOGIN.sub(HIDDEN, command)
    command = _HEADER.sub(rf"\1 {HIDDEN}", command)
    command = _OPTION.sub(value, _SET.sub(value, command))
    if "curl" in command:  # elsewhere, -u can be a user and a group, as for docker run
        command = _USER.sub(rf"\1\2:{HIDDEN}", command)
    return _SHORT.sub(f"-p{HIDDEN}", command) if _MYSQL.search(command) else command


def parse(text: str) -> list[CronJob]:
    """The lines that COMMAND printed after @@jobs. Those that are no job, such as variables, are
    left out."""
    found = []
    for line in text.splitlines():
        cells = line.split("\t", 2)
        if len(cells) != 3 or not (m := _JOB.fullmatch(cells[2].strip())):
            continue
        file, user, rest = cells[0], cells[1], m["rest"]
        if not user:
            user, _, rest = rest.replace("\t", " ").partition(" ")
        if rest.strip():
            when = " ".join(m["when"].split())
            found.append(CronJob(when, user, hide(rest.strip()), file))
    return found[:MAX_JOBS]
