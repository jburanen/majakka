"""What was last read from Nginx UI: nothing that is secret, and no files as they are."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from .certs import Certificate, same_file
from .rules import Part, Rule

MAIN = "main"  # the name of Nginx UI itself, next to its nodes


class Server(BaseModel):
    """Nginx UI itself (id 0), or one of its nodes."""

    id: int
    name: str
    problem: str = ""
    version: str = ""  # of Nginx UI
    nginx: str = ""  # the version of nginx, such as nginx/1.29.4; empty if it is not known


class Site(BaseModel):
    server: str
    name: str
    status: str = ""  # enabled, disabled or maintenance
    parts: list[Part] = []
    serves: str = ""  # see rules.Serves; empty if it is not known
    # Of its includes, and its rules that let nobody in without one: those that ask for a password.
    passwords: list[str] = []
    files: list[str] = []  # the password files of the site and its includes, not of rules
    page: tuple[str, str] | None = None  # the title and text of its placeholder page
    made_by: str = ""  # an ingress, which would undo changes
    problem: str = ""

    @property
    def key(self) -> str:
        return f"{self.server}/{self.name}"

    @property
    def servers(self) -> list[Part]:
        return [p for p in self.parts if "." not in p.at]

    def rules(self) -> list[str]:
        return list(dict.fromkeys(p.rule for p in self.parts if p.rule))

    def lists(self) -> list[str]:
        return list(dict.fromkeys(x for p in self.parts for x in p.lists))

    def asks(self, part: Part) -> bool:
        """For a password, in the site or a file that it includes."""
        return part.password or any(i in self.passwords for i in (part.rule, *part.includes))

    def open_servers(self) -> list[Part]:
        """Those that anyone who reaches them gets into."""
        return [p for p in self.servers if not (p.redirect or p.local or p.limited or self.asks(p))]

    @property
    def public(self) -> bool:
        return self.status == "enabled" and not self.problem and bool(self.open_servers())

    @property
    def partly(self) -> bool:
        """Some of it has a rule and some of it nothing."""
        return bool(self.rules()) and bool(self.open_servers())


class Found(BaseModel):
    """A rule on one server."""

    server: str
    file: str
    rule: Rule | None = None  # None: it has settings that the form does not know
    has_users: bool = True  # whether its password file is there


class State(BaseModel):
    form: Literal[2] = 2
    url: str
    read_at: datetime
    servers: list[Server] = []
    sites: list[Site] = []
    rules: list[Found] = []
    lists: dict[str, str] = {}  # names of access lists, by "<server>/<slug>"
    certificates: list[Certificate] = []
    credentials: dict[str, str] = {}  # names of the access to a DNS, by "<server>/<id>"
    # Those that sites use, as a rule. None: more than networks that get in, or not readable.
    access: dict[str, Rule | None] = {}

    def site(self, key: str) -> Site | None:
        return next((s for s in self.sites if s.key == key), None)

    def certificate(self, key: str) -> Certificate | None:
        return next((c for c in self.certificates if c.key == key), None)

    def sites_with(self, c: Certificate) -> list[Site]:
        """As Nginx UI says, and those that name its file."""
        said = {u.name for u in c.used_by if u.kind == "site"}
        return [
            s
            for s in self.sites
            if s.server == c.server
            and (
                s.name in said or any(same_file(c.path, x) for p in s.parts for x in p.certificates)
            )
        ]

    def used_by(self, s: Site) -> list[Certificate]:
        """The certificates of a site."""
        return [
            c
            for c in self.certificates
            if c.server == s.server and s.key in {x.key for x in self.sites_with(c)}
        ]

    def others_with(self, c: Certificate) -> list[str]:
        """What else uses it, such as streams."""
        there = {s.name for s in self.sites_with(c)}
        return [
            u.name if u.kind == "site" else f"{u.name} ({u.kind})"
            for u in c.used_by
            if u.kind != "site" or u.name not in there
        ]

    def unused(self, c: Certificate) -> bool:
        """Surely: older versions of Nginx UI do not say so."""
        return c.tells_use and not self.sites_with(c) and not self.others_with(c)

    def on(self, file: str, server: str) -> Found | None:
        return next((r for r in self.rules if r.file == file and r.server == server), None)

    def files(self) -> list[str]:
        return sorted({r.file for r in self.rules})

    def of(self, file: str) -> list[Found]:
        return [r for r in self.rules if r.file == file]

    def users_of(self, file: str) -> list[Site]:
        return [s for s in self.sites if file in s.rules()]

    def differs(self, file: str) -> bool:
        found = [r.rule for r in self.of(file)]
        return any(_bare(r) != _bare(found[0]) for r in found)

    @property
    def several(self) -> bool:
        return len(self.servers) > 1


def _bare(rule: Rule | None) -> tuple[object, ...] | None:
    if rule is None:
        return None
    return rule.kind, sorted(n.value for n in rule.networks), rule.realm, rule.file
