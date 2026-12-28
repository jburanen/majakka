"""The files of a static site: what is in a folder, and what a user uploads to it.

An upload becomes one tar archive of plain files, made here, whatever came in: so names, links and
sizes are checked before anything reaches the host. There it is unpacked next to its place first.
"""

from __future__ import annotations

import base64
import io
import lzma
import shlex
import tarfile
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from majakka.core.plugins import UploadedFile

from .container import Spot

MAX_UNPACKED = 500_000_000  # bytes, of all files of an upload
MAX_FILES = 20_000
MAX_LISTED = 5000
MAX_SHOWN = 256_000  # bytes, of a file that is shown
_ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
_JUNK = ("__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini")


@dataclass(frozen=True, slots=True)
class Entry:
    name: str
    folder: bool
    link: bool
    size: int
    changed: datetime


def check_part(name: str) -> str:
    """The name of one file or folder."""
    if name in ("", ".", "..") or "/" in name or "\\" in name or not name.isprintable():
        raise ValueError(f"{name[:80]!r} cannot be the name of a file.")
    if len(name.encode("utf-8", "replace")) > 200:
        raise ValueError(f"{name[:80]!r} is too long.")
    if name.startswith(".majakka-"):
        raise ValueError("Names that start with .majakka- are for Majakka itself.")
    return name


def check_folder(path: str) -> str:
    """A folder in the site, relative to its top: "" is the top itself."""
    parts = [check_part(p) for p in path.strip("/").split("/")] if path.strip("/") else []
    if len(parts) > 40:
        raise ValueError("The folder is too deep.")
    return "/".join(parts)


# ---------------------------------------------------------------- what was uploaded
class _Files:
    def __init__(self) -> None:
        self.found: dict[str, bytes] = {}
        self.size = 0

    def add(self, name: str, data: bytes) -> None:
        path = check_folder(name.replace("\\", "/").removeprefix("./"))
        if not path:
            raise ValueError("A file has no name.")
        if any(p in _JUNK for p in path.split("/")):
            return
        self.size += len(data) - len(self.found.get(path, b""))
        self.found[path] = data
        if len(self.found) > MAX_FILES:
            raise ValueError(f"At most {MAX_FILES} files at a time.")
        self.left()

    def left(self) -> int:
        if self.size > MAX_UNPACKED:
            raise ValueError(f"The files are larger than {MAX_UNPACKED // 1_000_000} MB together.")
        return MAX_UNPACKED - self.size

    def check_places(self) -> None:
        for path in self.found:
            parts = path.split("/")
            for n in range(1, len(parts)):
                if (above := "/".join(parts[:n])) in self.found:
                    raise ValueError(f"{above!r} is both a file and a folder.")


def is_archive(name: str) -> bool:
    return name.lower().endswith(_ARCHIVES)


def _unpack(file: UploadedFile, into: _Files) -> None:
    for name, data in _zip(file, into) if file.name.lower().endswith(".zip") else _tar(file, into):
        into.add(name, data)


def _zip(file: UploadedFile, into: _Files) -> Iterator[tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(file.data)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(f"{info.filename[:80]!r} is a link. Only files can be uploaded.")
            # What it says about its size may not be true: read no more than there is room for.
            left = into.left()
            with z.open(info) as f:
                data = f.read(left + 1)
            yield info.filename, data


def _tar(file: UploadedFile, into: _Files) -> Iterator[tuple[str, bytes]]:
    with tarfile.open(fileobj=io.BytesIO(file.data), mode="r:*") as t:
        for info in t:
            if info.isdir():
                continue
            if not info.isreg():
                raise ValueError(f"{info.name[:80]!r} is a link. Only files can be uploaded.")
            left = into.left()
            f = t.extractfile(info)
            if f is not None:
                yield info.name, f.read(left + 1)


def pack(files: Sequence[UploadedFile], *, unpack: bool, top: bool) -> tuple[bytes, int]:
    """A tar archive of the uploaded files, and how many are in it. ``unpack``: put in what is in
    archives, not the archives themselves. ``top``: it is for the top of the site, so if all is in
    one folder with an index.html, as archives often have it, that folder is left out. Raises
    ValueError with a message for the user."""
    into = _Files()
    for f in files:
        name = f.name.replace("\\", "/").rsplit("/", 1)[-1]
        if not (unpack and is_archive(name)):
            into.add(name, f.data)
            continue
        try:
            _unpack(f, into)
        except (
            zipfile.BadZipFile,
            tarfile.TarError,
            zlib.error,
            lzma.LZMAError,
            EOFError,
            OSError,
        ) as exc:
            raise ValueError(f"{name} is not an archive that can be read, or damaged.") from exc
        except (RuntimeError, NotImplementedError) as exc:  # with a password, or a rare method
            raise ValueError(f"{name} has a password, or cannot be unpacked.") from exc
    into.check_places()
    found = into.found
    if not found:
        raise ValueError("There are no files in it.")
    folders = {p.partition("/")[0] for p in found if "/" in p}
    if top and len(folders) == 1 and all("/" in p for p in found):
        folder = folders.pop()
        if {f"{folder}/index.html", f"{folder}/index.htm"} & found.keys():
            found = {p.removeprefix(f"{folder}/"): data for p, data in found.items()}
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as t:
        made: set[str] = set()
        for path, data in sorted(found.items()):
            parts = path.split("/")
            for n in range(1, len(parts)):
                if (above := "/".join(parts[:n])) not in made:
                    made.add(above)
                    folder_info = tarfile.TarInfo(above)
                    folder_info.type, folder_info.mode = tarfile.DIRTYPE, 0o755
                    t.addfile(folder_info)
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(data), 0o644
            info.mtime = int(datetime.now(UTC).timestamp())
            t.addfile(info, io.BytesIO(data))
    return out.getvalue(), len(found)


# ---------------------------------------------------------------- on the host
def _enter(root: str | Spot, folder: str) -> str:
    """Go to the folder, unless a link in it leads out of the site, or out of what a container has
    from the host."""
    q, spot = shlex.quote, _spot(root)
    where = f"{spot.path}/{folder}" if folder else spot.path
    limit = (
        f'all=$(realpath -e -- {q(spot.within)}) && case "$real/" in "$all"/*) ;; '
        "*) echo @@gone; exit 0;; esac; "
        if spot.within
        else ""
    )
    return (
        f"{spot.guard}"
        "LC_ALL=C; export LC_ALL; umask 022; "
        "fail() { printf '@@failed %s\\n' \"$1\"; exit 0; }; "
        f"real=$(realpath -e -- {q(spot.path)}) && dest=$(realpath -e -- {q(where)}) && "
        '[ -d "$dest" ] || { echo @@gone; exit 0; }; '
        'case "$dest/" in "$real"/*) ;; *) echo @@gone; exit 0;; esac; '
        + limit
        + 'cd -- "$dest" || { echo @@gone; exit 0; }; '
    )


def _spot(root: str | Spot) -> Spot:
    return root if isinstance(root, Spot) else Spot(root)


def list_command(root: str | Spot, folder: str) -> str:
    return (
        f"{_enter(root, folder)}echo @@files; find . -mindepth 1 -maxdepth 1 "
        "! -name '.majakka-*' -printf '%y\\t%s\\t%T@\\t%f\\0' "
        f"| head -z -n {MAX_LISTED + 1} | base64 | tr -d '\\n'; echo; echo @@done"
    )


def read_command(root: str | Spot, folder: str, name: str) -> str:
    """One file, if it is not a link."""
    file = shlex.quote(f"./{name}")
    return (
        f"{_enter(root, folder)}[ -f {file} ] && [ ! -L {file} ] || {{ echo @@gone; exit 0; }}; "
        f"echo @@text; head -c {MAX_SHOWN + 1} -- {file} | base64 | tr -d '\\n'; echo; echo @@done"
    )


def parse_text(output: str) -> str:
    """Raises ValueError with a message for the user."""
    if "@@done" not in output or "@@gone" in output or "@@replaced" in output:
        raise ValueError("This file is no longer there, or cannot be read.")
    data = base64.b64decode(output.partition("@@text\n")[2].partition("\n@@done")[0])
    if len(data) > MAX_SHOWN:
        raise ValueError(f"This file is larger than {MAX_SHOWN // 1000} KB, so it is not shown.")
    try:
        text = data.decode()
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text:
        raise ValueError("This file is not text, such as a picture.")
    return text


def parse_list(output: str) -> list[Entry] | None:
    """None if there is no such folder. Raises ValueError."""
    if "@@gone" in output or "@@replaced" in output:
        return None
    _, found, rest = output.partition("@@files\n")
    text, done, _ = rest.partition("\n@@done")
    if not found or not done:
        raise ValueError("The answer of the host is not complete.")
    entries = []
    for item in base64.b64decode(text).decode("utf-8", "replace").split("\0"):
        if item.count("\t") < 3:
            continue
        kind, size, changed, name = item.split("\t", 3)
        at = datetime.fromtimestamp(int(float(changed)), UTC)
        entries.append(Entry(name, kind == "d", kind == "l", int(size), at))
    return sorted(entries, key=lambda e: (not e.folder, e.name.lower()))


def upload_command(root: str | Spot, folder: str, replace: bool) -> str:
    """Reads the archive from stdin. Links in the site that lead elsewhere are not followed, and
    files get the owner of the folder they are in."""
    others = "find . -mindepth 1 -maxdepth 1 ! -name '.majakka-*'"
    # "find -exec" does not say whether each move worked, so look at what is left. Nothing is
    # removed before all that was there is safe in $old, and it goes back if anything fails.
    back = 'find "$old" -mindepth 1 -maxdepth 1 -exec mv {} ./ \\;; rmdir "$old"; '
    into = (
        "old=$(mktemp -d ./.majakka-old-XXXXXX) || fail 'cannot write there'; "
        f'{others} -exec mv {{}} "$old"/ \\; ; '
        f'if [ -n "$({others})" ]; then {back}'
        "fail 'some of the old files cannot be moved, so nothing was changed'; fi; "
        'find "$new" -mindepth 1 -maxdepth 1 -exec mv {} ./ \\; ; '
        f'if [ -n "$(ls -A "$new")" ]; then {others} -exec rm -rf {{}} +; {back}'
        "fail 'the files could not be put in place, so nothing was changed'; fi; "
        'rm -rf "$old"; '
        if replace
        else '(cd "$new" && find . -mindepth 1 -type d) | while IFS= read -r d; do '
        '[ -d "$d" ] || { mkdir "$d" && chown "$own" "$d"; } || exit 1; done && '
        '(cd "$new" && find . -type f) | while IFS= read -r f; do '
        'mv -f "$new/$f" "$f" || exit 1; done || fail \'some files could not be written\'; '
    )
    return (
        f"{_enter(root, folder)}trap '' HUP PIPE; "
        "new=$(mktemp -d ./.majakka-new-XXXXXX) || fail 'cannot write there'; "
        "trap 'rm -rf \"$new\"' EXIT; "
        'said=$(tar -x -C "$new" -f - 2>&1) || fail "$(printf %s "$said" | tail -n 1)"; '
        'own=$(stat -c %u:%g .); chown -R "$own" "$new"; '
        # A folder where a link or a file is, or the other way round.
        + (
            ""
            if replace
            else 'wrong=$( (cd "$new" && find . -mindepth 1 -type d) | while IFS= read -r d; do '
            'if [ -L "$d" ] || { [ -e "$d" ] && [ ! -d "$d" ]; }; then echo "$d"; break; fi; done; '
            '(cd "$new" && find . -type f) | while IFS= read -r f; do '
            'if [ -d "$f" ]; then echo "$f"; break; fi; done ); '
            '[ -z "$wrong" ] || fail "$(printf %s "$wrong" | head -n 1) is there already, and is '
            'something else"; '
        )
        + into
        # Not for a container: its folders have a label of their own.
        + (
            ""
            if _spot(root).within
            else "if command -v restorecon >/dev/null; then restorecon -R . >/dev/null 2>&1; fi; "
        )
        + "echo @@done"
    )


def delete_command(root: str | Spot, folder: str, names: list[str]) -> str:
    gone = " ".join(shlex.quote(f"./{n}") for n in names)
    return f"{_enter(root, folder)}rm -rf -- {gone} 2>&1 && echo @@done"


def folder_command(root: str | Spot, folder: str, name: str) -> str:
    new = shlex.quote(f"./{name}")
    return (
        f"{_enter(root, folder)}[ ! -e {new} ] && [ ! -L {new} ] || fail 'the name is taken'; "
        f'mkdir {new} && chown "$(stat -c %u:%g .)" {new} && echo @@done'
    )


def rename_command(root: str | Spot, folder: str, old: str, new: str) -> str:
    before, after = shlex.quote(f"./{old}"), shlex.quote(f"./{new}")
    return (
        f"{_enter(root, folder)}[ -e {before} ] || [ -L {before} ] || fail 'it is gone'; "
        f"[ ! -e {after} ] && [ ! -L {after} ] || fail 'the name is taken'; "
        f"mv -T {before} {after} 2>&1 && echo @@done"
    )


def remove_root_command(root: str | Spot) -> str:
    """All files of a site that is deleted. Not through a link: only that would be removed."""
    spot = _spot(root)
    path = shlex.quote(spot.path)
    enter = _enter(root, "") + "cd /; " if spot.within else ""
    return f"{enter}[ -d {path} ] && [ ! -L {path} ] && rm -rf -- {path} 2>&1; echo @@done"


def failure(output: str, what: str) -> str:
    """Why a change of files did not work, or an empty text if it did."""
    if "@@replaced" in output:
        return "The container is another one now. Read nginx again."
    if "@@gone" in output:
        return "The folder is no longer there, or leads out of the site."
    if "@@failed " in output:
        said = output.partition("@@failed ")[2].splitlines()
        return f"{what}: {said[0][:300] if said else ''}."
    if "@@done" not in output:
        said = output.strip().splitlines()
        return f"{what}: {said[-1][:300] if said else 'no reason given'}."
    return ""
