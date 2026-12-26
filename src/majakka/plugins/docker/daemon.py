"""Where Docker sends the logs of containers: the log driver in /etc/docker/daemon.json.

Only the keys about logs are read and changed. The rest of the file can hold secrets, such as the
password of a proxy: it stays as it is, and is never kept or shown.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import shlex
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel

PATH = "/etc/docker/daemon.json"
BACKUP = f"{PATH}.majakka-backup"  # what was there before the last change by Majakka
SYSLOG = "syslog"
OFF = "off"
PROTOCOLS = {"udp": "UDP", "tcp": "TCP", "tcp+tls": "TLS"}
FORMATS = {
    "rfc5424": "RFC 5424",
    "rfc5424micro": "RFC 5424, with microseconds",
    "rfc3164": "RFC 3164 (older)",
}
FACILITIES = (
    *("kern", "user", "mail", "daemon", "auth", "syslog", "lpr", "news", "uucp", "cron"),
    *("authpriv", "ftp", *(f"local{n}" for n in range(8))),
)
PORT = 514
TAG = "{{.Name}}"  # Docker's own is the start of the container's id, which says little
_SERVER = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*)$"
)
_TAG = re.compile(r"^[\x20-\x7e]{1,200}$")
# Docker refuses to create containers if the driver gets an option that it does not know.
_ANY_DRIVER = re.compile(r"^(mode|max-buffer-size|cache-[a-z-]+)$")
_SYSLOG_OPTION = re.compile(r"^(syslog-[a-z-]+|tag|labels|labels-regex|env|env-regex)$")
# Options of dockerd that clash with the same ones in the file, so that Docker does not start.
_FLAG = re.compile(r"(?:^|\s)--(log-driver|log-opt|config-file)[=\s]+(\S+)")
_LOCAL_FILES = ("json-file", "local")  # their options are no secrets, so they can be kept

# For the command that reads a host. Not as root, so the file may be unreadable.
READ = (
    "echo @@log_driver; docker info --format "
    "'{{.LoggingDriver}}\t{{.LiveRestoreEnabled}}\t{{json .SecurityOptions}}' 2>/dev/null; "
    "echo @@dockerd; for p in $(pidof dockerd 2>/dev/null); do "
    "tr '\\0' ' ' < /proc/$p/cmdline 2>/dev/null; echo; done; "
    f"echo @@daemon; if [ -r {PATH} ]; then base64 < {PATH} | tr -d '\\n'; echo; "
    f"elif [ -e {PATH} ]; then echo -; fi; "
)


class Logging(BaseModel):
    """How a host logs, without anything else that is in its file."""

    driver: str = ""  # what Docker uses now
    live_restore: bool = False  # containers go on while Docker restarts
    blocked: str = ""  # why Majakka cannot change it
    known: bool = True  # False: the file could not be read
    file_driver: str = ""  # what the file says; empty if it says nothing
    protocol: str = "udp"
    server: str = ""
    port: int = PORT
    facility: str = "daemon"
    format: str = "rfc5424"
    tag: str = TAG

    @property
    def pending(self) -> bool:
        """The file says something else than what Docker uses: it was not restarted since."""
        wanted = self.file_driver or ("json-file" if self.driver == SYSLOG else self.driver)
        return self.known and bool(self.driver) and wanted != self.driver


class Wanted(BaseModel):
    """What the form asks for."""

    on: bool
    protocol: str = "udp"
    server: str = ""
    port: int = PORT
    facility: str = "daemon"
    format: str = "rfc5424"
    tag: str = TAG


def check(inputs: dict[str, Any]) -> Wanted:
    """Raises ValueError with a message for the user."""
    if inputs.get("logs") != SYSLOG:
        return Wanted(on=False)
    server = str(inputs.get("server") or "").strip().strip("[]")
    if not server:
        raise ValueError("Give the syslog server.")
    if not _SERVER.match(server):
        raise ValueError(f"Not the name or address of a server: {server[:80]!r}.")
    try:
        port = int(inputs.get("port") or PORT)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("The port is a number from 1 to 65535.")
    tag = str(inputs.get("tag") or "").strip() or TAG
    if not _TAG.match(tag):
        raise ValueError("The tag can have up to 200 plain characters.")
    wanted = Wanted(
        on=True,
        protocol=str(inputs.get("protocol") or "udp"),
        server=server,
        port=port,
        facility=str(inputs.get("facility") or "daemon"),
        format=str(inputs.get("format") or "rfc5424"),
        tag=tag,
    )
    if (
        wanted.protocol not in PROTOCOLS
        or wanted.facility not in FACILITIES
        or wanted.format not in FORMATS
    ):
        raise ValueError("Choose the protocol, facility and format from the lists.")
    return wanted


def load(text: str) -> dict[str, Any]:
    """The file, or {} if it is empty or not there. Raises ValueError with a message, which has
    nothing of the file in it."""
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("log-opts", {}), dict):
        raise ValueError(f"{PATH} is not as Docker expects it. Correct it on the host first.")
    return data


def _file(section: str) -> tuple[str, bool]:
    """The text of the file in what READ printed, and whether it could be read."""
    if section.strip() == "-":
        return "", False
    try:
        return base64.b64decode(section.strip(), validate=True).decode(), True
    except (binascii.Error, UnicodeDecodeError):
        return "", False


def _blocked(security: str, commands: str) -> str:
    if "rootless" in security:
        return "Docker runs without root on this host, so its settings are not in the usual file."
    for flag, value in _FLAG.findall(commands):
        if flag != "config-file":
            return (
                f"Docker is started with --{flag} on this host, which clashes with the file. "
                "Remove it from the service first."
            )
        if value != PATH:
            return f"Docker reads its settings from another file on this host: {value[:200]}"
    return ""


def parse(parts: dict[str, str]) -> Logging | None:
    """From the sections that READ printed. None if they are not there."""
    if "daemon" not in parts:
        return None
    driver, live, security = [*parts.get("log_driver", "").split("\t"), "", "", ""][:3]
    found = Logging(
        driver=driver.strip(),
        live_restore=live.strip() == "true",
        blocked=_blocked(security, parts.get("dockerd", "")),
    )
    text, found.known = _file(parts["daemon"])
    try:
        data = load(text)
    except ValueError as exc:
        found.blocked = found.blocked or str(exc)
        return found
    found.file_driver = str(data.get("log-driver") or "")
    if found.file_driver != SYSLOG:
        return found
    options = {str(k): str(v) for k, v in data.get("log-opts", {}).items()}
    try:
        address = urlsplit(options.get("syslog-address", ""))
        if address.scheme in PROTOCOLS:
            found.protocol = address.scheme
            found.server, found.port = address.hostname or "", address.port or PORT
    except ValueError:
        pass
    if options.get("syslog-facility") in FACILITIES:
        found.facility = options["syslog-facility"]
    if options.get("syslog-format") in FORMATS:
        found.format = options["syslog-format"]
    found.tag = options.get("tag") or TAG
    return found


def content(parts: dict[str, str]) -> str:
    """The text of the file, to change it. Raises ValueError if it cannot be read."""
    text, known = _file(parts.get("daemon", "-"))
    if not known:
        raise ValueError(f"Cannot read {PATH}.")
    return text


def before(text: str) -> dict[str, Any]:
    """What the file says about logs before syslog, to go back to it later. Only for logs in
    files: the options of other drivers can be secrets, such as a token."""
    data = load(text)
    driver = data.get("log-driver")
    if driver not in (None, *_LOCAL_FILES):
        return {}
    return {k: data[k] for k in ("log-driver", "log-opts") if k in data}


def change(text: str, wanted: Wanted, back: dict[str, Any]) -> tuple[str, list[str]]:
    """The file with the logs as wanted, and the options that syslog cannot have and that are
    gone. ``back``: what before() gave when syslog was turned on. The same text if there is
    nothing to change. Raises ValueError with a message."""
    data = load(text)
    was = json.dumps(data)
    options = dict(data.get("log-opts", {}))
    dropped: list[str] = []
    if wanted.on:
        kept = {k: v for k, v in options.items() if _ANY_DRIVER.match(k) or _SYSLOG_OPTION.match(k)}
        dropped = [k for k in options if k not in kept]
        server = f"[{wanted.server}]" if ":" in wanted.server else wanted.server
        data["log-driver"] = SYSLOG
        data["log-opts"] = kept | {
            "syslog-address": f"{wanted.protocol}://{server}:{wanted.port}",
            "syslog-facility": wanted.facility,
            "syslog-format": wanted.format,
            "tag": wanted.tag,
        }
        if wanted.protocol != "tcp+tls":
            for k in [k for k in data["log-opts"] if k.startswith("syslog-tls-")]:
                del data["log-opts"][k]
    elif data.get("log-driver") == SYSLOG:
        for key in ("log-driver", "log-opts"):
            data.pop(key, None)
        data |= back
    if json.dumps(data) == was:
        return text, []
    indent = re.search(r'^([ \t]+)"', text, re.M)
    new = json.dumps(data, indent=indent[1] if indent else 2, ensure_ascii=False)
    return new + "\n", dropped


def write_command(text: str) -> str:
    """Write the file, as root: only if Docker accepts it, and with a copy of the old one."""
    data = base64.b64encode(text.encode()).decode()
    return (
        "set -e; umask 022; mkdir -p /etc/docker; "
        "tmp=$(mktemp /etc/docker/.majakka-XXXXXX); trap 'rm -f \"$tmp\"' EXIT; "
        f'printf %s {shlex.quote(data)} | base64 -d > "$tmp"; '
        # Docker has --validate since version 23.
        "if command -v dockerd >/dev/null && dockerd --help 2>/dev/null | grep -q -- --validate; "
        'then said=$(dockerd --validate --config-file="$tmp" 2>&1) '
        '|| { echo "$said"; echo @@invalid; exit 3; }; fi; '
        f"if [ -e {PATH} ]; then cp -p {PATH} {BACKUP}; else rm -f {BACKUP}; fi; "
        f'cat "$tmp" > {PATH}'
    )


def restart_command(undo: bool) -> str:
    """Restart Docker, as root. ``undo``: if it does not start, put the old file back, which
    write_command() just kept, and start it with that."""
    back = (
        f"if [ -e {BACKUP} ]; then cat {BACKUP} > {PATH}; else rm -f {PATH}; fi; "
        "command -v systemctl >/dev/null && systemctl reset-failed docker 2>/dev/null; "
        "again && echo @@restored; "
        if undo
        else ""
    )
    return (
        "again() { if command -v systemctl >/dev/null; then systemctl restart docker; "
        "else service docker restart; fi && docker version >/dev/null; }; "
        f"again && exit 0; {back}exit 5"
    )
