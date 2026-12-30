"""The text of a new site, and HTTPS for one that is there. What a site already has stays as it is,
with its comments."""

from __future__ import annotations

import ipaddress
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel

from . import placeholder, rules
from .certs import uncovered
from .conf import Directive, parse, servers, word
from .rules import ACME, ANY_NAME, MARK, Part, Rule

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", re.ASCII)
_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_DOMAIN = re.compile(rf"(\*\.)?{_LABEL}(\.{_LABEL})*", re.ASCII)
_PATH = re.compile(r"/[\w./@+-]{1,300}", re.ASCII)
# Never served to visitors, nor what is above them.
_SYSTEM = ("/etc", "/root", "/proc", "/sys", "/dev", "/boot", "/run")
_LOCAL = (".lan", ".local", ".internal", ".home", ".localhost", ".test", ".arpa", ".example")
_TLS = "ssl_protocols TLSv1.2 TLSv1.3;"
_TO_HTTPS = "return 301 https://$host$request_uri;"

Kind = Literal["proxy", "files", "redirect", "page"]


class Spec(BaseModel):
    """A new site, as it is entered."""

    server: str
    name: str
    domains: list[str]
    kind: Kind = "proxy"
    upstream: str = ""
    root: str = ""
    target: str = ""
    page_title: str = ""  # of a placeholder page
    page_text: str = ""
    keep_path: bool = True  # of a redirect
    websockets: bool = True
    fallback: bool = False  # index.html for what is not there
    max_body: int = 0  # MB, or 0 for what nginx has
    rule: str = ""  # its file


def check_domains(text: str) -> list[str]:
    found = []
    for one in re.split(r"[\s,;]+", text.strip().lower()):
        if not one:
            continue
        if len(one) > 253 or not _DOMAIN.fullmatch(one):
            raise ValueError(
                f"{one[:80]!r} is not a name for a site, such as www.example.com or *.example.com."
            )
        found.append(one)
    if not found:
        raise ValueError("Enter at least one name that visitors use, such as www.example.com.")
    if len(found) > 50:
        raise ValueError("Enter at most 50 names.")
    return list(dict.fromkeys(found))


def check_upstream(text: str) -> str:
    text = text.strip().rstrip("/")
    if text and "://" not in text:
        text = f"http://{text}"
    try:
        at = urlsplit(text)
        host, port = at.hostname or "", at.port
    except ValueError:
        host, port = "", None
    if (
        not host
        or port == 0
        or at.scheme not in ("http", "https")
        or at.path
        or at.query
        or at.fragment
    ):
        raise ValueError(
            "Enter where the site runs as http:// or https://, an address and a port, such as "
            "http://192.0.2.10:8080. It cannot have a path."
        )
    if ":" in host:
        try:
            host = f"[{ipaddress.IPv6Address(host)}]"
        except ValueError as exc:
            raise ValueError(f"{host[:80]} is not an address.") from exc
    elif not re.fullmatch(r"[a-z0-9_]([a-z0-9_.-]{0,252})", host, re.ASCII):
        raise ValueError(f"{host[:80]!r} is not a name or an address.")
    return f"{at.scheme}://{host}" + (f":{port}" if port else "")


def check_root(text: str) -> str:
    text = text.strip().rstrip("/")
    if not _PATH.fullmatch(text) or ".." in text or "//" in text:
        raise ValueError("Enter the full path of a folder on the server, such as /var/www/shop.")
    if any(text == s or text.startswith(f"{s}/") for s in _SYSTEM) or text in ("/usr", "/var"):
        raise ValueError(f"{text} has files of the system: visitors could read them.")
    return text


def check_target(text: str) -> str:
    text = text.strip()
    if "://" not in text:
        text = f"https://{text}"
    try:
        at = urlsplit(text)
        good = at.scheme in ("http", "https") and bool(at.hostname) and at.port != 0
    except ValueError:
        good = False
    if not good or not re.fullmatch(r"[\w:/.?=&%+~,@\[\]-]{1,500}", text, re.ASCII):
        raise ValueError("Enter where visitors go, such as https://www.example.com.")
    return text


def check(params: dict[str, str]) -> Spec:
    """What was entered about a new site. Raises ValueError."""
    domains = check_domains(params.get("domains", ""))
    name = params.get("name", "").strip() or domains[0].removeprefix("*.")
    if not _NAME.fullmatch(name) or ".." in name:
        raise ValueError("A site has a name of up to 100 letters, digits and . _ -")
    kind = params.get("kind", "proxy")
    spec = Spec(server=params.get("server", ""), name=name, domains=domains)
    if kind == "proxy":
        spec.upstream = check_upstream(params.get("upstream", ""))
        spec.websockets = params.get("websockets", "true") == "true"
    elif kind == "files":
        spec.kind, spec.root = "files", check_root(params.get("root", ""))
        spec.fallback = params.get("fallback") == "true"
    elif kind == "redirect":
        spec.kind, spec.target = "redirect", check_target(params.get("target", ""))
        if params.get("rule"):  # not without a word: it would let everyone in
            raise ValueError("A redirect cannot have a rule.")
        spec.keep_path = params.get("keep_path", "true") == "true"
        if spec.keep_path and ("?" in spec.target):
            raise ValueError("An address with a ? cannot get the path that visitors asked for.")
        host = (urlsplit(spec.target).hostname or "").lower()
        if not uncovered(domains, [host]):
            raise ValueError("The site would send its visitors to itself.")
    elif kind == "page":
        spec.kind = "page"
        spec.page_title = placeholder.check_title(params.get("page_title", "") or domains[0])
        spec.page_text = placeholder.check_text(spec.page_title, params.get("page_text", ""))
    else:
        raise ValueError("Choose what visitors get.")
    if spec.kind != "redirect":
        size = params.get("max_body", "").strip() if spec.kind != "page" else ""
        if size and not (size.isdecimal() and int(size) <= 1_000_000):
            raise ValueError("Enter the largest upload in MB, as a number.")
        spec.max_body = int(size or 0)
        spec.rule = params.get("rule", "")
    return spec


def why_not_public(name: str) -> str:
    """Why no public authority gives a certificate for this name, or an empty text."""
    plain = name.removeprefix("*.")
    if "." not in plain or plain.endswith(_LOCAL) or re.fullmatch(r"[\d.]+", plain):
        return "Let's Encrypt is not supported on internal domains"
    return ""


# ------------------------------------------------------------------ a new site
def _block(lines: list[str], pad: str = "    ") -> str:
    return "\n".join(f"{pad}{x}" if x else "" for x in lines)


def _challenge(port: int, extra: list[str] | None = None) -> list[str]:
    """As the template of Nginx UI, which answers there itself."""
    return [
        f"location ~ {ACME} {{",
        *(f"    {x}" for x in extra or []),
        "    proxy_set_header Host $host;",
        "    proxy_set_header X-Real-IP $remote_addr;",
        "    proxy_set_header X-Forwarded-For $remote_addr:$remote_port;",
        f"    proxy_pass http://127.0.0.1:{port};",
        "}",
    ]


def render(spec: Spec, listens: list[str], rule: Rule | None, port: int = 0) -> str:
    """The site with HTTP only. ``port``: where Let's Encrypt is answered, or 0 without that."""
    lines = [f"listen {x};" for x in listens]
    lines.append(f"server_name {' '.join(spec.domains)};")
    if spec.max_body:
        lines += ["", f"client_max_body_size {spec.max_body}m;"]
    lines.append("")
    if port:
        lines += [*_challenge(port), ""]
    if spec.kind == "redirect":
        to = spec.target.rstrip("/") + "$request_uri" if spec.keep_path else spec.target
        lines += ["location / {", f"    return 301 {word(to)};", "}"]
    elif spec.kind == "page":
        lines += placeholder.lines(spec.page_title, spec.page_text)
    elif spec.kind == "files":
        lines += [f"root {spec.root};", "index index.html index.htm;", "", "location / {"]
        lines += [f"    try_files $uri $uri/ {'/index.html' if spec.fallback else '=404'};", "}"]
    else:
        lines += [
            "location / {",
            f"    proxy_pass {spec.upstream};",
            "    proxy_set_header Host $host;",
            "    proxy_set_header X-Real-IP $remote_addr;",
            "    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
            "    proxy_set_header X-Forwarded-Proto $scheme;",
        ]
        if spec.websockets:
            lines += [
                "",
                "    # WebSockets",
                "    proxy_http_version 1.1;",
                "    proxy_set_header Upgrade $http_upgrade;",
                "    proxy_set_header Connection $http_connection;",
                "    proxy_read_timeout 1h;",
            ]
        if spec.upstream.startswith("https:"):
            lines += ["    proxy_ssl_server_name on;"]
        lines.append("}")
    text = f"server {{\n{_block(lines)}\n}}\n"
    if spec.rule and rule:
        text, notes = rules.protect(text, spec.rule, [spec.rule], kind=rule.kind)
        if notes:
            raise ValueError("; ".join(notes))
    return text


# ------------------------------------------------------------------ HTTPS
def _is_tls(d: Directive) -> bool:
    return any("ssl" in x.args[1:] or "quic" in x.args[1:] for x in d.all("listen"))


def has_https(parts: list[Part]) -> bool:
    return any(p.certificates for p in parts if "." not in p.at)


def names_of(parts: list[Part]) -> list[str]:
    """Those that a certificate for the site is for."""
    found = [
        n.lower()
        for p in parts
        if "." not in p.at and p.name != ANY_NAME and not p.local
        for n in p.name.split()
    ]
    return list(dict.fromkeys(n for n in found if _DOMAIN.fullmatch(n)))


def _secure_listen(args: list[str]) -> str:
    """The same address with port 443. Raises ValueError for another port than 80."""
    at, *more = args or ["80"]
    if at.isdecimal():
        host, port = "", at
    else:
        found = re.fullmatch(r"(\[[^\]]+\]|[^:\[\]]+)(?::(\d+))?", at)
        if not found:
            raise ValueError(f"The site listens on {at}: set up HTTPS for it in Nginx UI.")
        host, port = found[1], found[2] or "80"
    if port != "80":
        raise ValueError(
            f"The site listens on port {port} and not on 80: set up HTTPS for it in Nginx UI."
        )
    return " ".join(["listen", f"{host}:443" if host else "443", "ssl", *more]) + ";"


def _plain_servers(text: str) -> list[Directive]:
    def outside(d: Directive) -> bool:
        listens = [x.args[0] for x in d.all("listen") if x.args]
        return not listens or not all(map(rules.is_local, listens))

    return [d for d in servers(parse(text)) if not _is_tls(d) and outside(d)]


def secure(text: str, certificate: str, key: str, redirect: bool) -> str:
    """With this certificate. A server that has one gets this one in its place. If there is none,
    each that listens on port 80 gets a copy for HTTPS. ``redirect``: the one on port 80 then only
    sends visitors there. Raises ValueError."""
    lines = [f"ssl_certificate {word(certificate)};", f"ssl_certificate_key {word(key)};"]
    edits: list[tuple[int, int, str]] = []
    if tls := [d for d in servers(parse(text)) if _is_tls(d)]:
        for d in tls:
            for name, value in (("ssl_certificate", certificate), ("ssl_certificate_key", key)):
                now = d.all(name)
                if len(now) != 1 or not now[0].spans:
                    raise ValueError(
                        "The site has several certificates, or gets its own from another file: "
                        "change it in Nginx UI."
                    )
                edits.append((*now[0].spans[0], word(value)))
        return rules.splice(text, edits)
    plain = _plain_servers(text)
    if not plain:
        raise ValueError("The site has no server that listens on port 80.")
    for d in plain:
        copy = _with_tls(text, d, lines)
        pad = rules.indent(text, d.start)
        first = text[d.start : d.end]
        if redirect and not rules.only_redirects(d):
            first = _to_https(text, d, pad)
        edits.append((d.start, d.end, f"{first}\n\n{pad}{copy}"))
    return rules.splice(text, edits)


def _with_tls(text: str, d: Directive, lines: list[str]) -> str:
    edits, listens = [], d.all("listen")
    pad = rules.indent(text, d.start) + "    "
    for x in listens:
        edits.append((x.start, x.end, _secure_listen(x.args)))
    more = [*lines, _TLS] if not d.all("ssl_protocols") else lines
    if listens:
        last, wanted = listens[-1], more
        edits[-1] = (last.start, last.end, f"\n{pad}".join([edits[-1][2], *wanted]))
    else:
        edits.append((d.body, d.body, f"\n{pad}" + f"\n{pad}".join(["listen 443 ssl;", *more])))
    shifted = [(a - d.start, b - d.start, new) for a, b, new in edits]
    return rules.splice(text[d.start : d.end], shifted)


def _to_https(text: str, d: Directive, pad: str) -> str:
    """Only what sends visitors on, and lets Let's Encrypt in."""
    kept = [text[x.start : x.end] for x in d.block if x.name in ("listen", "server_name")]
    lines = [f"{pad}    {x}" for x in kept]
    challenges = [x for x in d.block if _is_challenge(x)]
    if challenges:
        for x in challenges:
            lines += ["", f"{pad}    {text[x.start : x.end]}"]
        lines += ["", f"{pad}    location / {{", f"{pad}        {_TO_HTTPS}", f"{pad}    }}"]
    else:
        lines += ["", f"{pad}    {_TO_HTTPS}"]
    return "\n".join(["server {", *lines, f"{pad}}}"])


def _is_challenge(d: Directive) -> bool:
    return d.name == "location" and d.body >= 0 and ACME in " ".join(d.args)


def with_challenge(text: str, port: int) -> str:
    """Let's Encrypt gets an answer on port 80 of each server there. Raises ValueError if one
    answers all visitors before that."""
    edits: list[tuple[int, int, str]] = []
    plain = _plain_servers(text)
    if not plain:
        raise ValueError("The site does not listen on port 80, where Let's Encrypt looks.")
    for d in plain:
        for x in d.all("listen"):
            _secure_listen(x.args)  # refuses another port
        pad = rules.indent(text, d.start) + "    "
        answers = [x for x in d.block if x.name in ("return", "rewrite", "if")]
        if any(x.name != "return" for x in answers) or (answers and d.all("location")):
            raise ValueError(
                "A server of the site on port 80 has a return, rewrite or if that can answer "
                "before Let's Encrypt gets in. Use a DNS record, or change it in Nginx UI."
            )
        if any(_is_challenge(x) for x in d.block):
            continue
        # Without a sign-in, from any address. These lines are taken away with the rule.
        limited = any(x.name in ("allow", "deny", "auth_basic", "include") for x in d.block)
        extra = [f"allow all; # {MARK}", f"auth_basic off; # {MARK}"] if limited else []
        lines = f"\n{pad}".join(_challenge(port, extra))
        if answers:
            one = answers[0]
            moved = f"location / {{\n{pad}    {text[one.start : one.end]}\n{pad}}}"
            edits.append((one.start, one.end, f"{lines}\n\n{pad}{moved}"))
        else:
            names = [x for x in d.block if x.name in ("server_name", "listen")]
            at = max((x.end for x in names), default=d.body)
            edits.append(rules.after(text, at, "", f"\n{pad}{lines}"))
    return rules.splice(text, edits)


def challenged(text: str) -> bool:
    """Whether Let's Encrypt gets an answer on port 80 already."""
    plain = _plain_servers(text)
    return bool(plain) and all(any(_is_challenge(x) for x in d.block) for d in plain)


def taken(sites: list[Any], server: str, domains: list[str]) -> str:
    """A site that is on and has one of these names. nginx would only use the first of them."""
    for s in sites:
        if s.server == server and s.status != "disabled":
            both = set(domains) & {n.lower() for p in s.servers for n in p.name.split()}
            if both:
                return f"{sorted(both)[0]} is a name of the site {s.name} already."
    return ""
