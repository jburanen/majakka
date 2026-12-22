"""What is on a host: reading it with the tools of dpkg and apt, and keeping it."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable
from datetime import datetime
from itertools import zip_longest
from typing import Literal, NamedTuple

from pydantic import BaseModel, Field

from majakka.core.models import PendingUpdate, UpdateSeverity

# C.UTF-8: never translated, so that the output can be read.
LOCALE = "LC_ALL=C.UTF-8"
# The names that apt takes. Not all that Debian allows: "name-" means "remove name" to apt.
SAFE_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.\-]*[a-z0-9+.](:[a-z0-9\-]*[a-z0-9])?$")
_UPGRADABLE = re.compile(
    r"^(?P<pkg>[^/\s]+)/(?P<suite>\S+)\s+(?P<new>\S+)\s+(?P<arch>\S+)\s+"
    r"\[upgradable from: (?P<old>[^\]]+)\]"
)
_PLANNED = re.compile(r"^(?:Remv|Purg) (\S+)", re.MULTILINE)
_NUMBERS = re.compile(r"^\d+(?:\.\d+)*")
_SUMMARY = re.compile(r"^\d+ upgraded, \d+ newly installed, .*$", re.MULTILINE)

# Needs no root. Each part starts with a line "@@<name>". Ubuntu Pro: its client keeps that
# file while the host is attached. Asking "pro status" takes seconds, and needs a home.
_FIELDS = (
    "${Package}",
    "${Architecture}",
    "${Version}",
    "${db:Status-Status}",
    "${Installed-Size}",
    "${binary:Summary}",
)
_SOURCE = ("${Package}", "${Architecture}", "${source:Package}", "${source:Version}")
_READ = f"""
export {LOCALE}
command -v apt-get >/dev/null && command -v dpkg-query >/dev/null ||
  {{ echo "This host does not have apt." >&2; exit 3; }}
echo @@arch; dpkg --print-architecture || exit 4
echo @@packages; dpkg-query -W -f='{"\\t".join(_FIELDS)}\\n' || exit 4
echo @@sources; dpkg-query -W -f='{"\\t".join(_SOURCE)}\\n'
echo @@auto; apt-mark showauto
echo @@updates; apt list --upgradable 2>/dev/null
echo @@unneeded; apt-get -s autoremove 2>/dev/null
echo @@reboot; [ ! -e /var/run/reboot-required ] || echo yes
echo @@pro; [ -e /var/lib/ubuntu-advantage/machine-token.json ] && echo on || echo off
echo @@end
"""
READ_COMMAND = f"sh -c {shlex.quote(_READ)}"


class Package(NamedTuple):
    name: str  # with ":<architecture>" if that is not the host's own
    version: str
    auto: bool  # installed because another package needs it
    size: int  # KiB
    summary: str


class HostState(BaseModel):
    """What was read from a host. Goes in the cache as JSON."""

    address: str  # another address can be another machine
    read_at: datetime
    checked_at: datetime | None = None  # when the package lists were last refreshed
    packages: list[Package] = Field(default_factory=list)
    updates: list[PendingUpdate] = Field(default_factory=list)
    unneeded: list[str] = Field(default_factory=list)
    reboot_required: bool = False
    pro: Literal["", "on", "off"] = ""  # Ubuntu Pro. Says nothing about other systems

    def versions(self) -> dict[str, str]:
        return {p.name: p.version for p in self.packages}

    @property
    def security(self) -> list[PendingUpdate]:
        return [u for u in self.updates if u.severity is UpdateSeverity.SECURITY]


def parse(output: str, address: str, read_at: datetime, checked_at: datetime | None) -> HostState:
    """What READ_COMMAND printed."""
    parts: dict[str, list[str]] = {}
    current: list[str] = []
    for line in output.split("\n"):
        if line.startswith("@@"):
            current = parts.setdefault(line[2:].strip(), [])
        elif line.strip():
            current.append(line)
    if "end" not in parts or not parts["arch"]:
        raise RuntimeError("the list of packages is incomplete")
    native = parts["arch"][0].strip()

    def full(name: str, arch: str) -> str:
        return name if arch in (native, "all") else f"{name}:{arch}"

    auto = {n.strip().removesuffix(f":{native}") for n in parts["auto"]}
    packages = []
    for line in parts["packages"]:
        fields = line.split("\t", 5)
        if len(fields) != 6 or fields[3] != "installed":
            continue  # such as removed, with its configuration files still there
        name = full(fields[0], fields[1])
        size = int(fields[4]) if fields[4].isdecimal() else 0
        packages.append(Package(name, fields[2], name in auto, size, fields[5].strip()))
    # Several packages can be made from one source, with a version of its own.
    sources = {}
    for line in parts.get("sources", []):
        fields = line.strip().split("\t")
        if len(fields) == 4:
            sources[full(fields[0], fields[1])] = {
                "source": fields[2],
                "source_version": fields[3],
            }
    updates = []
    for line in parts["updates"]:
        if not (m := _UPGRADABLE.match(line)):
            continue
        # "noble-security", or "stable-updates,stable-security"
        security = "security" in m["suite"]
        updates.append(
            PendingUpdate(
                package=(name := full(m["pkg"], m["arch"])),
                current_version=m["old"],
                available_version=m["new"],
                severity=UpdateSeverity.SECURITY if security else UpdateSeverity.UNKNOWN,
                metadata={"suite": m["suite"], **sources.get(name, {})},
            )
        )
    pro = [line.strip() for line in parts.get("pro", [])]
    return HostState(
        address=address,
        read_at=read_at,
        checked_at=checked_at,
        packages=sorted(packages),
        updates=sorted(updates, key=lambda u: u.package),
        unneeded=removals("\n".join(parts["unneeded"])),
        reboot_required=bool(parts["reboot"]),
        pro="on" if pro == ["on"] else "off" if pro == ["off"] else "",
    )


# Where the changelog of the new version of each package is, as apt knows it from the Release
# file of its repository. It only prints the address: nothing is downloaded.
_CHANGELOGS = r"""
for p in "$@"; do
  u=$(timeout 10 apt-get changelog --print-uris "$p" 2>/dev/null </dev/null | head -n 1)
  [ -z "$u" ] || printf '%s %s\n' "$p" "$u"
done
"""
MAX_CHANGELOGS = 300  # packages at once


def changelog_command(names: Iterable[str]) -> str:
    return f"{LOCALE} sh -c {shlex.quote(_CHANGELOGS)} sh {quoted(names)}"


def parse_changelogs(output: str) -> dict[str, str]:
    """Package -> the address of its changelog. Only those on the web."""
    found = {}
    for line in output.splitlines():
        name, _, address = line.strip().partition(" ")
        address = address.strip().strip("'\"")
        if SAFE_PACKAGE.match(name) and re.match(r"^https?://[^\s'\"<>]+$", address):
            found[name] = address
    return found


def size(update: PendingUpdate) -> str:
    """How far an update goes: major, minor, patch, or other if the versions don't say.

    Looks at the version of the software itself. If that stays the same, the distribution
    has patched it, which is how most security updates are made."""
    versions = (update.current_version or "", update.available_version or "")
    (old_epoch, old), (new_epoch, new) = (v.rpartition(":")[::2] for v in versions)
    if not old or not new or (old_epoch or "0") != (new_epoch or "0"):
        return "other"  # a new epoch: the numbering has changed
    old, new = (v.rpartition("-")[0] or v for v in (old, new))
    if old == new:
        return "patch"
    before, after = _NUMBERS.match(old), _NUMBERS.match(new)
    if not before or not after:
        return "other"
    a, b = ([int(n) for n in m[0].split(".")] for m in (before, after))
    if a[0] >= 1000 or b[0] >= 1000:
        return "other"  # a date, such as 2025b or 20240203
    pairs = enumerate(zip_longest(a, b, fillvalue=0))
    first = next((i for i, (x, y) in pairs if x != y), 2)
    return ("major", "minor")[first] if first < 2 else "patch"


def removals(simulation: str) -> list[str]:
    """The packages that ``apt-get -s`` says it would remove."""
    return sorted(set(_PLANNED.findall(simulation)))


def summary(output: str) -> str:
    """apt's own count of what it did, such as "2 upgraded, 0 newly installed, ..."."""
    found = _SUMMARY.findall(output)
    return str(found[-1]).strip() if found else ""


def package_names(text: str) -> list[str]:
    """From "curl, htop jq" or one per line. Raises ValueError for what is not a name."""
    names = list(dict.fromkeys(text.replace(",", " ").split()))
    if bad := [n[:60] for n in names if not SAFE_PACKAGE.match(n)]:
        raise ValueError(f"Not valid as a package name: {', '.join(bad[:5])}")
    return names


def quoted(words: Iterable[str]) -> str:
    return " ".join(shlex.quote(w) for w in words)


class Found(NamedTuple):
    """A package that matches a search."""

    name: str
    summary: str


def parse_search(output: str, words: list[str]) -> list[Found]:
    """What ``apt-cache search`` printed, with the best matches first."""
    found = set()
    for line in output.splitlines():
        name, separator, text = line.partition(" - ")
        if separator and SAFE_PACKAGE.match(name):
            found.add(Found(name, text.strip()))
    lower = [w.lower() for w in words]

    def rank(f: Found) -> tuple[int, int, str]:
        if f.name in lower:
            return (0, 0, f.name)
        if f.name.startswith(lower[0]):
            return (1, len(f.name), f.name)
        return (2 if all(w in f.name for w in lower) else 3, 0, f.name)

    return sorted(found, key=rank)


def parse_policy(output: str) -> dict[str, tuple[str, str]]:
    """What ``apt-cache policy`` printed: package -> installed and candidate version, or ""."""
    found: dict[str, tuple[str, str]] = {}
    name = installed = ""
    for line in output.splitlines():
        if line and not line[0].isspace():
            name, installed = line.rstrip(":"), ""
        elif line.startswith(("  Installed: ", "  Candidate: ")):
            version = line.split(": ", 1)[1].strip().replace("(none)", "")
            if line.startswith("  Installed"):
                installed = version
            else:
                found[name] = (installed, version)
    return found
