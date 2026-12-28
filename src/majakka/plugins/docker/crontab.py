"""Lines of crontabs, and scripts that cron runs, that have to do with Docker.

A command in a crontab can have a password in it, such as for a dump of a database. So a line is
only in memory while it is parsed. What is kept and shown is what summary() makes of it: the names
of programs and scripts, and of Docker's commands only those words that cannot be a secret.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

MAX_JOBS = 200
MAX_TEXT = 200
MORE = "…"
PERIODS = ("hourly", "daily", "weekly", "monthly")
# As root if possible: others can only read the crontabs of the system, and their own.
READ = (
    'export LC_ALL=C; echo @@root; id -u; me=$(id -un); echo "@@mine $me"; '
    '[ "$(id -u)" = 0 ] || crontab -l 2>/dev/null; '
    "for f in /etc/crontab /etc/cron.d/* /var/spool/cron/crontabs/* /var/spool/cron/*; do "
    '[ -f "$f" ] && [ -r "$f" ] || continue; '
    # Left over from updates and editors: cron does not read them.
    'case "$f" in *.dpkg-*|*.rpm*|*~) continue;; esac; echo "@@file $f"; '
    'head -c 65536 "$f"; echo; done; '
    f"echo @@scripts; for p in {' '.join(PERIODS)}; do for f in /etc/cron.$p/*; do "
    '[ -f "$f" ] && [ -x "$f" ] && echo "$f"; done; done; echo @@end'
)
_WHEN = r"@[a-z]+|(?:[0-9A-Za-z*,/~?#-]+[ \t]+){4}[0-9A-Za-z*,/~?#-]+"
_LINE = re.compile(rf"^\s*(?!#)(?P<when>{_WHEN})[ \t]+(?P<rest>\S.*)$")
_DOCKER = re.compile(r"(?<![A-Za-z0-9])docker(?![A-Za-z0-9])", re.IGNORECASE)
_PATH = re.compile(r"/[A-Za-z0-9_./+-]{1,200}")
_WORD = re.compile(r"[A-Za-z0-9_./][A-Za-z0-9_./:-]{0,199}")
_FLAG = re.compile(r"--?[A-Za-z][A-Za-z-]{0,30}")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_PROGRAM = re.compile(r"(?:/[\w./-]*/s?bin/)?docker(?:-compose)?")  # not a folder /opt/docker
_FD = re.compile(r"(?<=\s)\d(?=[<>])")  # of 2>&1, which is no word of the command
_SHELLS = frozenset("sh bash dash ash zsh ksh".split())
# What runs the script or program that is named after it.
_RUNNERS = _SHELLS | frozenset("python python3 perl nice ionice env sudo nohup chronic".split())
# Commands of Docker whose words are names, and none of them a secret. All others, such as login,
# run and exec, are shown without what follows.
_PLAIN = frozenset(
    "up down start stop restart pull ps images rm rmi kill pause unpause logs prune ls".split()
)
_GROUPS = frozenset("system image volume container network builder buildx".split())
_COMPOSE_VALUES = ("-f", "--file", "-p", "--project-name", "--project-directory", "--profile")


class CronJob(BaseModel):
    source: str  # the crontab or script
    user: str = ""
    when: str  # as in crontab, or @daily for a script in /etc/cron.daily
    text: str  # what it runs, see summary()
    projects: list[str] = Field(default_factory=list)  # the paths of their compose files


@dataclass(slots=True)
class Line:
    """In memory only: ``command`` can have secrets in it."""

    source: str
    user: str
    when: str
    command: str
    scripts: list[str] = field(default_factory=list)  # that it may run


@dataclass(slots=True)
class Read:
    root: bool
    lines: list[Line]

    @property
    def scripts(self) -> list[str]:
        return sorted({s for line in self.lines for s in line.scripts})


def _commands(text: str) -> list[list[str]]:
    """The simple commands in a line, as words, without what goes to or comes from files."""
    lexer = shlex.shlex(_FD.sub("", text), posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace_split = True
    lexer.commenters = ""
    out: list[list[str]] = [[]]
    skip = False
    for word in lexer:
        if word and set(word) <= set("();<>|&\n"):
            skip = bool(set(word) & set("<>"))
            if not skip:
                out.append([])
        elif skip:
            skip = False
        else:
            out[-1].append(word)
    return [words for words in out if words]


def commands(text: str) -> list[list[str]]:
    try:
        found = _commands(text)
    except ValueError:  # a quote that is not closed
        return []
    out = []
    for words in found:
        # sh -c "docker ...": what is in the quotes is a command too.
        # Not that of a container, as in docker exec db sh -c "...".
        shell = next(
            (w for w in words if _PROGRAM.fullmatch(w) or posixpath.basename(w) in _SHELLS), ""
        )
        inner = next(
            (w for w in words[1:] if posixpath.basename(shell) in _SHELLS and " " in w), ""
        )
        out.extend(commands(inner) if inner else [words])
    return out


def _without_input(command: str) -> str:
    """For cron, what follows a % is not the command but its input."""
    return re.split(r"(?<!\\)%", command, maxsplit=1)[0].replace("\\%", "%")


def parse(text: str) -> Read:
    """What READ printed. Raises ValueError if it is not complete."""
    root = ended = False
    section = source = user = ""
    lines: list[Line] = []
    for raw in text.splitlines():
        if raw.startswith("@@"):
            section, _, source = raw[2:].partition(" ")
            ended = section == "end"
            spool = source.startswith("/var/spool/cron/")
            user = posixpath.basename(source) if spool else source if section == "mine" else ""
        elif section == "root":
            root = raw.strip() == "0"
        elif section == "scripts" and _PATH.fullmatch(raw):
            when = "@" + posixpath.dirname(raw).rpartition(".")[2]
            lines.append(Line(raw, "root", when, raw, [raw]))
        elif section in ("file", "mine") and (match := _LINE.match(raw)):
            rest, who = match["rest"], user
            if not user:  # the crontabs of the system name the user before the command
                who, *more = rest.split(None, 1)
                rest = more[0] if more else ""
            command = _without_input(rest.strip())
            scripts = [w for words in commands(command) for w in words if _PATH.fullmatch(w)]
            where = source if section == "file" else f"crontab of {user}"
            when = " ".join(match["when"].split())
            lines.append(Line(where, who, when, command, scripts))
    if not ended:
        raise ValueError("The host did not answer as expected.")
    return Read(root, lines)


def scripts_command(paths: Sequence[str]) -> str:
    """Which of these files are scripts that use Docker. A log or a dump that only has the word in
    it is not: it does not start as a script."""
    return (
        f"for f in {' '.join(shlex.quote(p) for p in paths)}; do "
        '[ -f "$f" ] && [ -r "$f" ] || continue; '
        'case "$f" in *.sh) ;; *) [ "$(head -c 2 "$f" | tr -d "\\0")" = "#!" ] || continue;; esac; '
        'head -c 262144 "$f" | grep -v \'^[[:space:]]*#\' | grep -qiw docker && echo "$f"; '
        "done; echo @@end"
    )


def _docker_words(words: Sequence[str], containers: Collection[str]) -> str:
    """docker and what follows it, up to the first word that could be a secret."""
    out = [posixpath.basename(words[0])]
    rest = list(words[1:])
    if out[0] == "docker" and rest[:1] == ["compose"]:
        out.append(rest.pop(0))
    if out[-1] in ("compose", "docker-compose"):
        while rest and rest[0].startswith("-"):
            flag, _, value = rest.pop(0).partition("=")
            if flag not in _COMPOSE_VALUES:
                if not _FLAG.fullmatch(flag) or value:
                    return " ".join([*out, MORE])
                out.append(flag)
                continue
            value = value or (rest.pop(0) if rest else "")
            if not _WORD.fullmatch(value):
                return " ".join([*out, MORE])
            out += [flag, value]
    elif rest and rest[0] in _GROUPS:
        out.append(rest.pop(0))
    if not rest:
        return " ".join(out)
    verb = rest.pop(0)
    if not re.fullmatch(r"[a-z]{2,20}", verb):
        return " ".join([*out, MORE])
    out.append(verb)
    if verb not in _PLAIN:
        if verb == "exec" and (name := next((w for w in rest if w in containers), "")):
            out.append(name)
        return " ".join([*out, MORE] if rest else out)
    for word in rest:
        if not (_FLAG if word.startswith("-") else _WORD).fullmatch(word):
            return " ".join([*out, MORE])
        out.append(word)
    return " ".join(out)


def summary(command: str, containers: Collection[str] = ()) -> str:
    """What a command does, without anything in it that could be a secret."""
    out = []
    for words in commands(command):
        while words and _ASSIGNMENT.match(words[0]):
            words = words[1:]
        at = next((i for i, w in enumerate(words) if _PROGRAM.fullmatch(w)), None)
        if at is not None:
            out.append(_docker_words(words[at:], containers))
        elif words and words[0] == "cd" and len(words) == 2 and _PATH.fullmatch(words[1]):
            out.append(f"cd {words[1]}")
        elif words:
            # The script, also after sh or nice, or else only the name of the program.
            script = 0
            if posixpath.basename(words[0]) in _RUNNERS:
                script = next((i for i, w in enumerate(words) if i and _PATH.fullmatch(w)), 0)
            name = words[script]
            shown = name if _WORD.fullmatch(name) else ""
            out.append(f"{shown} {MORE}".strip() if words[script + 1 :] or not shown else shown)
    text = "; ".join(out) or MORE
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + MORE


def _in(folder: str, command: str) -> bool:
    """The command names this folder, or something in it."""
    return folder not in ("", "/") and bool(
        re.search(rf"(?<![\w./-]){re.escape(folder)}(?![\w.-])", command)
    )


def jobs(
    read: Read,
    docker_scripts: Iterable[str],
    folders: dict[str, str],
    containers: dict[str, str],
) -> list[CronJob]:
    """Those that have to do with Docker: they name it, run a script that uses it, or name the
    folder of a project. ``folders``: of each project, by the path of its compose file.
    ``containers``: the path of the project of each container, by its name; empty without one."""
    using = set(docker_scripts)
    found = []
    for line in read.lines:
        projects = {path for path, folder in folders.items() if _in(folder, line.command)}
        if not projects and not _DOCKER.search(line.command) and not using & set(line.scripts):
            continue
        for words in commands(line.command):
            if any(_PROGRAM.fullmatch(w) for w in words):
                projects |= {containers[w] for w in words if containers.get(w)}
        found.append(
            CronJob(
                source=line.source,
                user=line.user[:64],
                when=line.when[:100],
                text=summary(line.command, containers),
                projects=sorted(projects),
            )
        )
    return found[:MAX_JOBS]
