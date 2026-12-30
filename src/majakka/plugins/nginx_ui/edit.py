"""The drawers of the Nginx UI plugin: a site, and a rule with its users."""

from __future__ import annotations

import hashlib
from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Cell,
    DrawerContent,
    DrawerGroup,
    Fields,
    FieldType,
    InputField,
    Rows,
    Text,
    rows_of,
)

from . import adding, pages, passwords, placeholder, sites
from .rules import Part, Rule
from .state import Site, State

KIND_CHOICES = {
    "any": "Networks without a password, and everyone else signs in",
    "networks": "Only networks",
    "password": "Only who signs in, from anywhere",
}


class Wrong(ValueError):
    """What is wrong, by the name of the field."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__(" ".join(fields.values()))
        self.fields = fields


# ------------------------------------------------------------------ a site
def access_name(at: str) -> str:
    return f"access_{at.replace('.', '_')}"


def seen(s: Site) -> str:
    """Changes with what the fields of the drawer are about."""
    found = [(p.at, p.name, p.rule, p.lists) for p in s.parts]
    return hashlib.sha256(repr((found, s.page)).encode()).hexdigest()[:16]


def _can_change(p: Part) -> bool:
    """Not if it has access rules of its own: a rule would come on top of those."""
    return bool(p.rule) or not (p.own or p.password or p.everyone or p.no_password)


def _access(state: State, s: Site, p: Part) -> Text | Fields:
    location = "." in p.at
    label = (f"Location {p.name}" if location else "Who gets in")[:100]
    if not _can_change(p):
        shown = pages.own(state, s, p)
        text = shown.text if isinstance(shown, Cell) else str(shown)
        return Text(label=label, text=f"{text}. Change that in Nginx UI.")
    none = "As the server" if location else "No rule"
    if p.lists:
        none = f"Access list {pages.list_names(state, s.server, p.lists)}"
    choices = {"": none} | ({p.rule: pages.title(p.rule)} if p.rule else {})
    choices |= {r.file: pages.title(r.file) for r in state.rules if r.server == s.server and r.rule}
    return Fields(
        fields=[
            InputField(
                name=access_name(p.at),
                label=label,
                type=FieldType.SELECT,
                choices=choices,
                default=p.rule,
                help="It only sends visitors on, before nginx looks at a rule."
                if p.redirect
                else "",
            )
        ]
    )


def changes(state: State, s: Site, params: dict[str, str]) -> dict[str, str]:
    """The parts that get another rule, or none (empty). Raises Wrong."""
    found, wrong = {}, {}
    for p in s.parts:
        name = access_name(p.at)
        rule = params.get(name, p.rule)
        if rule == p.rule or not _can_change(p):
            continue
        here = state.on(rule, s.server) if rule else None
        if rule and (here is None or here.rule is None):
            wrong[name] = "Choose a rule that is there."
        elif p.lists and here and here.rule and here.rule.kind != "networks":
            wrong[name] = "Only a rule of only networks can take the place of an access list."
        found[p.at] = rule
    if wrong:
        raise Wrong(wrong)
    return found


def page(s: Site, params: dict[str, str]) -> tuple[str, str] | None:
    """The new title and text of its placeholder page, if they change. Raises Wrong."""
    if s.page is None or "page_title" not in params:
        return None
    try:
        title = placeholder.check_title(params["page_title"])
    except ValueError as exc:
        raise Wrong({"page_title": str(exc)}) from exc
    try:
        text = placeholder.check_text(title, params.get("page_text", ""))
    except ValueError as exc:
        raise Wrong({"page_text": str(exc)}) from exc
    return (title, text) if (title, text) != s.page else None


def _https(state: State, s: Site) -> DrawerGroup:
    now, has = state.used_by(s), sites.has_https(s.parts)
    names = ", ".join(c.name for c in now)
    keep = (f"As it is: {names}" if names else "As it is") if has else "None: only HTTP"
    found = adding.choices(state, s.server, sites.names_of(s.parts))
    if len(now) == 1:
        found.pop(f"have:{now[0].id}", None)
    fields = adding.https_fields({"": keep} | found, redirect=not has)
    hint = "" if has else "With a certificate, it gets the same servers for HTTPS, on port 443."
    return DrawerGroup(title="HTTPS", hint=hint, parts=[Fields(fields=fields)])


def _facts(state: State, s: Site) -> list[DrawerGroup]:
    """Each server of a site that cannot be changed here."""
    groups = []
    for server in s.servers:
        parts: list[Any] = []
        for p in s.parts:
            if p.at != server.at and not p.at.startswith(f"{server.at}."):
                continue
            shown = pages.title(p.rule) if p.rule else pages.own(state, s, p)
            text = shown.text if isinstance(shown, Cell) else str(shown)
            label = f"Location {p.name}" if "." in p.at else "Who gets in"
            parts.append(Text(label=label[:100], text=text))
        groups.append(DrawerGroup(title=f"Server {server.name}"[:80], parts=parts))
    return groups


def site(state: State, s: Site, busy: bool = False, problem: str = "") -> DrawerContent:
    """``problem``: why the last change of it failed."""
    where = f"On {s.server}" if state.several else ""
    said = ""
    if s.made_by:
        said = f"{s.made_by} makes this site, so Majakka does not change it."
    elif s.problem:
        said = s.problem
    elif busy:
        said = "This site is being changed. Wait until that is done."
    elif not s.servers:
        said = "This site has no servers."
    notes: list[Any] = [Text(text=said, status=HealthStatus.WARNING)] if said else []
    if problem:
        text = f"The last change failed. {problem}"
        notes.append(Text(text=text, status=HealthStatus.CRITICAL))
    if s.status == "maintenance":
        text = "This site is in maintenance: visitors see the maintenance page of Nginx UI."
        notes.append(Text(text=text, status=HealthStatus.WARNING))
    elif s.status != "enabled":
        notes.append(Text(text="This site is not on now.", hint=True))
    first = [DrawerGroup(title="Site", parts=notes)] if notes else []
    if said:
        return DrawerContent(name=s.name, subtitle=where, columns=[[*first, *_facts(state, s)]])
    groups = []
    for server in s.servers:
        inside = [p for p in s.parts if p.at.startswith(f"{server.at}.")]
        groups.append(
            DrawerGroup(
                title=f"Server {server.name}"[:80],
                hint=f"Listens on {server.listen}"[:500] if server.listen else "",
                parts=[_access(state, s, p) for p in (server, *inside)],
            )
        )
    if s.page:
        fields = Fields(fields=adding.page_fields(now=s.page))
        groups.insert(0, DrawerGroup(title="Placeholder page", parts=[fields]))
    params = {"site": s.key, "seen": seen(s)}
    return DrawerContent(
        name=s.name,
        subtitle=where,
        columns=[[*first, *groups], [_https(state, s)]],
        save=Button(action="edit_site", label="Save", params=params),
    )


# ------------------------------------------------------------------ a rule
def _servers(state: State, there: set[str] | None) -> list[DrawerGroup]:
    if not state.several:
        return []
    fields = [
        InputField(
            name=pages.on_name(s.id),
            label=s.name,
            type=FieldType.BOOL,
            default=there is None or s.name in there,
        )
        for s in state.servers
    ]
    return [DrawerGroup(title="On these servers", parts=[Fields(fields=fields)])]


def _name(default: str, help_: str) -> InputField:
    return InputField(
        name="name",
        label="Name",
        required=True,
        max_length=60,
        placeholder="internal-or-auth",
        default=default or None,
        help=help_,
    )


def add_rule(state: State) -> DrawerContent:
    kind = InputField(
        name="kind",
        label="Who gets in",
        type=FieldType.SELECT,
        choices=KIND_CHOICES,
        default="any",
        help="It cannot be changed later.",
    )
    now = Rule(file="/etc/nginx/.htpasswd")
    fields = [f for k in pages.KINDS for f in pages.rule_fields(now, k, {"kind": k})]
    name = _name("", "Letters, digits, - and _.")
    groups = [
        DrawerGroup(title="Rule", parts=[Fields(fields=[name, kind])]),
        DrawerGroup(title="Who gets in", parts=[Fields(fields=fields)]),
        *_servers(state, None),
    ]
    save = Button(action="add_rule", label="Add")
    return DrawerContent(columns=[groups], save=save)


USERS = Rows(
    name="users",
    columns=[
        InputField(name="user", label="User", placeholder="ann", max_length=64),
        InputField(
            name="password",
            label="Password",
            type=FieldType.SECRET,
            placeholder="Password",
            max_length=128,
        ),
    ],
    add="Add User",
)
Found = dict[str, dict[str, str] | None]  # by server: the users and their hashes, or no file


def _users(state: State, path: str, found: Found | str) -> tuple[DrawerGroup, list[str]]:
    """The users of its password file, and their names. ``found``: or why they are not known."""
    title = "Users"
    if isinstance(found, str):
        text = Text(text=f"The users cannot be read. {found}", status=HealthStatus.WARNING)
        return DrawerGroup(title=title, parts=[text]), []
    names = sorted({n for own in found.values() for n in own or {}})
    parts: list[Any] = []

    def warn(text: str) -> None:
        parts.append(Text(text=text, status=HealthStatus.WARNING))

    if gone := [s for s, own in found.items() if own is None]:
        there = f" on {', '.join(gone)}" if state.several else ""
        warn(f"{path} is not there{there}: nobody can sign in. Add a user to make it.")
    weak, differ = [], []
    for name in names:
        hashes = {server: (own or {}).get(name, "") for server, own in found.items()}
        if any(h and not passwords.kind(h)[1] for h in hashes.values()):
            weak.append(name)
        if missing := [s for s, h in hashes.items() if not h]:
            warn(f"{name} is not on {', '.join(missing)}. Set the password again to add it.")
        elif len(set(hashes.values())) > 1:
            differ.append(name)
    if weak:
        warn(f"Their passwords are stored in a weak way, so set them again: {', '.join(weak)}.")
    if differ:
        warn(f"They have another password on each server: {', '.join(differ)}.")
    hint = f"Who can sign in, from {path}. Every site that uses this file has them."
    parts.append(USERS.model_copy(update={"rows": [[n, None] for n in names]}))
    return DrawerGroup(title=title, hint=hint[:500], parts=parts), names


def user_changes(params: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """The passwords to set by user, and the users to remove. Only of those that the drawer
    showed: others may have been added meanwhile. Raises Wrong."""
    if "users" not in params:
        return {}, []
    had = [x for x in params.get("had", "").split("\n") if x]
    new: dict[str, str] = {}
    names: list[str] = []
    wrong: dict[str, str] = {}
    for i, (name, password) in enumerate(rows_of(params, USERS)):
        try:
            passwords.check_user(name or "")
            if name in names:
                raise ValueError(f"{name} is there twice.")
            if password is None and name not in had:
                raise ValueError("Enter a password for the new name.")
            if password is not None:
                if password or name not in had:
                    passwords.check_password(password)
                    new[name or ""] = password
        except ValueError as exc:
            wrong[f"users.{i}"] = str(exc)
        names.append(name or "")
    if wrong:
        raise Wrong(wrong)
    return new, [n for n in had if n not in names]


def rule(state: State, file: str, found_users: Found | str) -> DrawerContent:
    """Raises ValueError."""
    found = state.of(file)
    now = next((r.rule for r in found if r.rule), None)
    if now is None:
        raise ValueError("This rule has other settings too, or is gone. Change it in Nginx UI.")
    used = state.users_of(file)
    access: list[Any] = []
    if state.differs(file):
        text = "The servers differ: this is what the first one has. Saving makes them the same."
        access.append(Text(text=text, status=HealthStatus.WARNING))
    if now.docker:
        access.append(Text(text=pages.DOCKER, status=HealthStatus.WARNING))
    access.append(Fields(fields=pages.rule_fields(now, now.kind, {})))
    name = _name(pages.title(file), "The sites that use the rule follow.")
    groups = [
        DrawerGroup(title="Rule", parts=[Fields(fields=[name])]),
        DrawerGroup(title="Who gets in", parts=access),
        *_servers(state, {r.server for r in found}),
    ]
    params = {"rule": file}
    columns = [groups]
    if now.kind != "networks":
        group, names = _users(state, now.file, found_users)
        columns.append([group])
        params["had"] = "\n".join(names)
    many = "1 site uses it" if len(used) == 1 else f"{len(used)} sites use it"
    return DrawerContent(
        name=pages.title(file),
        subtitle=f"{pages.KINDS[now.kind]}. {many}.",
        columns=columns,
        save=Button(action="save_rule", label="Save", params=params),
        delete=None if used else pages.delete_rule(file, now, used),
    )
