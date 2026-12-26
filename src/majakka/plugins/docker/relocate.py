"""Moving a compose project to the preferred folder of its host: the commands, and what must hold
before and after.

Paths in a compose file that are relative to it move along. Others do not, such as /opt/web/data
written in full, or ../shared. compose itself says which there are: after the move, its
configuration must be that from before with the new folder in place of the old one.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
from typing import Any

from .compose import ComposeError
from .state import HostSettings, HostState, Project

FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
COPY = ".majakka-moving"  # after the name of the new folder, while it is copied
# What check_command() prints -> what to tell the user.
PROBLEMS = {
    "missing": "The folder {old} is not there any more.",
    "link": "{old} is a link to another folder. Move that one by hand.",
    "mount": "{old} is a file system of its own, so it cannot be moved.",
    "inner": "Another file system is mounted in {old}, so it cannot be moved.",
    "home": "{old} is, or holds, the home folder of a user.",
    "taken": "There is something at {new} already.",
    "space": "There is not enough space for it at {new}.",
}


def destination(project: Project, settings: HostSettings, folder: str = "") -> str:
    """The folder it would move to, or "" if it is where it should be, or no folder is preferred.
    ``folder``: its new name, if not the one it has."""
    preferred = settings.preferred and posixpath.normpath(settings.preferred)
    old = posixpath.normpath(project.directory)
    if not preferred or old == preferred or posixpath.dirname(old) == preferred:
        return ""
    return posixpath.join(preferred, folder or posixpath.basename(old))


def check(project: Project, state: HostState, settings: HostSettings, folder: str = "") -> str:
    """The folder to move it to. Raises ComposeError with why it cannot be moved."""
    if not settings.preferred:
        raise ComposeError("Set the preferred project folder in the Docker settings of the host.")
    folder = folder.strip()
    if folder and folder != posixpath.basename(project.directory) and not FOLDER.fullmatch(folder):
        raise ComposeError(
            "The folder name can have letters, digits, dots, hyphens and underscores, and starts "
            "with a letter or digit."
        )
    new = destination(project, settings, folder)
    if not new:
        raise ComposeError(f"{project.title} is in the preferred folder already.")
    old = project.directory
    if old != posixpath.normpath(old) or old.count("/") < 2:
        raise ComposeError(f"{old} is not a folder of its own, so it cannot be moved.")
    if old in map(posixpath.normpath, settings.folder_list):
        raise ComposeError(
            f"{project.path} is not in a folder of its own: {old} is one that holds projects."
        )
    if f"{new}/".startswith(f"{old}/"):
        raise ComposeError(f"The preferred folder is inside {old}, so that cannot be moved.")
    if outside := [f for f in project.files if not f.startswith(f"{old}/")]:
        raise ComposeError(f"The project also uses {outside[0]}, which is not in {old}.")
    others = [
        p.path for p in state.projects if p.path != project.path and p.path.startswith(f"{old}/")
    ]
    if others:
        raise ComposeError(f"Another project is in the same folder: {others[0]}.")
    return new


def moved(project: Project, new: str) -> Project:
    """The project as it is after the move. It keeps the name that Docker runs it as: its volumes
    and networks are named after that."""

    def path(old: str) -> str:
        return new + old.removeprefix(project.directory)

    return project.model_copy(
        update={"path": path(project.path), "files": [path(f) for f in project.files]}
    )


def config_command(project: Project, running: bool = True) -> str:
    """``running`` False: under the name that compose gives it by itself."""
    return f"docker compose {project.compose_args(running)} config --format json 2>/dev/null"


def name_in(config: Any) -> str:
    return str(config.get("name") or "") if isinstance(config, dict) else ""


def config(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def as_moved(value: Any, old: str, new: str) -> Any:
    """A configuration with the new folder in place of the old one."""
    if isinstance(value, dict):
        return {k: as_moved(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [as_moved(v, old, new) for v in value]
    if isinstance(value, str) and (value == old or value.startswith(f"{old}/")):
        return new + value.removeprefix(old)
    return value


def users_command() -> str:
    """The project of each container, or else its name, and the folders of the host in it."""
    # Not index: it fails for a container without labels.
    shown = (
        '{{range $k, $v := .Config.Labels}}{{if eq $k "com.docker.compose.project"}}{{$v}}{{end}}'
        "{{end}}\t{{.Name}}\t{{range .Mounts}}{{json .Source}} {{end}}"
    )
    return (
        "ids=$(docker ps -aq --no-trunc) || exit 1; "
        f'[ -z "$ids" ] || docker inspect --format {shlex.quote(shown)} $ids'
    )


def other_users(text: str, project: Project) -> list[str]:
    """The containers outside the project that have a folder in that of the project mounted."""
    old, found = project.directory, []
    for line in text.splitlines():
        name, container, mounts = [*line.split("\t"), "", ""][:3]
        if project.docker_name and name == project.docker_name:
            continue
        if f'"{old}"' in mounts or f'"{old}/' in mounts:
            found.append(container.removeprefix("/"))
    return found


def _names(old: str, new: str) -> str:
    return f'old={shlex.quote(old)}; new={shlex.quote(new)}; copy="$new"{COPY}; '


def check_command(old: str, new: str) -> str:
    """As root. Prints @@ok, or @@ and one of PROBLEMS. Changes nothing."""
    return (
        f"export LC_ALL=C; {_names(old, new)}"
        'no() { echo "@@$1"; exit 0; }; '
        '[ ! -L "$old" ] || no link; '
        '[ -d "$old" ] || no missing; '
        # /proc/mounts writes a space in a path as \040, and awk reads that in a variable as is.
        "at=$(printf %s \"$old\" | sed 's/\\\\/\\\\134/g; s/ /\\\\040/g'); "
        'if at="$at" awk \'$2 == ENVIRON["at"] {f = 1} END {exit !f}\' /proc/mounts; '
        "then no mount; fi; "
        'if at="$at/" awk \'index($2, ENVIRON["at"]) == 1 {f = 1} END {exit !f}\' /proc/mounts; '
        "then no inner; fi; "
        'if { getent passwd || cat /etc/passwd; } | at="$old/" '
        'awk -F: \'index($6 "/", ENVIRON["at"]) == 1 {f = 1} END {exit !f}\'; then no home; fi; '
        'if [ -e "$new" ] || [ -L "$new" ] || [ -e "$copy" ]; then no taken; fi; '
        # The nearest folder that is there: the preferred one may still have to be made.
        'up=$(dirname "$new"); while [ ! -d "$up" ]; do up=$(dirname "$up"); done; '
        'if [ "$(stat -c %d "$old")" != "$(stat -c %d "$up")" ]; then '
        'need=$(du -sk "$old" | cut -f1); '
        "free=$(df -Pk \"$up\" | awk 'NR == 2 {print $4}'); "
        '[ "$free" -gt "$need" ] || no space; fi; '
        "echo @@ok"
    )


def move_command(old: str, new: str) -> str:
    """As root. On the same file system the folder is renamed. To another one it is copied, and
    the old one stays until finish_command(). If it fails, the old one is as it was."""
    return (
        f"set -e; {_names(old, new)}"
        'mkdir -p "$(dirname "$new")"; '
        '[ ! -e "$new" ] && [ ! -e "$copy" ]; '
        'if [ "$(stat -c %d "$old")" = "$(stat -c %d "$(dirname "$new")")" ]; then '
        'mv -T "$old" "$new"; else '
        "trap 'rm -rf \"$copy\"' EXIT; "
        'cp -a -T "$old" "$copy"; mv -T "$copy" "$new"; fi'
    )


def undo_command(old: str, new: str) -> str:
    """As root: back to how it was before move_command(). Only after that one made the new folder:
    it is removed if the old one is still there."""
    return (
        f"set -e; {_names(old, new)}"
        'if [ ! -d "$old" ]; then mv -T "$new" "$old"; '
        'elif [ -d "$new" ]; then rm -rf "$new"; fi'
    )


def return_command(old: str, new: str) -> str:
    """As root: the same if it is not known how far move_command() got, such as after a time-out.
    This removes nothing."""
    return f'{_names(old, new)}[ -d "$old" ] || mv -T "$new" "$old"'


def finish_command(old: str, new: str) -> str:
    """As root: remove the old folder, if it was copied."""
    return f'{_names(old, new)}[ -d "$new" ] && if [ -d "$old" ]; then rm -rf "$old"; fi'
