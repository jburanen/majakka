"""Rules: who gets in. Some networks, users with a password, or either of them ("satisfy any").

Each is a snippet in the folder of nginx, as the plugin Access Gate for Nginx UI makes it, and sites
include it. Changes add, replace or remove single lines: the rest of a file stays as it is.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Iterator
from typing import Literal

from pydantic import BaseModel

from . import placeholder
from .conf import ConfError, Directive, parse, servers, word

FOLDER = "snippets"
ANY_NAME = "(any name)"  # of a server without one
ACME = "/.well-known/acme-challenge"
MARK = "access-gate:acme"  # as Access Gate writes it, so that each can remove what the other added
# What Nginx UI writes above its own "allow all" for Let's Encrypt, in sites with an access list.
MARK_UI = "# nginx-ui: keep the ACME challenge reachable"
_OWN = {"satisfy", "allow", "deny", "auth_basic", "auth_basic_user_file", "auth_request"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}", re.ASCII)
_FILE = re.compile(r"[\w./@+-]{1,300}", re.ASCII)
_LIST = re.compile(r"(?:.*/)?nginx-ui/access/([A-Za-z0-9._-]+)\.conf")
LISTS = "nginx-ui/access"  # the folder of access lists
_REDIRECTS = {"301", "302", "303", "307", "308"}
_DOCKER = ipaddress.ip_network("172.16.0.0/12")
Kind = Literal["any", "networks", "password"]
HEADS: dict[Kind, str] = {
    "any": "# Listed networks get in without a password, everyone else must sign in.",
    "networks": "# Only listed networks get in.",
    "password": "# Everyone must sign in.",
}
# The settings of each kind, all of them and no others.
_HAS: dict[Kind, set[str]] = {
    "any": {"satisfy", "deny", "allow", "auth_basic", "auth_basic_user_file"},
    "networks": {"deny", "allow"},
    "password": {"auth_basic", "auth_basic_user_file"},
}
_GATE_HEAD = "# Managed by the Access Gate plugin for Nginx UI; edits here are overwritten."


# ------------------------------------------------------------------ the snippet
class Network(BaseModel):
    value: str
    note: str = ""


class Rule(BaseModel):
    kind: Kind = "any"
    networks: list[Network] = []  # not for "password"
    realm: str = "Restricted"  # this and the file: not for "networks"
    file: str = ""  # with the users

    @property
    def docker(self) -> bool:
        """It lets in addresses that Docker uses for its own networks."""
        return any(
            ipaddress.ip_network(n.value, strict=False).overlaps(_DOCKER)
            for n in self.networks
            if ":" not in n.value and n.value[:1].isdigit()
        )


def check_name(name: str) -> str:
    if not _NAME.fullmatch(name):
        raise ValueError("A name has up to 60 letters, digits, - and _.")
    return name


def check_file(path: str) -> str:
    path = path.strip()
    if not _FILE.fullmatch(path) or ".." in path or not path.endswith(".htpasswd"):
        raise ValueError(
            "The password file is in the folder of nginx, and its name ends in .htpasswd, such as "
            "/etc/nginx/.htpasswd: Nginx UI only accepts users in such a file."
        )
    return path


def networks(text: str) -> list[Network]:
    """One on each line, with a remark after "#"."""
    found: dict[str, Network] = {}
    for line in text.splitlines():
        value, _, note = line.partition("#")
        note = " ".join("".join(c if c.isprintable() else " " for c in note).split())[:100]
        for one in re.split(r"[\s,;]+", value.strip()):
            if not one:
                continue
            try:
                net = ipaddress.ip_network(one, strict=False)
            except ValueError as exc:
                raise ValueError(
                    f"{one[:60]!r} is not an address or range, such as 192.0.2.0/24."
                ) from exc
            if net.prefixlen == 0:
                raise ValueError(f"{one} is everyone: that keeps nobody out.")
            said = _short(net)
            found.setdefault(said, Network(value=said, note=note))
    if not found:
        raise ValueError("Enter at least one network that gets in.")
    return list(found.values())


def _same(value: str) -> str:
    try:
        return str(ipaddress.ip_network(value, strict=False))
    except ValueError:
        return value


def _note(text: str, d: Directive) -> str:
    rest = text[d.end :].partition("\n")[0].strip()
    return rest.removeprefix("#").strip() if rest.startswith("#") else ""


def is_any(text: str) -> bool:
    """Whether a snippet is about "satisfy any", also if it is none that can be changed here."""
    try:
        return any(d.name == "satisfy" and d.args == ["any"] for d in parse(text))
    except ConfError:
        return False


def read_rule(text: str) -> Rule | None:
    """None if there is anything else in it, or it does not keep out who has no password."""
    try:
        found = parse(text)
    except ConfError:
        return None
    by: dict[str, list[Directive]] = {}
    for d in found:
        by.setdefault(d.name, []).append(d)
    once = {"satisfy": ["any"], "deny": ["all"]}
    kind = next((k for k, names in _HAS.items() if by.keys() == names), None)
    if kind is None:
        return None
    if any(len(v) != 1 for k, v in by.items() if k != "allow") or any(d.body >= 0 for d in found):
        return None
    if any(k in by and by[k][0].args != v for k, v in once.items()):
        return None
    if any(len(d.args) != 1 for d in found):
        return None
    if kind != "networks" and by["auth_basic"][0].args == ["off"]:
        return None
    allowed = by.get("allow", [])
    if allowed and max(d.start for d in allowed) > by["deny"][0].start:
        return None
    for d in allowed:
        try:
            if ipaddress.ip_network(d.args[0], strict=False).prefixlen == 0:
                return None
        except ValueError:  # "all" lets everyone in, and "unix:" is not for this form
            return None
    if kind == "networks":
        return Rule(
            kind=kind, networks=[Network(value=d.args[0], note=_note(text, d)) for d in allowed]
        )
    return Rule(
        kind=kind,
        networks=[Network(value=d.args[0], note=_note(text, d)) for d in allowed],
        realm=by["auth_basic"][0].args[0],
        file=by["auth_basic_user_file"][0].args[0],
    )


def _allow(n: Network) -> str:
    return f"allow {n.value};" + (f"  # {n.note}" if n.note else "")


def _nets(rule: Rule) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    all_ = [ipaddress.ip_network(n.value, strict=False) for n in rule.networks]
    four = [n for n in all_ if isinstance(n, ipaddress.IPv4Network)]
    six = [n for n in all_ if isinstance(n, ipaddress.IPv6Network)]
    return [*ipaddress.collapse_addresses(four), *ipaddress.collapse_addresses(six)]


def only_in(one: Rule, other: Rule) -> list[str]:
    """The networks that the first lets in and the second does not, or not all of it."""
    covers = _nets(other)

    def covered(n: ipaddress.IPv4Network | ipaddress.IPv6Network) -> bool:
        return any(
            n.version == m.version and n.network_address in m and n.prefixlen >= m.prefixlen
            for m in covers
        )

    return [_short(n) for n in _nets(one) if not covered(n)]


def _short(net: ipaddress.IPv4Network | ipaddress.IPv6Network) -> str:
    return str(net.network_address) if net.prefixlen == net.max_prefixlen else str(net)


def new_rule(rule: Rule) -> str:
    lines = [HEADS[rule.kind]]
    if rule.kind == "any":
        lines += ["satisfy any;", ""]
    if rule.kind != "password":
        lines += [*map(_allow, rule.networks), "deny  all;", ""]
    if rule.kind != "networks":
        lines += [f"auth_basic           {word(rule.realm)};"]
        lines += [f"auth_basic_user_file {word(rule.file)};", ""]
    return "\n".join(lines)


def change_rule(text: str, rule: Rule) -> str:
    """Only what differs. Remarks and what Nginx UI writes above it stay."""
    old = read_rule(text)
    if old is None:
        raise ValueError("This snippet has other settings too: change it in Nginx UI.")
    if old.kind != rule.kind:
        raise ValueError("This snippet is a rule of another type. Reload the page.")
    found = parse(text)
    allowed = [d for d in found if d.name == "allow"]
    wanted = {_same(n.value): n for n in rule.networks}
    edits: list[tuple[int, int, str]] = []
    for d, was in zip(allowed, old.networks, strict=True):
        new = wanted.pop(_same(d.args[0]), None)
        if new is None:
            edits.append((*_line(text, d), ""))
        elif new.note != was.note:
            end = text.find("\n", d.end)
            edits.append((d.start, len(text) if end < 0 else end, _allow(new)))
    if wanted:
        deny = next(d for d in found if d.name == "deny")
        added = "".join(f"{_allow(n)}\n" for n in wanted.values())
        edits.append((deny.start, deny.start, added))
    for name, value in (("auth_basic", rule.realm), ("auth_basic_user_file", rule.file)):
        edits += [(*d.spans[0], word(value)) for d in found if d.name == name and d.args != [value]]
    text = splice(text, edits)
    if text.startswith(_GATE_HEAD):  # not true any more
        text = text.removeprefix(_GATE_HEAD).lstrip("\r\n")
    return text


# ------------------------------------------------------------------ edits
def splice(text: str, edits: Iterable[tuple[int, int, str]]) -> str:
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def _line(text: str, d: Directive) -> tuple[int, int]:
    """All of its line with a remark after it, if nothing else is there."""
    start = text.rfind("\n", 0, d.start) + 1
    end = text.find("\n", d.end)
    end = len(text) if end < 0 else end + 1
    rest = text[d.end : end].strip()
    if text[start : d.start].strip() or (rest and not rest.startswith("#")):
        return d.start, d.end
    return start, end


def indent(text: str, at: int) -> str:
    line = text[text.rfind("\n", 0, at) + 1 : at]
    return line[: len(line) - len(line.lstrip())]


def after(text: str, at: int, pad: str, line: str) -> tuple[int, int, str]:
    """A new line after what ends at ``at``, and after a remark there."""
    end = text.find("\n", at)
    end = len(text) if end < 0 else end
    rest = text[at:end].strip()
    if not rest or rest.startswith("#"):
        return end, end, f"\n{pad}{line}"
    return at, at, f"\n{pad}{line}\n{pad}"


def _walk(block: Iterable[Directive]) -> Iterator[Directive]:
    for d in block:
        yield d
        yield from _walk(d.block)


# ------------------------------------------------------------------ what a site has
class Part(BaseModel):
    """A server or a location, by where it is: "1" is the second server, "1.0" its first
    location."""

    at: str
    name: str
    listen: str = ""
    rule: str = ""  # the file of the snippet
    lists: list[str] = []  # access lists of Nginx UI
    own: bool = False  # allow, deny and the like in the site itself
    password: bool = False  # auth_basic in the site itself
    password_file: str = ""  # with the users of that
    includes: list[str] = []  # other files, which may ask for a password too
    redirect: bool = False  # it only sends visitors on
    to_https: bool = False  # and that to the same name on port 443
    local: bool = False  # only this machine reaches it
    acme: bool = False
    everyone: bool = False  # "allow all": whatever its server says
    no_password: bool = False  # "auth_basic off"
    certificates: list[str] = []  # their files, as they are written there

    @property
    def limited(self) -> bool:
        return bool(self.rule or self.lists or self.own or self.password)


def _included(d: Directive) -> str:
    return d.args[0].replace("\\", "/") if d.name == "include" and len(d.args) == 1 else ""


def rule_of(d: Directive, files: Iterable[str]) -> str:
    """The rule that this directive includes, however its path is written."""
    path = _included(d)
    return next((f for f in files if path and f"/{path}".endswith(f"/{FOLDER}/{f}")), "")


def is_local(listen: str) -> bool:
    at = listen.lower()
    if at.startswith("unix:"):
        return True
    host = at[1 : at.find("]")] if at.startswith("[") else at.rpartition(":")[0] or at
    return host in ("localhost", "::1") or host.startswith("127.")


def _part(d: Directive, at: str, files: list[str]) -> Part:
    part = Part(at=at, name=" ".join(d.args))
    part.certificates = [x.args[0] for x in d.all("ssl_certificate") if x.args]
    for x in d.block:
        if rule := rule_of(x, files):
            part.rule = rule
        elif path := _included(x):
            if found := _LIST.fullmatch(path):
                part.lists.append(found[1])
            elif not re.search(r"[*?\[]", path):
                part.includes.append(path)
        elif x.name in ("auth_basic", "auth_basic_user_file"):
            part.password |= x.name == "auth_basic" and x.args != ["off"]
            if x.name == "auth_basic_user_file" and x.args:
                part.password_file = x.args[0]
            part.no_password |= x.name == "auth_basic" and x.args == ["off"]
        elif x.name == "allow" and x.args == ["all"]:
            part.everyone = True
        elif x.name in _OWN - {"satisfy"} and x.args not in (["all"], ["off"]):
            part.own = True
        elif x.name == "deny":
            part.own = True
    return part


def only_redirects(d: Directive) -> bool:
    """A server that only sends visitors on: by itself, or with a "location /" for that next to
    the one for Let's Encrypt."""

    def sends(block: list[Directive]) -> bool:
        return any(x.name == "return" and x.args[:1] and x.args[0] in _REDIRECTS for x in block)

    inside = [x for x in d.block if x.name == "location"]
    if not inside:
        return sends(d.block)
    rest = [x for x in inside if ACME not in " ".join(x.args)]
    return (
        len(rest) == 1
        and rest[0].args == ["/"]
        and all(x.name == "return" for x in rest[0].block)
        and sends(rest[0].block)
    )


def _to_https(d: Directive, names: list[str]) -> bool:
    """Whether a server that only redirects does so to its own names, on the usual port."""
    inside = [x for x in d.block if x.name == "location" and x.args == ["/"]]
    found = [x for b in (d, *inside) for x in b.all("return") if len(x.args) == 2]
    own = {"$host", "$server_name", "$http_host", *names}
    return bool(found) and all(
        (at := re.match(r"https://([^/:?]+?)(?::443)?(?:[/?]|\$request_uri|\$uri|$)", x.args[1]))
        and at[1] in own
        for x in found
    )


def parts(text: str, files: list[str]) -> list[Part]:
    """The servers of a site, each followed by its locations. Raises ConfError."""
    out = []

    def locations(block: Directive, at: str) -> None:
        inside = [d for d in block.block if d.name == "location" and d.body >= 0]
        for i, d in enumerate(inside):
            if d.args == [placeholder.NAME]:
                continue  # visitors only get there through the location above it
            part = _part(d, f"{at}.{i}", files)
            part.acme = ACME in part.name
            out.append(part)
            locations(d, part.at)

    for i, d in enumerate(servers(parse(text))):
        part = _part(d, str(i), files)
        part.name = " ".join(a for x in d.all("server_name") for a in x.args) or ANY_NAME
        listens = [x.args[0] for x in d.all("listen") if x.args]
        part.listen = ", ".join(" ".join(x.args) for x in d.all("listen")) or "80"
        part.local = bool(listens) and all(map(is_local, listens))
        part.redirect = only_redirects(d)
        part.to_https = part.redirect and _to_https(d, part.name.split())
        out.append(part)
        locations(d, part.at)
    return out


Serves = Literal["proxy", "app", "files", "redirect", "page", "other"]
_APPS = {"fastcgi_pass", "uwsgi_pass", "scgi_pass"}


def serves(text: str) -> Serves:
    """What visitors of a site mostly get: a site with several things is the first of these that it
    has. Those only for Let's Encrypt do not count. Raises ConfError."""

    def inside(block: Iterable[Directive]) -> Iterator[Directive]:
        for d in block:
            if d.name == "location" and ACME in " ".join(d.args):
                continue
            yield d
            yield from inside(d.block)

    found = [d for s in servers(parse(text)) for d in inside(s.block)]
    names = {d.name for d in found}
    if any(d.name == "location" and d.args == [placeholder.NAME] for d in found):
        return "page"
    if names & {"proxy_pass", "grpc_pass"}:
        return "proxy"
    if names & _APPS:
        return "app"
    if names & {"root", "alias"}:
        return "files"
    for d in found:
        # "return https://..." alone is a redirect too.
        if d.name == "return" and d.args:
            if d.args[0] in _REDIRECTS or re.match(r"https?://|\$scheme", d.args[0]):
                return "redirect"
        if d.name == "rewrite" and d.args[-1:] in (["permanent"], ["redirect"]):
            return "redirect"
    return "other"


def _find(text: str, at: str) -> Directive:
    level, found = servers(parse(text)), None
    for number in at.split("."):
        if not number.isdecimal() or len(number) > 5 or int(number) >= len(level):
            raise ValueError("This is no longer there. Reload the page.")
        found = level[int(number)]
        level = [d for d in found.block if d.name == "location" and d.body >= 0]
    assert found is not None
    return found


# ------------------------------------------------------------------ protecting
def _for_acme(d: Directive) -> str:
    """What this line lets Let's Encrypt past, if it could be one that protect() adds."""
    line = f"{d.name} {' '.join(d.args)};"
    return line if line in ("allow all;", "auth_basic off;") else ""


def _marked_by_ui(text: str, d: Directive) -> tuple[int, int] | None:
    """Where the "allow all" of Nginx UI for Let's Encrypt is, with the line above it."""
    start, end = _line(text, d)
    above = text.rfind("\n", 0, max(start - 1, 0)) + 1
    if d.name == "allow" and d.args == ["all"] and text[above:start].strip() == MARK_UI:
        return above, end
    return None


def protect(
    text: str, rule: str, files: list[str], at: str = "", kind: Kind = "any"
) -> tuple[str, list[str]]:
    """The site with this rule in one server or location, or in all servers that do more than send
    visitors on. Also what could not be done, and why. A rule of only networks takes the place of
    access lists, as it does the same."""
    all_ = parts(text, files)
    chosen = [p for p in all_ if (p.at == at if at else "." not in p.at and not p.redirect)]
    if at and not chosen:
        raise ValueError("This is no longer there. Reload the page.")
    edits, notes = [], []
    for part in chosen:
        replaces = bool(part.lists) and kind == "networks"
        if part.rule == rule and not replaces:
            continue
        block = _find(text, part.at)
        if any(d.name in _OWN for d in block.block) or (part.lists and not replaces):
            notes.append(f"{part.name}: left alone, it has access rules of its own")
            continue
        line = f"include {FOLDER}/{rule};"
        if old := [d for d in block.block if rule_of(d, files) or _LIST.fullmatch(_included(d))]:
            edits.append((old[0].start, old[0].end, line))
            edits += [(*_line(text, d), "") for d in old[1:]]
        else:
            plain = [d for d in block.block if d.name in ("server_name", "listen")]
            names = [d for d in plain if d.name == "server_name"] or plain
            pad = indent(text, names[-1].start if names else block.start)
            pad += "" if names else "    "
            edits.append(after(text, names[-1].end if names else block.body, pad, line))
        if "." in part.at:
            continue
        # Let's Encrypt cannot sign in, and visits from addresses that nobody knows before.
        open_ = "auth_basic off;" if kind == "password" else "allow all;"
        for d in _walk(block.block):
            if d.name == "location" and d.body >= 0 and ACME in " ".join(d.args):
                ours = [x for x in d.block if _for_acme(x) and MARK in _note(text, x)]
                theirs = [s for x in d.block if replaces and (s := _marked_by_ui(text, x))]
                rest = [x for x in d.block if x not in ours and not _marked_by_ui(text, x)]
                if not theirs:
                    rest = [x for x in d.block if x not in ours]
                if any(x.name in _OWN or rule_of(x, files) for x in rest):
                    continue
                edits += [(*span, "") for span in theirs]
                # Those of a rule of another type that this one replaces.
                edits += [(*_line(text, x), "") for x in ours if _for_acme(x) != open_]
                if not any(_for_acme(x) == open_ for x in ours):
                    pad = indent(text, d.start) + "    "
                    edits.append(after(text, d.body, pad, f"{open_} # {MARK}"))
    return splice(text, edits), notes


def unprotect(text: str, files: list[str], at: str = "") -> str:
    """Without the rule in one server or location, or anywhere in the site."""
    blocks = [_find(text, at)] if at else servers(parse(text))
    edits = []
    for block in blocks:
        for d in block.block if at else _walk(block.block):
            if rule_of(d, files):
                edits.append((*_line(text, d), ""))
        if "." in at:
            continue
        for d in _walk(block.block):
            if _for_acme(d) and MARK in _note(text, d):
                edits.append((*_line(text, d), ""))
    return splice(text, edits)


def rename(text: str, old: str, new: str) -> str:
    """A site that includes the file ``new`` in place of ``old``, with the path as it was."""
    edits = [
        (*d.spans[0], word(d.args[0][: -len(old)] + new))
        for d in _walk(parse(text))
        if rule_of(d, [old])
    ]
    return splice(text, edits)


def password_file(text: str) -> str | None:
    """Of a file that a site includes, and that turns on a password. Empty if it does not say
    which, and None if it asks for no password."""
    try:
        found = list(_walk(parse(text)))
    except ConfError:
        return None
    if not any(d.name == "auth_basic" and d.args not in ([], ["off"]) for d in found):
        return None
    return next((d.args[0] for d in found if d.name == "auth_basic_user_file" and d.args), "")
