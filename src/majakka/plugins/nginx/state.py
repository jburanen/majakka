"""What is known about nginx on a host, and the commands that read and change it.

A change is one script: it checks that no file changed meanwhile, writes, and lets nginx test the
result. If nginx refuses it, everything is put back, and only a good configuration is loaded.
"""

from __future__ import annotations

import base64
import binascii
import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from .conf import ConfError, Directive, parse, servers
from .model import ACCESS, ACME, BASE, CERTS, Access, Site, check_root, digest, read_spec
from .model import Host as Traits

SITES, ENABLED, CONF_D = (
    "/etc/nginx/sites-available",
    "/etc/nginx/sites-enabled",
    "/etc/nginx/conf.d",
)
MAIN = "/etc/nginx/nginx.conf"
OFF = ".disabled"  # after the name of a file in conf.d that nginx is not to load
MAX_FILE = 262_144
_PATHS = "PATH=$PATH:/usr/sbin:/sbin:/usr/local/sbin; export PATH LC_ALL=C; "
_INCLUDE = re.compile(rf"{re.escape(ACCESS)}/([a-z0-9._-]+)\.conf")
_MARK = "  # from Majakka"

# Files are in base64, so that nothing in them can look like the next section.
READ_COMMAND = (
    _PATHS + "if ! command -v nginx >/dev/null; then echo @@missing; echo @@end; exit 0; fi; "
    "echo @@version; nginx -v 2>&1; "
    "echo @@running; if pgrep -x nginx >/dev/null 2>&1 || "
    "systemctl is-active -q nginx 2>/dev/null; then echo yes; fi; "
    "echo @@test; nginx -t 2>&1 | tail -n 20; "
    "echo @@ipv6; [ -e /proc/net/if_inet6 ] && echo yes; "
    "echo @@certbot; command -v certbot; "
    "echo @@renews; { systemctl is-active -q certbot.timer || "
    "systemctl is-active -q certbot-renew.timer || "
    "systemctl is-active -q snap.certbot.renew.timer || "
    "{ [ ! -d /run/systemd/system ] && [ -e /etc/cron.d/certbot ]; }; } "
    "2>/dev/null && echo yes; "
    f"echo @@layout; [ -d {SITES} ] && [ -d {ENABLED} ] && echo sites; "
    f'echo @@links; for f in {ENABLED}/*; do [ -L "$f" ] && [ -e "$f" ] && '
    'printf \'%s\\t%s\\n\' "$f" "$(readlink -f "$f")"; done; '
    f"for f in {MAIN} {SITES}/* {ENABLED}/* {CONF_D}/*.conf {CONF_D}/*.conf{OFF} {ACCESS}/*.conf; "
    f'do [ -f "$f" ] || continue; case "$f" in {ENABLED}/*) [ -L "$f" ] && continue;; esac; '
    f"printf '@@file %s\\n' \"$f\"; head -c {MAX_FILE} \"$f\" | base64 | tr -d '\\n'; echo; done; "
    f'for f in {ACCESS}/*.htpasswd; do [ -f "$f" ] || continue; printf \'@@users %s\\n\' "$f"; '
    'cut -d: -f1 "$f"; done; '
    f"{{ ls -d {CERTS}/*/fullchain.pem; grep -rhE '^[[:space:]]*ssl_certificate[[:space:]]' "
    f"{MAIN} {SITES} {ENABLED} {CONF_D} | awk '{{print $2}}' | tr -d ';\"'; }} 2>/dev/null "
    '| sort -u | head -n 200 | while IFS= read -r f; do case "$f" in /*) ;; *) continue;; esac; '
    '[ -f "$f" ] || continue; printf \'@@cert %s\\n\' "$f"; '
    'openssl x509 -noout -enddate -ext subjectAltName -in "$f" 2>/dev/null; done; '
    "echo @@end"
)


class Server(BaseModel):
    names: list[str] = Field(default_factory=list)
    listens: list[str] = Field(default_factory=list)
    tls: bool = False
    root: str = ""
    upstream: str = ""  # without a password that may be in it
    certificate: str = ""  # its file
    redirect: str = ""


class SiteFile(BaseModel):
    """A file with one or more server blocks, from Majakka or not."""

    path: str
    sum: str
    enabled: bool = True
    can_toggle: bool = False
    links: list[str] = Field(default_factory=list)  # in sites-enabled, that load it
    servers: list[Server] = Field(default_factory=list)
    access: list[str] = Field(default_factory=list)  # the access lists that it includes
    # Of someone else's file: some of its locations have rules of their own, which win.
    own_rules: bool = False
    spec: Site | None = None
    edited: bool = False  # from Majakka, but changed by hand since
    problem: str = ""

    @property
    def name(self) -> str:
        return self.spec.name if self.spec else self.path.rsplit("/", 1)[1].removesuffix(OFF)

    @property
    def domains(self) -> list[str]:
        found = [n for s in self.servers for n in s.names if n not in ("", "_")]
        return list(dict.fromkeys(found))

    @property
    def roots(self) -> list[str]:
        """The folders whose files Majakka may manage."""
        found = []
        for s in self.servers:
            try:
                found.append(check_root(s.root))
            except ValueError:
                continue
        return list(dict.fromkeys(found))


class AccessFile(BaseModel):
    sum: str
    spec: Access
    users: list[str] = Field(default_factory=list)
    edited: bool = False


class Certificate(BaseModel):
    path: str
    names: list[str] = Field(default_factory=list)
    expires: datetime | None = None

    @property
    def lineage(self) -> str:
        """Its name in certbot, or an empty text if it is from elsewhere."""
        found = re.fullmatch(rf"{CERTS}/([^/]+)/fullchain\.pem", self.path)
        return found[1] if found else ""


class State(BaseModel):
    address: str  # of the host this was read from
    read_at: datetime
    installed: bool = True
    version: str = ""
    running: bool = False
    ok: bool = False
    test: str = ""  # what "nginx -t" said, if it is not OK
    ipv6: bool = False
    certbot: bool = False
    renews: bool = False
    layout: Literal["sites", "conf.d"] = "conf.d"
    group: str = ""  # that the workers of nginx run as, empty: that of the user
    user: str = "nobody"
    sites: list[SiteFile] = Field(default_factory=list)
    access: list[AccessFile] = Field(default_factory=list)
    certificates: list[Certificate] = Field(default_factory=list)

    @property
    def traits(self) -> Traits:
        numbers = tuple(int(x) for x in self.version.split(".") if x.isdecimal())
        return Traits(ipv6=self.ipv6, version=numbers)

    def site(self, path: str) -> SiteFile | None:
        return next((s for s in self.sites if s.path == path), None)

    def list_(self, name: str) -> AccessFile | None:
        return next((a for a in self.access if a.spec.name == name), None)

    def uses(self, name: str) -> list[SiteFile]:
        return [s for s in self.sites if name in s.access]


# ---------------------------------------------------------------- reading
def _sections(output: str) -> list[tuple[str, str, list[str]]]:
    found: list[tuple[str, str, list[str]]] = []
    for line in output.splitlines():
        if line.startswith("@@"):
            kind, _, about = line[2:].partition(" ")
            found.append((kind, about, []))
        elif found:
            found[-1][2].append(line)
    if not found or found[-1][0] != "end":
        raise ValueError("The answer of the host is not complete.")
    return found


def _date(text: str) -> datetime | None:
    try:
        return datetime.strptime(text.strip(), "%b %d %H:%M:%S %Y GMT").replace(tzinfo=UTC)
    except ValueError:
        return None


def _locations(server: Directive) -> Iterable[Directive]:
    for d in server.block:
        if d.name in ("location", "if", "limit_except") and d.body >= 0:
            yield d
            yield from _locations(d)


def _server(d: Directive) -> Server:
    front = next((x for x in d.all("location") if x.args == ["/"]), None)
    root = d.first("root") or (front.first("root") if front else "")
    upstream = front.first("proxy_pass") if front else ""
    moved = [x for x in [*d.all("return"), *(front.all("return") if front else [])] if x.args]
    redirect = moved[0].args[-1] if moved and moved[0].args[0] in _REDIRECTS else ""
    listens = [" ".join(x.args) for x in d.all("listen")]
    return Server(
        names=[n for x in d.all("server_name") for n in x.args],
        listens=listens,
        tls=any("ssl" in x.split() or "quic" in x.split() for x in listens),
        root=root,
        upstream=re.sub(r"//[^/@]*@", "//", upstream),
        certificate=d.first("ssl_certificate"),
        redirect=redirect,
    )


_REDIRECTS = {"301", "302", "303", "307", "308"}
_RULES = {"allow", "deny", "satisfy", "auth_basic", "auth_request"}


def _site(path: str, data: bytes, links: dict[str, str]) -> SiteFile | None:
    """None for a file without sites."""
    text = data.decode("utf-8", "replace")
    site = SiteFile(path=path, sum=digest(data))
    if path.startswith(f"{SITES}/"):
        site.links = [link for link, to in links.items() if to == path]
        site.enabled, site.can_toggle = bool(site.links), True
    elif path.startswith(f"{CONF_D}/"):
        site.enabled, site.can_toggle = not path.endswith(OFF), True
    try:
        if len(data) >= MAX_FILE:
            raise ConfError("the file is too long")
        blocks = servers(parse(text))
    except ConfError as exc:
        site.problem = f"Majakka cannot read this file: {exc}."
        return site
    if not blocks:
        return None
    site.servers = [_server(b) for b in blocks]
    included = [_INCLUDE.fullmatch(d.args[0]) for b in blocks for d in b.all("include") if d.args]
    site.access = list(dict.fromkeys(m[1] for m in included if m))
    site.spec, site.edited = read_spec(Site, text)
    if site.spec is None:
        site.own_rules = any(
            d.name in _RULES for b in blocks for at in _locations(b) for d in at.block
        )
    return site


def parse_state(output: str, address: str, now: datetime) -> State:
    """Raises ValueError if the answer is not complete."""
    sections = _sections(output)
    state = State(address=address, read_at=now)
    if sections[0][0] == "missing":
        state.installed = False
        return state
    said = {kind: [x for x in lines if x.strip()] for kind, _, lines in sections}
    pairs = [x.partition("\t") for x in said.get("links", [])]
    links = {link: to for link, _, to in pairs if link.startswith(f"{ENABLED}/")}
    if found := re.search(r"nginx/([\d.]+)", " ".join(said.get("version", []))):
        state.version = found[1]
    state.running, state.ipv6 = bool(said.get("running")), bool(said.get("ipv6"))
    state.certbot, state.renews = bool(said.get("certbot")), bool(said.get("renews"))
    test = said.get("test", [])
    state.ok = any("test is successful" in x for x in test)
    state.test = "" if state.ok else "\n".join(test)[-1500:]
    state.layout = "sites" if said.get("layout") else "conf.d"
    users: dict[str, list[str]] = {}
    for kind, about, lines in sections:
        if kind == "users":
            users[about] = [x for x in lines if x]
        elif kind == "cert":
            text = "\n".join(lines)
            until = re.search(r"notAfter=(.+)", text)
            names = re.findall(r"(?:DNS|IP Address):([^\s,]+)", text)
            state.certificates.append(
                Certificate(path=about, names=names, expires=_date(until[1]) if until else None)
            )
        elif kind == "file":
            try:
                data = base64.b64decode("".join(lines), validate=True)
            except binascii.Error as exc:
                raise ValueError("The answer of the host is damaged.") from exc
            if about.startswith(f"{ACCESS}/"):
                spec, edited = read_spec(Access, data.decode("utf-8", "replace"))
                if spec:
                    state.access.append(AccessFile(sum=digest(data), spec=spec, edited=edited))
                continue
            if about == MAIN:
                _read_user(state, data.decode("utf-8", "replace"))
            if site := _site(about, data, links):
                state.sites.append(site)
    for a in state.access:
        a.users = users.get(f"{ACCESS}/{a.spec.name}.htpasswd", [])
    return state


def _read_user(state: State, text: str) -> None:
    try:
        given = next((d.args for d in parse(text) if d.name == "user"), [])
    except ConfError:
        return
    if given and all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", x) for x in given):
        state.user, state.group = given[0], given[1] if len(given) > 1 else ""


# ---------------------------------------------------------------- the list of a site not from here
def set_access(text: str, name: str) -> str:
    """The same file, in which every server that does more than redirect includes this access list,
    or none if ``name`` is empty. Raises ConfError."""
    changes: list[tuple[int, int, str]] = []
    for block in servers(parse(text)):
        for d in block.all("include"):
            if d.args and _INCLUDE.fullmatch(d.args[0]):
                start = text.rfind("\n", 0, d.start) + 1
                end = text.find("\n", d.end)
                end = len(text) if end < 0 else end + 1
                alone = not text[start : d.start].strip() and text[d.end : end].strip() in (
                    "",
                    _MARK.strip(),
                )
                changes.append((start, end, "") if alone else (d.start, d.end, ""))
        if name and not _server(block).redirect:
            line = f"\n    include {ACCESS}/{name}.conf;{_MARK}\n"
            rest = text[block.body :]
            after = len(rest) - len(rest.lstrip(" \t"))
            skip = after + 1 if rest[after : after + 1] == "\n" else 0
            changes.append((block.body, block.body + skip, line))
    for start, end, new in sorted(changes, reverse=True):
        text = text[:start] + new + text[end:]
    return text


# ---------------------------------------------------------------- changing
@dataclass(frozen=True, slots=True)
class Write:
    path: str
    text: str
    was: str = ""  # the checksum that the file must still have; empty: it must not be there


@dataclass(frozen=True, slots=True)
class Remove:
    path: str
    was: str = ""  # empty: whatever is in it


@dataclass(frozen=True, slots=True)
class Move:
    path: str
    to: str


@dataclass(frozen=True, slots=True)
class LinkTo:
    path: str
    target: str


@dataclass(frozen=True, slots=True)
class SetUser:
    """Set the password of a user in a file for auth_basic. nginx reads that for each request."""

    path: str
    user: str
    password: str


@dataclass(frozen=True, slots=True)
class RemoveUser:
    path: str
    user: str


Change = Write | Remove | Move | LinkTo | SetUser | RemoveUser


def change_command(state: State, changes: list[Change], folder: str = "") -> tuple[str, bytes]:
    """The script, and what it reads from stdin: a line in base64 for each file and password, as
    others on the host can see a command. ``folder``: make this one for a site, if it is new."""
    q = shlex.quote
    checks, saves, does, given = [], [], [], []
    touched: list[str] = []
    for c in changes:
        touched += [c.path, c.to] if isinstance(c, Move) else [c.path]
        path = q(c.path)
        if isinstance(c, Write | Remove) and c.was:
            checks.append(f"[ \"$(sha256sum < {path} | cut -d' ' -f1)\" = {q(c.was)} ] || changed")
        elif isinstance(c, Write | LinkTo):
            checks.append(f"[ ! -e {path} ] && [ ! -L {path} ] || changed")
        elif isinstance(c, Move):
            checks.append(f"[ -f {path} ] && [ ! -e {q(c.to)} ] || changed")
        if isinstance(c, Write):
            given.append(c.text.encode())
            does.append(f'line; printf %s "$x" | base64 -d > "$t/new" && put {path} 644')
        elif isinstance(c, Remove):
            does.append(f"rm -f {path}")
        elif isinstance(c, Move):
            does.append(f"mv {path} {q(c.to)}")
        elif isinstance(c, LinkTo):
            does.append(f"ln -s {q(c.target)} {path}")
        else:
            others = f"{{ [ ! -e {path} ] || awk -F: -v u={q(c.user)} '$1 != u' {path}; }}"
            if isinstance(c, SetUser):
                given.append(c.password.encode() + b"\n")
                does.append(
                    'line; h=$(printf %s "$x" | base64 -d | openssl passwd -6 -stdin) && '
                    f'[ -n "$h" ] && {others} > "$t/new" && '
                    f'printf \'%s:%s\\n\' {q(c.user)} "$h" >> "$t/new" && secret {path}'
                )
            else:
                does.append(f'{others} > "$t/new" && secret {path}')
    unique = list(dict.fromkeys(touched))
    for n, path in enumerate(unique):
        saves.append(f'if [ -e {q(path)} ] || [ -L {q(path)} ]; then cp -a {q(path)} "$t/{n}"; fi')
    back = "; ".join(
        f'rm -f {q(p)}; if [ -e "$t/{n}" ] || [ -L "$t/{n}" ]; then cp -a "$t/{n}" {q(p)}; fi'
        for n, p in enumerate(unique)
    )
    group = q(state.group) if state.group else f"$(id -gn {q(state.user)})"
    made = f"if [ ! -e {q(folder)} ]; then mkdir -p {q(folder)} || undo; fi; " if folder else ""
    script = (
        f"{_PATHS}trap '' HUP PIPE; umask 022; "
        "changed() { echo @@changed; exit 0; }; "
        # Not in /etc/nginx: a file for a moment there could be loaded.
        f"mkdir -p {ACCESS} {ACME} && chmod 755 {BASE} {ACCESS} /var/lib/majakka {ACME}; "
        "t=$(mktemp -d) || exit 1; trap 'rm -rf \"$t\"' EXIT; "
        # In place, so that the owner and rights of a file that is there stay.
        'put() { if [ -e "$1" ]; then cat "$t/new" > "$1"; else cp "$t/new" "$1" && '
        'chmod "$2" "$1"; fi; }; '
        f'secret() {{ chmod 640 "$t/new" && chgrp {group} "$t/new" && cp -p "$t/new" "$1.new" && '
        'mv -f "$1.new" "$1"; }; '
        "line() { IFS= read -r x; }; "
        + "".join(f"{c}; " for c in checks)
        + "".join(f"{s}; " for s in saves)
        + f'undo() {{ {back}; echo @@refused; tail -n 20 "$t/said"; exit 0; }}; '
        + 'touch "$t/said"; '
        + "".join(f'{{ {d}; }} 2>>"$t/said" || undo; ' for d in does)
        + 'nginx -t >>"$t/said" 2>&1 || undo; '
        + made
        + "echo @@done; if systemctl is-active -q nginx 2>/dev/null; then "
        "systemctl reload nginx 2>&1 || echo @@notloaded; "
        "elif pgrep -x nginx >/dev/null 2>&1; then nginx -s reload 2>&1 || echo @@notloaded; "
        "else echo @@stopped; fi"
    )
    return script, b"".join(base64.b64encode(x) + b"\n" for x in given)


def refusal(output: str) -> str:
    """Why nginx did not take a change, in its own words but on one line."""
    lines = [x.strip() for x in output.partition("@@refused")[2].splitlines() if x.strip()]
    errors = [x for x in lines if "[emerg]" in x or "[error]" in x]
    said = (errors or [x for x in lines if "test failed" not in x] or ["no reason given"])[0]
    return re.sub(r"^.*?\[(?:emerg|error)\]\s*(?:\d+#\d+:\s*)?", "", said)[:400]


def read_file_command(path: str) -> str:
    return f"base64 < {shlex.quote(path)} | tr -d '\\n'"


# ---------------------------------------------------------------- certbot
def certificate_command(name: str, domains: list[str], email: str, dry_run: bool) -> str:
    q = shlex.quote
    hook = "nginx -t && { systemctl reload nginx || nginx -s reload; }"
    return (
        f"{_PATHS}mkdir -p {ACME} && chmod 755 /var/lib/majakka {ACME}; "
        f"certbot certonly --non-interactive --agree-tos --webroot -w {ACME} "
        f"--cert-name {q(name)} -m {q(email)} --no-eff-email --keep-until-expiring "
        # Else certbot keeps the domains that the site no longer has.
        f"--renew-with-new-domains --deploy-hook {q(hook)} "
        + ("--dry-run " if dry_run else "")
        + " ".join(f"-d {q(d)}" for d in domains)
        + " 2>&1"
    )


def renew_command(name: str) -> str:
    return f"{_PATHS}certbot renew --non-interactive --cert-name {shlex.quote(name)} 2>&1"


RELOAD_COMMAND = (
    _PATHS + "if ! nginx -t 2>&1; then echo @@refused; nginx -t 2>&1; exit 0; fi; "
    "if systemctl is-active -q nginx 2>/dev/null; then systemctl reload nginx 2>&1; "
    "else nginx -s reload 2>&1; fi && echo @@done"
)
