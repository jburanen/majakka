"""Sites and access lists: what a user can enter, and the configuration of nginx that it becomes.

Every value is checked before it goes into a file, so that none can add a directive of its own. A
file from Majakka starts with what it was made from and a checksum: the host has the only copy, and
a change by hand shows.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

BASE = "/etc/nginx/majakka"
ACCESS = f"{BASE}/access"
# In a container of which only conf.d is on the host: nginx loads *.conf there, not folders.
CONF_D_BASE = "/etc/nginx/conf.d/majakka"
ACME = "/var/lib/majakka/acme"  # where Let's Encrypt finds the answers of certbot
WWW = "/var/www"
HTML = "/usr/share/nginx/html"  # of the image of nginx
CERTS = "/etc/letsencrypt/live"
HEAD = "# Managed by Majakka. Change it there: a change by hand is overwritten."
_SPEC, _SUM = "# majakka: ", "# majakka-sum: "
MADE = "# Made by Majakka. Changes by hand are fine: Majakka keeps them."  # a site

NAME = re.compile(r"[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?")
_LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
DOMAIN = re.compile(rf"(?:\*\.)?{_LABEL}(?:\.{_LABEL})*")
_USER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,63}")
_PATH = re.compile(r"/[A-Za-z0-9._/@+-]{1,250}")
# Where no site has its files: what is there is of the system, or secret.
_SYSTEM = "bin boot dev etc lib lib32 lib64 libx32 proc root run sbin sys tmp usr".split()
_SHARED = {"/usr/share", "/usr/local", "/usr/local/share", "/var/lib", "/var/log", "/var/cache"}
_SHARED |= {"/var/spool", "/var/mail", "/var/run", "/var/lock", "/var/backups", "/home", "/srv"}
MAX_DOMAINS, MAX_SOURCES, MAX_USERS = 100, 200, 200


class Site(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    domains: list[str]
    kind: Literal["static", "proxy"] = "static"
    root: str = ""  # static
    listing: bool = False
    fallback: bool = False  # static: an unknown address gets index.html
    upstream: str = ""  # proxy
    websockets: bool = True
    pass_login: bool = True  # proxy: send the Authorization header of the visitor on
    max_body: int = 1  # MB, that a visitor can send
    port: int = 80
    https_port: int = 443
    certificate: str = ""  # the name of one of certbot; empty: plain HTTP
    redirect: bool = True  # from HTTP to HTTPS, with a certificate
    access: str = ""  # the name of an access list


class Access(BaseModel):
    """Who is let in: by address, by password, or both. The users and the hashes of their passwords
    are in a file next to it, on the host only."""

    model_config = ConfigDict(extra="forbid")

    name: str
    satisfy: Literal["any", "all"] = "any"
    sources: list[str] = Field(default_factory=list)


class Host(BaseModel):
    """What the configuration depends on."""

    ipv6: bool = False
    version: tuple[int, ...] = ()
    base: str = BASE  # where the access lists are
    acme: str = ACME
    ports: dict[int, int] = Field(default_factory=dict)  # of a container: which one visitors use


# ---------------------------------------------------------------- what a user enters
def check_name(value: str) -> str:
    value = value.strip().lower()
    if not NAME.fullmatch(value) or ".." in value:
        raise ValueError("Name: lower case letters, numbers, dots, hyphens and underscores.")
    return value


def check_domains(value: str) -> list[str]:
    found = list(dict.fromkeys(re.split(r"[\s,;]+", value.strip().lower())))
    if not value.strip():
        raise ValueError("Enter at least one domain.")
    if len(found) > MAX_DOMAINS:
        raise ValueError(f"At most {MAX_DOMAINS} domains.")
    for d in found:
        if len(d) > 253 or not DOMAIN.fullmatch(d):
            raise ValueError(f"{d[:80]!r} is not a domain, such as www.example.com.")
    return found


def check_root(value: str) -> str:
    """The folder of a site. Majakka writes and deletes there as root, so never one of the
    system."""
    path = value.strip().rstrip("/")
    parts = path.split("/")[1:]
    if not _PATH.fullmatch(path) or any(p in ("", ".", "..") for p in parts):
        raise ValueError("Folder: a full path, such as /var/www/example.")
    allowed = path.startswith(("/usr/share/nginx/", "/usr/local/"))
    if (
        len(parts) < 2
        or path in _SHARED
        or (parts[0] in _SYSTEM and not allowed)
        or (parts[0] == "home" and len(parts) < 3)
        or path == WWW
        or path.startswith(("/var/lib/majakka", "/var/run/", "/var/lock/"))
    ):
        raise ValueError(f"{path} is not a folder for one site. Use one such as /var/www/example.")
    return path


def check_upstream(value: str) -> str:
    value = value.strip()
    parts = urlsplit(value if "://" in value else f"http://{value}")
    host = parts.hostname or ""
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("The port of the server is not valid.") from exc
    if parts.scheme not in ("http", "https") or parts.username is not None:
        raise ValueError("Forward to: an address such as http://192.0.2.10:8080.")
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ValueError("Forward to: without a path. nginx sends on the path of the visitor.")
    try:
        address = ipaddress.ip_address(host)
        shown = f"[{address}]" if address.version == 6 else str(address)
    except ValueError:
        if not DOMAIN.fullmatch(host) or host.startswith("*"):
            raise ValueError("Forward to: enter an address or a name.") from None
        shown = host
    return f"{parts.scheme}://{shown}" + (f":{port}" if port else "")


def check_sources(value: str) -> list[str]:
    """Addresses and ranges, as nginx writes them."""
    found = []
    for text in filter(None, re.split(r"[\s,;]+", value.strip())):
        try:
            network = ipaddress.ip_network(text, strict=False)
        except ValueError:
            raise ValueError(
                f"{text[:60]!r} is not an address or a range, such as 192.0.2.0/24."
            ) from None
        if network.prefixlen == 0:
            raise ValueError(
                f"{network} is every address, so the list would let everyone in. Remove the list "
                "from the site instead."
            )
        whole = network.prefixlen == network.max_prefixlen
        found.append(str(network.network_address) if whole else str(network))
    return list(dict.fromkeys(found))


def check_user(name: str) -> str:
    if not _USER.fullmatch(name.strip()):
        raise ValueError("Username: up to 64 letters, numbers, dots, hyphens, underscores and @.")
    return name.strip()


def check_password(value: str) -> str:
    if not 8 <= len(value) or len(value.encode()) > 200 or not value.isprintable():
        raise ValueError("Password: at least 8 characters, on one line.")
    return value


def _number(value: str, name: str, least: int, most: int) -> int:
    if not value.strip().isdecimal() or not least <= int(value) <= most:
        raise ValueError(f"{name}: a number from {least} to {most}.")
    return int(value)


def check_source(path: str) -> None:
    """Where the host has a folder that a container has for sites. It can be more places than one of
    the host itself, as the user chose it for the container, but not one of the system."""
    parts = path.rstrip("/").split("/")[1:]
    system = set(_SYSTEM) - {"root", "tmp"}
    if (
        len(parts) < 2
        or path in _SHARED
        or (parts[0] in system and not path.startswith("/usr/local/"))
        or (parts[0] == "home" and len(parts) < 3)
    ):
        raise ValueError(f"This folder is {path} on the host, which is not one for a site.")


def check_site(
    given: dict[str, str], name: str, certificates: list[str], lists: list[str], www: str = WWW
) -> Site:
    """The site that a user entered. Raises ValueError with a message for them. ``www``: where the
    folder of a site is usually."""
    kind = given.get("kind", "static")
    if kind not in ("static", "proxy"):
        raise ValueError("Choose what the site does.")
    site = Site(
        name=check_name(name),
        domains=check_domains(given.get("domains", "")),
        kind="proxy" if kind == "proxy" else "static",
        port=_number(given.get("port", "80"), "HTTP port", 1, 65535),
        https_port=_number(given.get("https_port", "443"), "HTTPS port", 1, 65535),
        max_body=_number(given.get("max_body", "1"), "Largest request", 0, 100_000),
        certificate=given.get("certificate", ""),
        redirect=given.get("redirect") == "true",
        access=given.get("access", ""),
    )
    if site.kind == "static":
        root = given.get("root", "").strip() or (www and f"{www}/{site.name}")
        if not root:
            raise ValueError("Folder: enter one that is in a volume of the container.")
        site.root = check_root(root)
        site.listing = given.get("listing") == "true"
        site.fallback = given.get("fallback") == "true"
    else:
        site.upstream = check_upstream(given.get("upstream", ""))
        site.websockets = given.get("websockets") == "true"
        site.pass_login = given.get("pass_login") == "true"
    if site.certificate and site.certificate not in certificates:
        raise ValueError("This certificate is no longer on the host. Reload the page.")
    if site.access and site.access not in lists:
        raise ValueError("This access list is no longer on the host. Reload the page.")
    if site.certificate and site.port == site.https_port:
        raise ValueError("HTTP and HTTPS need different ports.")
    return site


# ---------------------------------------------------------------- the files
def component_text(spec: BaseModel, body: str) -> str:
    said = json.dumps(spec.model_dump(), separators=(",", ":"), ensure_ascii=True)
    rest = f"{_SPEC}{said}\n\n{body}"
    return f"{HEAD}\n{_SUM}{hashlib.sha256(rest.encode()).hexdigest()}\n{rest}"


def read_spec[T: BaseModel](kind: type[T], text: str) -> tuple[T | None, bool]:
    """What a file from Majakka was made from, and whether it was changed by hand since. None for
    any other file."""
    lines = text.split("\n", 3)
    if len(lines) < 4 or not lines[1].startswith(_SUM) or not lines[2].startswith(_SPEC):
        return None, False
    try:
        spec = kind.model_validate_json(lines[2].removeprefix(_SPEC))
    except ValidationError:
        return None, False
    rest = text.split("\n", 2)[2]
    return spec, hashlib.sha256(rest.encode()).hexdigest() != lines[1].removeprefix(_SUM)


def component_file(kind: str, name: str, base: str = BASE) -> str:
    return f"{base}/{kind}/{name}.conf"


def access_file(name: str, base: str = BASE) -> str:
    return component_file("access", name, base)


def users_file(name: str, base: str = BASE) -> str:
    return f"{base}/access/{name}.htpasswd"


def render_access(access: Access, users: bool, base: str = BASE) -> str:
    """With "any", whoever comes from one of the addresses or signs in. nginx checks the addresses
    first, so it asks those from there for nothing. Without a match it is always "no": the list
    ends with "deny all", and that never lets anyone in by itself."""
    if not access.sources and not users:
        raise ValueError("An access list needs at least one address or user.")
    if access.satisfy == "all" and not (access.sources and users):
        raise ValueError("A list that asks for both needs at least one address and one user.")
    lines = [f"satisfy {access.satisfy};"]
    lines += [f"allow {s};" for s in access.sources]
    lines.append("deny all;")
    if users:
        lines += [
            'auth_basic "Restricted";',
            f"auth_basic_user_file {users_file(access.name, base)};",
        ]
    return component_text(access, "\n".join(lines) + "\n")


def listen_lines(site: Site, host: Host, tls: bool) -> list[str]:
    port = site.https_port if tls else site.port
    old = tls and host.version < (1, 25, 1)
    extra = (" ssl" if tls else "") + (" http2" if old else "")
    lines = [f"listen {port}{extra};"]
    if host.ipv6:
        lines.append(f"listen [::]:{port}{extra};")
    if tls and not old:
        lines.append("http2 on;")
    return lines


def acme_lines(host: Host) -> list[str]:
    """For everyone, whatever the access list says: Let's Encrypt comes from anywhere."""
    return [
        "location ^~ /.well-known/acme-challenge/ {",
        "    auth_basic off;",
        "    allow all;",
        f"    root {host.acme};",
        "    default_type text/plain;",
        "}",
    ]


def _contents(site: Site, host: Host) -> list[str]:
    lines = [f"client_max_body_size {site.max_body}m;"]
    if site.access:
        lines.append(f"include {access_file(site.access, host.base)};")
    if site.kind == "static":
        last = "/index.html" if site.fallback else "=404"
        return [
            *lines,
            f"root {site.root};",
            "index index.html index.htm;",
            *(["autoindex on;"] if site.listing else []),
            "location / {",
            f"    try_files $uri $uri/ {last};",
            "}",
            # Not "deny": with "satisfy any", a password would open it. Also what an upload of
            # Majakka is still working on.
            "location ~ /\\.(?!well-known/) {",
            "    return 404;",
            "}",
        ]
    upgrade = [
        "    proxy_set_header Upgrade $http_upgrade;",
        '    proxy_set_header Connection "upgrade";',
    ]
    return [
        *lines,
        "location / {",
        f"    proxy_pass {site.upstream};",
        "    proxy_http_version 1.1;",
        "    proxy_set_header Host $host;",
        "    proxy_set_header X-Real-IP $remote_addr;",
        "    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
        "    proxy_set_header X-Forwarded-Proto $scheme;",
        *(upgrade if site.websockets else []),
        *(["    proxy_ssl_server_name on;"] if site.upstream.startswith("https:") else []),
        *([] if site.pass_login else ['    proxy_set_header Authorization "";']),
        "}",
    ]


def render_site(site: Site, host: Host) -> str:
    names = f"server_name {' '.join(site.domains)};"
    blocks = []
    if site.certificate:
        folder = f"{CERTS}/{site.certificate}"
        tls = [
            *listen_lines(site, host, tls=True),
            names,
            f"ssl_certificate {folder}/fullchain.pem;",
            f"ssl_certificate_key {folder}/privkey.pem;",
            "ssl_protocols TLSv1.2 TLSv1.3;",
        ]
        blocks.append([*tls, *_contents(site, host)])
    plain = [*listen_lines(site, host, tls=False), names, *acme_lines(host)]
    if site.certificate and site.redirect:
        outside = host.ports.get(site.https_port, site.https_port)
        port = "" if outside == 443 else f":{outside}"
        plain += ["location / {", f"    return 301 https://$host{port}$request_uri;", "}"]
    else:
        plain += _contents(site, host)
    blocks.append(plain)
    body = "\n".join(
        "server {\n" + "".join(f"    {line}\n" for line in block) + "}\n" for block in blocks
    )
    return f"{MADE}\n\n{body}"


def is_made(text: str) -> bool:
    return text.startswith((MADE, HEAD))


def tidy(text: str) -> str:
    """Majakka 0.3.18 and 0.3.19 wrote what a site was made from at its top. The file itself says
    that now."""
    lines = text.split("\n", 3)
    if len(lines) == 4 and lines[0] == HEAD and lines[1].startswith(_SUM):
        return f"{MADE}\n{lines[3]}"
    return text


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
