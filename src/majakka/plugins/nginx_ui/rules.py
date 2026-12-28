"""Rules: networks that get in without a password, while everyone else signs in ("satisfy any").

Each is a snippet in the folder of nginx, as the plugin Access Gate for Nginx UI makes it, and sites
include it. Changes add, replace or remove single lines: the rest of a file stays as it is.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Iterator

from pydantic import BaseModel

from .conf import ConfError, Directive, parse, servers, word

FOLDER = "snippets"
ACME = "/.well-known/acme-challenge"
MARK = "access-gate:acme"  # as Access Gate writes it, so that each can remove what the other added
_OWN = {"satisfy", "allow", "deny", "auth_basic", "auth_basic_user_file", "auth_request"}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}", re.ASCII)
_FILE = re.compile(r"[\w./@+-]{1,300}", re.ASCII)
_LIST = re.compile(r"(?:.*/)?nginx-ui/access/([A-Za-z0-9._-]+)\.conf")
_REDIRECTS = {"301", "302", "303", "307", "308"}
_DOCKER = ipaddress.ip_network("172.16.0.0/12")
HEAD = "# Listed networks get in without a password, everyone else must sign in."
_GATE_HEAD = "# Managed by the Access Gate plugin for Nginx UI; edits here are overwritten."


# ------------------------------------------------------------------ the snippet
class Network(BaseModel):
    value: str
    note: str = ""


class Rule(BaseModel):
    networks: list[Network] = []
    realm: str = "Restricted"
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
                raise ValueError(f"{one} is everyone: nobody would need a password.")
            said = str(net.network_address) if net.prefixlen == net.max_prefixlen else str(net)
            found.setdefault(said, Network(value=said, note=note))
    if not found:
        raise ValueError("Enter at least one network that gets in without a password.")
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
    if by.keys() != {"satisfy", "deny", "allow", "auth_basic", "auth_basic_user_file"}:
        return None
    if any(len(v) != 1 for k, v in by.items() if k != "allow") or any(d.body >= 0 for d in found):
        return None
    if any(by[k][0].args != v for k, v in once.items()):
        return None
    if any(len(d.args) != 1 for d in found) or by["auth_basic"][0].args == ["off"]:
        return None
    allowed = by["allow"]
    if max(d.start for d in allowed) > by["deny"][0].start:
        return None
    for d in allowed:
        try:
            if ipaddress.ip_network(d.args[0], strict=False).prefixlen == 0:
                return None
        except ValueError:  # "all" lets everyone in, and "unix:" is not for this form
            return None
    return Rule(
        networks=[Network(value=d.args[0], note=_note(text, d)) for d in allowed],
        realm=by["auth_basic"][0].args[0],
        file=by["auth_basic_user_file"][0].args[0],
    )


def _allow(n: Network) -> str:
    return f"allow {n.value};" + (f"  # {n.note}" if n.note else "")


def new_rule(rule: Rule) -> str:
    lines = [HEAD, "satisfy any;", "", *map(_allow, rule.networks), "deny  all;", ""]
    lines += [f"auth_basic           {word(rule.realm)};"]
    lines += [f"auth_basic_user_file {word(rule.file)};", ""]
    return "\n".join(lines)


def change_rule(text: str, rule: Rule) -> str:
    """Only what differs. Remarks and what Nginx UI writes above it stay."""
    old = read_rule(text)
    if old is None:
        raise ValueError("This snippet has other settings too: change it in Nginx UI.")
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
    deny = next(d for d in found if d.name == "deny")
    if wanted:
        added = "".join(f"{_allow(n)}\n" for n in wanted.values())
        edits.append((deny.start, deny.start, added))
    for name, value in (("auth_basic", rule.realm), ("auth_basic_user_file", rule.file)):
        d = next(d for d in found if d.name == name)
        if d.args != [value]:
            edits.append((*d.spans[0], word(value)))
    text = _splice(text, edits)
    if text.startswith(_GATE_HEAD):  # not true any more
        text = text.removeprefix(_GATE_HEAD).lstrip("\r\n")
    return text


# ------------------------------------------------------------------ edits
def _splice(text: str, edits: Iterable[tuple[int, int, str]]) -> str:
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


def _indent(text: str, at: int) -> str:
    line = text[text.rfind("\n", 0, at) + 1 : at]
    return line[: len(line) - len(line.lstrip())]


def _after(text: str, at: int, pad: str, line: str) -> tuple[int, int, str]:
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
    includes: list[str] = []  # other files, which may ask for a password too
    redirect: bool = False  # it only sends visitors on
    local: bool = False  # only this machine reaches it
    acme: bool = False
    everyone: bool = False  # "allow all": whatever its server says
    no_password: bool = False  # "auth_basic off"

    @property
    def limited(self) -> bool:
        return bool(self.rule or self.lists or self.own or self.password)


def _included(d: Directive) -> str:
    return d.args[0].replace("\\", "/") if d.name == "include" and len(d.args) == 1 else ""


def rule_of(d: Directive, files: Iterable[str]) -> str:
    """The rule that this directive includes, however its path is written."""
    path = _included(d)
    return next((f for f in files if path and f"/{path}".endswith(f"/{FOLDER}/{f}")), "")


def _is_local(listen: str) -> bool:
    at = listen.lower()
    if at.startswith("unix:"):
        return True
    host = at[1 : at.find("]")] if at.startswith("[") else at.rpartition(":")[0] or at
    return host in ("localhost", "::1") or host.startswith("127.")


def _part(d: Directive, at: str, files: list[str]) -> Part:
    part = Part(at=at, name=" ".join(d.args))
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
            part.no_password |= x.name == "auth_basic" and x.args == ["off"]
        elif x.name == "allow" and x.args == ["all"]:
            part.everyone = True
        elif x.name in _OWN - {"satisfy"} and x.args not in (["all"], ["off"]):
            part.own = True
        elif x.name == "deny":
            part.own = True
    return part


def parts(text: str, files: list[str]) -> list[Part]:
    """The servers of a site, each followed by its locations. Raises ConfError."""
    out = []

    def locations(block: Directive, at: str) -> None:
        inside = [d for d in block.block if d.name == "location" and d.body >= 0]
        for i, d in enumerate(inside):
            part = _part(d, f"{at}.{i}", files)
            part.acme = ACME in part.name
            out.append(part)
            locations(d, part.at)

    for i, d in enumerate(servers(parse(text))):
        part = _part(d, str(i), files)
        part.name = " ".join(a for x in d.all("server_name") for a in x.args) or "(any name)"
        listens = [x.args[0] for x in d.all("listen") if x.args]
        part.listen = ", ".join(" ".join(x.args) for x in d.all("listen")) or "80"
        part.local = bool(listens) and all(map(_is_local, listens))
        part.redirect = not any(x.name == "location" for x in d.block) and any(
            x.name == "return" and x.args[:1] and x.args[0] in _REDIRECTS for x in d.block
        )
        out.append(part)
        locations(d, part.at)
    return out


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
def protect(text: str, rule: str, files: list[str], at: str = "") -> tuple[str, list[str]]:
    """The site with this rule in one server or location, or in all servers that do more than send
    visitors on. Also what could not be done, and why."""
    all_ = parts(text, files)
    chosen = [p for p in all_ if (p.at == at if at else "." not in p.at and not p.redirect)]
    if at and not chosen:
        raise ValueError("This is no longer there. Reload the page.")
    edits, notes = [], []
    for part in chosen:
        if part.rule == rule:
            continue
        block = _find(text, part.at)
        if any(d.name in _OWN for d in block.block) or part.lists:
            notes.append(f"{part.name}: left alone, it has access rules of its own")
            continue
        line = f"include {FOLDER}/{rule};"
        if old := [d for d in block.block if rule_of(d, files)]:
            edits.append((old[0].start, old[0].end, line))
            edits += [(*_line(text, d), "") for d in old[1:]]
        else:
            plain = [d for d in block.block if d.name in ("server_name", "listen")]
            names = [d for d in plain if d.name == "server_name"] or plain
            pad = _indent(text, names[-1].start if names else block.start)
            pad += "" if names else "    "
            edits.append(_after(text, names[-1].end if names else block.body, pad, line))
        if "." in part.at:
            continue
        for d in _walk(block.block):
            # Let's Encrypt cannot sign in.
            if d.name == "location" and d.body >= 0 and ACME in " ".join(d.args):
                if not any(x.name in _OWN or rule_of(x, files) for x in d.block):
                    pad = _indent(text, d.start) + "    "
                    edits.append(_after(text, d.body, pad, f"allow all; # {MARK}"))
    return _splice(text, edits), notes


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
            if d.name == "allow" and d.args == ["all"] and MARK in _note(text, d):
                edits.append((*_line(text, d), ""))
    return _splice(text, edits)


def asks_password(text: str) -> bool:
    """Whether a file that a site includes turns on a password."""
    try:
        return any(
            d.name == "auth_basic" and d.args not in ([], ["off"]) for d in _walk(parse(text))
        )
    except ConfError:
        return False
