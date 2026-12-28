"""What is known about nginx on a host, and the commands that read and change it.

A change is one script: it checks that no file changed meanwhile, writes, and lets nginx test the
result. If nginx refuses it, everything is put back, and only a good configuration is loaded.
"""

from __future__ import annotations

import base64
import binascii
import posixpath
import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import product
from typing import Any, Literal

from cryptography import x509
from pydantic import BaseModel, Field

from .components import ACCESS as ACCESS_KIND
from .components import KINDS
from .conf import ConfError, Directive, parse, servers
from .container import Container, Spot, find_command, parse_about
from .model import (
    ACME,
    BASE,
    CERTS,
    CONF_D_BASE,
    HTML,
    WWW,
    Access,
    check_root,
    digest,
    is_made,
    read_spec,
    users_file,
)
from .model import Host as Traits

SITES, ENABLED, CONF_D = (
    "/etc/nginx/sites-available",
    "/etc/nginx/sites-enabled",
    "/etc/nginx/conf.d",
)
MAIN = "/etc/nginx/nginx.conf"
OFF = ".disabled"  # after the name of a file in conf.d that nginx is not to load
MAX_FILE = 262_144
PATHS = "PATH=$PATH:/usr/sbin:/sbin:/usr/local/sbin; export PATH LC_ALL=C; "
_BASES = (BASE, CONF_D_BASE)
_INCLUDE = re.compile(
    rf"(?:{'|'.join(re.escape(b) for b in _BASES)})/({'|'.join(KINDS)})/([a-z0-9._-]+)\.conf"
)
MARK = "  # from Majakka"
LETSENCRYPT = "/etc/letsencrypt"

# Is there an nginx of the host itself? One in a container is another matter.
_UP = (
    'up() { for p in $(pgrep -x nginx 2>/dev/null); do [ "$(readlink /proc/$p/ns/pid)" = '
    '"$(readlink /proc/$$/ns/pid)" ] && return 0; done; return 1; }; '
)


def _look(folders: tuple[str, ...], links: str) -> str:
    """The sites, access lists and usernames. Files are in base64, so that nothing in them can look
    like the next section."""
    lists = " ".join(f"{b}/{k}/*.conf" for b in folders for k in KINDS)
    users = " ".join(f"{b}/access/*.htpasswd" for b in folders)
    return (
        "echo @@version; nginx -v 2>&1; echo @@test; nginx -t 2>&1 | tail -n 20; "
        "echo @@ipv6; [ -e /proc/net/if_inet6 ] && echo yes; "
        f"echo @@layout; [ -d {SITES} ] && [ -d {ENABLED} ] && echo sites; "
        f'echo @@links; for f in {ENABLED}/*; do [ -L "$f" ] && [ -e "$f" ] && '
        f'printf \'%s\t%s\n\' "$f" "$({links})"; done; '
        f"for f in {MAIN} {SITES}/* {ENABLED}/* {CONF_D}/*.conf {CONF_D}/*.conf{OFF} {lists}; "
        f'do [ -f "$f" ] || continue; case "$f" in {ENABLED}/*) [ -L "$f" ] && continue;; esac; '
        f"printf '@@file %s\n' \"$f\"; head -c {MAX_FILE} \"$f\" | base64 | tr -d '\n'; "
        f'echo; done; for f in {users}; do [ -f "$f" ] || continue; '
        'printf \'@@users %s\n\' "$f"; cut -d: -f1 "$f"; done; '
    )


_CERTIFICATES = (
    f"{{ ls -d {CERTS}/*/fullchain.pem; grep -rhE '^[[:space:]]*ssl_certificate[[:space:]]' "
    f"{MAIN} {SITES} {ENABLED} {CONF_D} | awk '{{print $2}}' | tr -d ';\"'; }} 2>/dev/null "
    '| sort -u | head -n 200 | while IFS= read -r f; do case "$f" in /*) ;; *) continue;; esac; '
    '[ -f "$f" ] || continue; '
)
_NATIVE = (
    "if ! command -v nginx >/dev/null; then echo @@missing; echo @@end; exit 0; fi; "
    "echo @@running; if systemctl is-active -q nginx 2>/dev/null || up; then echo yes; fi; "
    + _look((BASE,), 'readlink -f "$f"')
    + _CERTIFICATES
    + "printf '@@cert %s\n' \"$f\"; "
    'openssl x509 -noout -enddate -ext subjectAltName -in "$f" 2>/dev/null; done; '
    "echo @@end"
)
# In a container, with what small images have: no openssl, so the certificate itself is read. Only
# that: its file can have the private key too.
_INSIDE = (
    PATHS
    + "command -v nginx >/dev/null || exit 1; "
    + _look(_BASES, 'readlink "$f"')
    + _CERTIFICATES
    + "printf '@@pem %s\n' \"$f\"; "
    "awk '/BEGIN CERTIFICATE/ {p=1} p {print} /END CERTIFICATE/ {exit}' \"$f\"; done; echo @@end"
)
READ_COMMAND = (
    f"{PATHS}{_UP}echo @@host; command -v certbot >/dev/null && echo certbot; "
    # Those that need a DNS record from the user each time.
    f"for f in $(grep -ls '^authenticator = manual' {LETSENCRYPT}/renewal/*.conf 2>/dev/null); do "
    'echo "manual:$(basename "$f" .conf)"; done; '
    "{ systemctl is-active -q certbot.timer || systemctl is-active -q certbot-renew.timer || "
    "systemctl is-active -q snap.certbot.renew.timer || "
    "{ [ ! -d /run/systemd/system ] && [ -e /etc/cron.d/certbot ]; }; } "
    f"2>/dev/null && echo renews; ( {_NATIVE} ); {find_command(_INSIDE)}echo @@all"
)


class Server(BaseModel):
    names: list[str] = Field(default_factory=list)
    listens: list[str] = Field(default_factory=list)
    tls: bool = False
    root: str = ""
    upstream: str = ""  # without a password that may be in it
    certificate: str = ""  # its file
    redirect: str = ""
    access: str = ""  # the access list that it includes
    # Where it and its locations have files, and the access list there.
    files: list[tuple[str, str]] = Field(default_factory=list)


class SiteFile(BaseModel):
    """A file with one or more server blocks, from Majakka or not."""

    path: str
    sum: str
    enabled: bool = True
    can_toggle: bool = False
    links: list[str] = Field(default_factory=list)  # in sites-enabled, that load it
    servers: list[Server] = Field(default_factory=list)
    access: list[str] = Field(default_factory=list)  # the access lists of its servers
    uses: list[str] = Field(default_factory=list)  # every component in it, as "access/office"
    own_rules: bool = False  # some of its servers or locations have rules that are no component
    made: bool = False  # by Majakka
    problem: str = ""
    roots: list[str] = Field(default_factory=list)  # the folders whose files Majakka may manage
    only_inside: bool = False  # of a container, and not on the host: Majakka cannot change it

    @property
    def name(self) -> str:
        name = self.path.rsplit("/", 1)[1].removesuffix(OFF)
        return name.removesuffix(".conf") or name

    @property
    def domains(self) -> list[str]:
        found = [n for s in self.servers for n in s.names if n not in ("", "_")]
        return list(dict.fromkeys(found))


class AccessFile(BaseModel):
    sum: str
    spec: Access
    users: list[str] = Field(default_factory=list)
    edited: bool = False


class Component(BaseModel):
    """Of any kind but an access list, which has users too."""

    kind: str
    name: str
    sum: str
    spec: dict[str, Any]
    edited: bool = False


class Certificate(BaseModel):
    path: str
    names: list[str] = Field(default_factory=list)
    expires: datetime | None = None
    manual: bool = False  # certbot cannot renew it by itself: it needs a DNS record

    @property
    def lineage(self) -> str:
        """Its name in certbot, or an empty text if it is from elsewhere."""
        found = re.fullmatch(rf"{CERTS}/([^/]+)/fullchain\.pem", self.path)
        return found[1] if found else ""


class State(BaseModel):
    """One nginx: that of the host itself, or one in a container."""

    installed: bool = True
    container: Container | None = None
    problem: str = ""  # why there is nothing more, such as a container that is stopped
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
    base: str = BASE  # where the access lists are; empty: nowhere, as no folder is on the host
    sites: list[SiteFile] = Field(default_factory=list)
    access: list[AccessFile] = Field(default_factory=list)
    components: list[Component] = Field(default_factory=list)
    certificates: list[Certificate] = Field(default_factory=list)

    @property
    def traits(self) -> Traits:
        numbers = tuple(int(x) for x in self.version.split(".") if x.isdecimal())
        ports = self.container.ports if self.container else {}
        return Traits(
            ipv6=self.ipv6,
            version=numbers,
            base=self.base or BASE,
            acme=self.acme,
            ports={p: self.outside(p) for p in ports},
        )

    @property
    def acme(self) -> str:
        return f"{self.base or BASE}/acme" if self.container else ACME

    @property
    def www(self) -> str:
        """Where the folders of sites are usually; empty: nowhere, in this container."""
        if self.container is None:
            return WWW
        return next((x for x in (WWW, HTML) if self.on_host(f"{x}/x")), "")

    @property
    def shared(self) -> list[str]:
        """The folders for sites that a container has from its host."""
        mounts = self.container.mounts if self.container else []
        return [m.inside for m in mounts if m.source and not m.file and not _config(m.inside)]

    def outside(self, port: int) -> int:
        """The port that visitors use."""
        return (self.container.outside(port) if self.container else None) or port

    def on_host(self, path: str) -> Spot | None:
        return self.container.spot(path) if self.container else Spot(path)

    def spot(self, path: str) -> Spot:
        if (found := self.on_host(path)) is None:
            raise ValueError(
                f"{path} is only in the container, so it would be lost with it. Add a folder or "
                f"volume of the host for {_volume(path)} to the container first."
            )
        return found

    def is_mount(self, path: str) -> bool:
        return any(m.inside == path for m in self.container.mounts) if self.container else False

    def site(self, path: str) -> SiteFile | None:
        return next((s for s in self.sites if s.path == path), None)

    def list_(self, name: str) -> AccessFile | None:
        return next((a for a in self.access if a.spec.name == name), None)

    def component(self, kind: str, name: str) -> Component | None:
        return next((c for c in self.components if (c.kind, c.name) == (kind, name)), None)

    def names(self, kind: str) -> list[str]:
        if kind == ACCESS_KIND:
            return [a.spec.name for a in self.access]
        return [c.name for c in self.components if c.kind == kind]

    def uses(self, name: str, kind: str = ACCESS_KIND) -> list[SiteFile]:
        return [s for s in self.sites if f"{kind}/{name}" in s.uses]


class Found(BaseModel):
    """Every nginx of a host."""

    # Raise it when what is read changes: what an older version kept lacks that, and is read again.
    form: Literal[3]
    address: str  # of the host this was read from
    read_at: datetime
    places: dict[str, State]  # by the name of the container; empty: the host itself


def _config(path: str) -> bool:
    return path == "/etc" or path.startswith(
        ("/etc/", "/var/log", "/var/cache", "/run", "/var/run")
    )


def _volume(path: str) -> str:
    """What to make a volume for."""
    if path.startswith(("/etc/nginx/", "/var/www/")):
        return CONF_D if path.startswith(f"{CONF_D}/") else "/".join(path.split("/")[:3])
    return HTML if path.startswith(f"{HTML}/") else path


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


def included(block: Directive) -> dict[str, str]:
    """The components of a server or location: their names by kind."""
    found = [_INCLUDE.fullmatch(d.args[0]) for d in block.all("include") if d.args]
    return {m[1]: m[2] for m in found if m}


def _files(block: Directive, root: str, access: str) -> Iterable[tuple[str, str]]:
    root = block.first("alias") or block.first("root") or root
    access = included(block).get(ACCESS_KIND) or access
    if root and not block.first("proxy_pass"):
        yield root, access
    for d in block.block:
        if d.name == "location" and d.body >= 0 and d.args[-1:] != [ACME_PATH]:
            yield from _files(d, root, access)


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
        access=included(d).get(ACCESS_KIND, ""),
        files=list(dict.fromkeys(_files(d, "", ""))),
    )


_REDIRECTS = {"301", "302", "303", "307", "308"}
_RULES = {"allow", "deny", "satisfy", "auth_basic", "auth_request"}
ACME_PATH = "/.well-known/acme-challenge/"


def read_site(path: str, data: bytes, links: dict[str, str]) -> SiteFile | None:
    """None for a file without sites."""
    text = data.decode("utf-8", "replace")
    site = SiteFile(path=path, sum=digest(data), made=is_made(text))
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
    every = [x for b in blocks for x in (b, *_locations(b))]
    site.uses = sorted({f"{k}/{n}" for x in every for k, n in included(x).items()})
    site.access = list(dict.fromkeys(s.access for s in site.servers if s.access))
    site.own_rules = any(
        d.name in _RULES for x in every if x.args[-1:] != [ACME_PATH] for d in x.block
    )
    return site


def parse_host(output: str, address: str, now: datetime) -> Found:
    """Raises ValueError if the answer is not complete."""
    first, native, rest = output.partition("@@end\n")
    about, _, own = first.partition("@@host\n")[2].partition("@@")
    if not native or not rest.rstrip().endswith("@@all"):
        raise ValueError("The answer of the host is not complete.")
    certbot, renews = "certbot" in about.split(), "renews" in about.split()
    places = {"": parse_state(f"@@{own}{native}")}
    if not places[""].installed:
        del places[""]
    for part in rest.rpartition("@@all")[0].split("@@container\n")[1:]:
        text, _, inside = part.partition("@@inside\n")
        lines = text.splitlines()
        single = [x.removeprefix("@@single ") for x in lines if x.startswith("@@single ")]
        try:
            container = parse_about(lines[0] if lines else "", single)
            places[container.name] = _in_container(container, inside.strip())
        except ValueError:  # it was removed meanwhile
            continue
    for state in places.values():
        # What certbot gets has to be what nginx in the container reads.
        spot = state.on_host(LETSENCRYPT)
        state.certbot = certbot and spot is not None and spot.path == LETSENCRYPT
        state.renews = renews
        for c in state.certificates if state.certbot else []:
            c.manual = f"manual:{c.lineage}" in about.split()
    return Found(form=3, address=address, read_at=now, places=places)


def _in_container(container: Container, output: str) -> State:
    if container.status != "running":
        status = "stopped" if container.status == "exited" else container.status
        return State(container=container, problem=f"The container is {status}.")
    try:
        said = base64.b64decode(output, validate=True).decode("utf-8", "replace")
        state = parse_state(said, container)
    except (binascii.Error, ValueError):
        text = "Majakka cannot look into this container: it did not answer, or has no shell."
        return State(container=container, problem=text)
    state.running = True
    return state


def _certificate(path: str, text: str) -> Certificate:
    try:
        cert = x509.load_pem_x509_certificate(text.encode())
        found = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (ValueError, x509.ExtensionNotFound):
        return Certificate(path=path)
    names = [*found.get_values_for_type(x509.DNSName)]
    names += [str(x) for x in found.get_values_for_type(x509.IPAddress)]
    return Certificate(path=path, names=names, expires=cert.not_valid_after_utc)


def _reach(state: State, site: SiteFile) -> None:
    """What of a site Majakka can change."""
    site.only_inside = state.on_host(site.path) is None
    folder = site.path.rsplit("/", 1)[0]
    # A single file from the host cannot be renamed, and links are in a folder of their own.
    for need in (site.path, ENABLED if folder == SITES else folder):
        if state.on_host(need) is None or (state.is_mount(site.path)):
            site.can_toggle = False
    for s in site.servers:
        try:
            root = check_root(s.root)
        except ValueError:
            continue
        if root not in site.roots and state.on_host(root):
            site.roots.append(root)


def reread(state: State, old: SiteFile, text: str) -> SiteFile:
    """What the site is with this text in its file."""
    links = {link: old.path for link in old.links}
    site = read_site(old.path, text.encode(), links) or SiteFile(
        path=old.path, sum=digest(text.encode()), enabled=old.enabled, can_toggle=old.can_toggle
    )
    _reach(state, site)
    return site


def conflicts(state: State, site: SiteFile) -> list[str]:
    """What this site and the others that are on cannot both have."""
    found = []
    for other in state.sites if site.enabled else []:
        if other.path == site.path or not other.enabled:
            continue
        for a, b in product(site.servers, other.servers):
            ports = {port_of(x) for x in b.listens or ["80"]}
            if ports & {port_of(x) for x in a.listens or ["80"]}:
                both = [n for n in a.names if n in b.names and n not in ("", "_")]
                # nginx would ignore one of the two.
                found += [f"The site {other.name} has {n} already." for n in both]
            for (mine, list_), (root, its) in product(a.files, b.files):
                x, y = f"{mine.rstrip('/')}/", f"{root.rstrip('/')}/"
                if list_ != its and (x.startswith(y) or y.startswith(x)):
                    found.append(
                        f"The site {other.name} has the files in {root} too, and lets others in "
                        "than this one. Use a folder apart from it, or the same access list for "
                        "both."
                    )
    return list(dict.fromkeys(found))


def port_of(listen: str) -> str:
    first = listen.split()[0] if listen.split() else "80"
    last = first.rsplit(":", 1)[-1]
    return last if last.isdecimal() else "80"


def parse_state(output: str, container: Container | None = None) -> State:
    """Raises ValueError if the answer is not complete."""
    sections = _sections(output)
    state = State(container=container)
    if sections[0][0] == "missing":
        state.installed = False
        return state
    said = {kind: [x for x in lines if x.strip()] for kind, _, lines in sections}
    pairs = [x.partition("\t") for x in said.get("links", [])]
    links = {
        link: posixpath.normpath(posixpath.join(ENABLED, to))
        for link, _, to in pairs
        if link.startswith(f"{ENABLED}/")
    }
    if found := re.search(r"nginx/([\d.]+)", " ".join(said.get("version", []))):
        state.version = found[1]
    state.running, state.ipv6 = bool(said.get("running")), bool(said.get("ipv6"))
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
        elif kind == "pem":
            state.certificates.append(_certificate(about, "\n".join(lines)))
        elif kind == "file":
            try:
                data = base64.b64decode("".join(lines), validate=True)
            except binascii.Error as exc:
                raise ValueError("The answer of the host is damaged.") from exc
            if own := _INCLUDE.fullmatch(about):
                state.base = about.removesuffix(f"/{own[1]}/{own[2]}.conf")
                _component(state, own[1], own[2], data)
                continue
            if about == MAIN:
                _read_user(state, data.decode("utf-8", "replace"))
            if site := read_site(about, data, links):
                _reach(state, site)
                state.sites.append(site)
    if not state.access and not state.components:
        state.base = next((b for b in _BASES if state.on_host(f"{b}/x")), "")
    for a in state.access:
        a.users = users.get(users_file(a.spec.name, state.base), [])
    return state


def _component(state: State, kind: str, name: str, data: bytes) -> None:
    text, model = data.decode("utf-8", "replace"), KINDS[kind].spec
    if model is None:
        access, edited = read_spec(Access, text)
        if access:
            state.access.append(AccessFile(sum=digest(data), spec=access, edited=edited))
        return
    spec, edited = read_spec(model, text)
    if spec:
        item = Component(
            kind=kind, name=name, sum=digest(data), spec=spec.model_dump(), edited=edited
        )
        state.components.append(item)


def _read_user(state: State, text: str) -> None:
    try:
        given = next((d.args for d in parse(text) if d.name == "user"), [])
    except ConfError:
        return
    if given and all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", x) for x in given):
        state.user, state.group = given[0], given[1] if len(given) > 1 else ""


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
    others on the host can see a command. ``folder``: make this one for a site, if it is new. Raises
    ValueError if something is only in the container."""
    q, box = shlex.quote, state.container
    checks, saves, does, given = [], [], [], []
    touched: list[str] = []
    if box:
        checks.append(box.guard("changed").removesuffix("; "))

    def at(path: str, *, link: bool = False) -> str:
        """Its path on the host. A container can put links in its folders, so not through one."""
        spot = state.spot(path)
        if spot.within and spot.path != spot.within:
            kind = "link" if link else "file"
            checks.append(f"stays {q(spot.path)} {q(spot.within)} {kind} || unsafe")
        return spot.path

    for c in changes:
        real = at(c.path, link=isinstance(c, Remove | LinkTo))
        touched.append(real)
        path = q(real)
        to = at(c.to) if isinstance(c, Move) else ""
        touched += [to] if to else []
        if isinstance(c, Write | Remove) and c.was:
            checks.append(f"[ \"$(sha256sum < {path} | cut -d' ' -f1)\" = {q(c.was)} ] || changed")
        elif isinstance(c, Write | LinkTo):
            checks.append(f"[ ! -e {path} ] && [ ! -L {path} ] || changed")
        elif isinstance(c, Move):
            checks.append(f"[ -f {path} ] && [ ! -e {q(to)} ] || changed")
        if isinstance(c, Write):
            given.append(c.text.encode())
            does.append(f'line; printf %s "$x" | base64 -d > "$t/new" && put {path} 644')
        elif isinstance(c, Remove):
            does.append(f"rm -f {path}")
        elif isinstance(c, Move):
            does.append(f"mv {path} {q(to)}")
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
    # In place if it is still there: a container can have a single file from the host, and would
    # keep the one that was removed.
    back = "; ".join(
        f'if [ -f "$t/{n}" ] && [ ! -L "$t/{n}" ] && [ -f {q(p)} ] && [ ! -L {q(p)} ]; '
        f'then cat "$t/{n}" > {q(p)}; else rm -f {q(p)}; '
        f'if [ -e "$t/{n}" ] || [ -L "$t/{n}" ]; then cp -a "$t/{n}" {q(p)}; fi; fi'
        for n, p in enumerate(unique)
    )
    made = ""
    if folder:
        new = q(at(folder))
        made = f"if [ ! -e {new} ]; then mkdir -p {new} || undo; fi; "
    own = [state.base, *(f"{state.base}/{k}" for k in KINDS)] if state.base else []
    own += [state.acme] if box and state.base else [] if box else ["/var/lib/majakka", ACME]
    # Not in the folders of nginx: a file for a moment there could be loaded.
    ready = " ".join(q(at(x)) for x in own)
    script = (
        f"{PATHS}{_UP}trap '' HUP PIPE; umask 022; "
        "changed() { echo @@changed; exit 0; }; unsafe() { echo @@unsafe; exit 0; }; "
        'stays() { r=$(realpath -e -- "$2") && p=$(realpath -m -- "$(dirname -- "$1")") && '
        'case "$p/" in "$r"/*) ;; *) return 1;; esac && { [ "$3" = link ] || [ ! -L "$1" ]; }; }; '
        "t=$(mktemp -d) || exit 1; trap 'rm -rf \"$t\"' EXIT; "
        # In place, so that the owner and rights of a file that is there stay.
        'put() { if [ -e "$1" ]; then cat "$t/new" > "$1"; else cp "$t/new" "$1" && '
        'chmod "$2" "$1"; fi; }; '
        f"group() {{ {_group(state)}; }}; "
        'secret() { g=$(group) && [ -n "$g" ] && chmod 640 "$t/new" && chgrp "$g" "$t/new" && '
        'rm -f "$1.new" && cp -p "$t/new" "$1.new" && mv -f "$1.new" "$1"; }; '
        "line() { IFS= read -r x; }; "
        + "".join(f"{c}; " for c in checks)
        + (f"mkdir -p {ready} && chmod 755 {ready}; " if ready else "")
        + "".join(f"{s}; " for s in saves)
        + f'undo() {{ {back}; echo @@refused; tail -n 20 "$t/said"; exit 0; }}; '
        + 'touch "$t/said"; '
        + "".join(f'{{ {d}; }} 2>>"$t/said" || undo; ' for d in does)
        + f'{_nginx(state, "-t")} >>"$t/said" 2>&1 || undo; '
        + made
        + "echo @@done; "
        + _load(state)
    )
    return script, b"".join(base64.b64encode(x) + b"\n" for x in given)


def _nginx(state: State, what: str) -> str:
    box = state.container
    return f"docker exec {shlex.quote(box.id)} nginx {what} </dev/null" if box else f"nginx {what}"


def _group(state: State) -> str:
    """Shell that says which group the workers of nginx have, for a file only they may read. That of
    a container is a number, and can be another one on the host."""
    q, box = shlex.quote, state.container
    if box is None:
        return f"echo {q(state.group)}" if state.group else f"id -gn {q(state.user)}"
    if state.group:
        script = f"awk -F: -v g={q(state.group)} '$1 == g {{print $3; exit}}' /etc/group"
    else:
        script = f"id -g {q(state.user)}"
    script = f'if [ "$(id -u)" = 0 ]; then {script}; else id -g; fi'
    return (
        f'n=$(docker exec {q(box.id)} sh -c {q(script)} </dev/null) && [ -n "$n" ] && '
        f"p=$(docker inspect -f '{{{{.State.Pid}}}}' {q(box.id)}) && "
        'awk -v n="$n" \'n+0 >= $1 && n+0 < $1+$3 {print $2+n-$1; exit}\' "/proc/$p/gid_map"'
    )


def _load(state: State) -> str:
    if state.container:
        return f"{_nginx(state, '-s reload')} 2>&1 || echo @@notloaded"
    return (
        "if systemctl is-active -q nginx 2>/dev/null; then "
        "systemctl reload nginx 2>&1 || echo @@notloaded; "
        "elif up; then nginx -s reload 2>&1 || echo @@notloaded; else echo @@stopped; fi"
    )


def refusal(output: str) -> str:
    """Why nginx did not take a change, in its own words but on one line."""
    lines = [x.strip() for x in output.partition("@@refused")[2].splitlines() if x.strip()]
    errors = [x for x in lines if "[emerg]" in x or "[error]" in x]
    said = (errors or [x for x in lines if "test failed" not in x] or ["no reason given"])[0]
    return re.sub(r"^.*?\[(?:emerg|error)\]\s*(?:\d+#\d+:\s*)?", "", said)[:400]


def read_file_command(state: State, path: str) -> str:
    q, box = shlex.quote, state.container
    read = f"docker exec {q(box.id)} cat {q(path)} </dev/null" if box else f"cat {q(path)}"
    return f"{read} | base64 | tr -d '\n'"


def reload_command(state: State) -> str:
    test, load = _nginx(state, "-t"), _nginx(state, "-s reload")
    if state.container is None:
        load = (
            "if systemctl is-active -q nginx 2>/dev/null; then systemctl reload nginx; "
            f"else {load}; fi"
        )
    return (
        f"{PATHS}said=$({test} 2>&1) || {{ echo @@refused; printf '%s\n' \"$said\"; exit 0; }}; "
        f"{{ {load}; }} 2>&1 && echo @@done"
    )


# ---------------------------------------------------------------- certbot
def deploy_hook(state: State) -> str:
    """What loads a new certificate."""
    if box := state.container:  # by its name: it is another one after an update
        name = shlex.quote(box.name)
        return " && ".join(f"docker exec {name} nginx {x}" for x in ("-t", "-s reload"))
    return "nginx -t && { systemctl reload nginx || nginx -s reload; }"


def certificate_command(
    state: State, name: str, domains: list[str], email: str, dry_run: bool
) -> str:
    """certbot is on the host, also for nginx in a container."""
    q, box = shlex.quote, state.container
    acme = state.spot(state.acme).path
    hook = deploy_hook(state)
    return (
        f"{PATHS}mkdir -p {q(acme)} && chmod 755 {'' if box else '/var/lib/majakka '}{q(acme)}; "
        f"certbot certonly --non-interactive --agree-tos --webroot -w {q(acme)} "
        f"--cert-name {q(name)} -m {q(email)} --no-eff-email --keep-until-expiring "
        # Else certbot keeps the domains that the site no longer has.
        f"--renew-with-new-domains --deploy-hook {q(hook)} "
        + ("--dry-run " if dry_run else "")
        + " ".join(f"-d {q(d)}" for d in domains)
        + " 2>&1"
    )


def renew_command(name: str) -> str:
    return f"{PATHS}certbot renew --non-interactive --cert-name {shlex.quote(name)} 2>&1"
