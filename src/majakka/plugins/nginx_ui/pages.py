"""What the panels of the Nginx UI plugin show."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any
from urllib.parse import urlencode

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Cell,
    Chart,
    FieldType,
    Form,
    Group,
    InputField,
    Link,
    Links,
    PanelContent,
    Series,
    Stat,
    Stats,
    Table,
    Text,
    chosen_keys,
)

from .passwords import kind
from .rules import ANY_NAME, Part, Rule
from .state import Site, State

HOME = "/plugins/nginx_ui"
ADD = f"{HOME}/pages/add_rule"
DOCKER = (
    "172.16.0.0/12 includes the networks that Docker usually makes. If nginx runs in a container, "
    "it can see the gateway of Docker in place of the real address of visitors, such as over IPv6: "
    "they then get in without a password. Look in the access log of nginx which addresses it sees."
)
# Often on purpose, so not a warning.
PUBLIC = Cell(text="Public", mark="globe")
KINDS: dict[str, str] = {
    "any": "Networks or password",
    "networks": "Only networks",
    "password": "Only password",
}
# The rings: their panels, and in view the part of each that is chosen.
ACCESS, TYPE = "access", "types"
FILTERS = [ACCESS, TYPE]
TYPES = {
    "proxy": "Reverse proxy",
    "files": "Files on the server",
    "redirect": "Redirect",
    "app": "App (FastCGI)",
    "other": "Other",
}
SHOW = {
    "all": "All sites",
    "public": "Public",
    "rule": "With a rule",
    "list": "With an access list",
    "password": "With a password",
}


def rule_href(file: str) -> str:
    return f"{HOME}/pages/rule?{urlencode({'rule': file.removesuffix('.conf')})}"


def site_href(key: str) -> str:
    return f"{HOME}/pages/site?{urlencode({'site': key})}"


def title(file: str) -> str:
    return file.removesuffix(".conf")


def overview(state: State, error: str, read: Button) -> PanelContent:
    on = [s for s in state.sites if s.status == "enabled"]
    public = sum(s.public for s in state.sites)
    ending = [c for c in state.certificates if c.health() in ("soon", "ended", "failed")]
    items = [
        Stat(label="Sites", value=len(state.sites)),
        Stat(label="Enabled", value=len(on)),
        Stat(label="With a rule", value=sum(bool(s.rules()) for s in on)),
        Stat(label="Public", value=public),
        Stat(label="Certificates", value=len(state.certificates)),
        Stat(
            label="Ending soon",
            value=len(ending),
            status=HealthStatus.WARNING if ending else None,
        ),
    ]
    blocks: list[Any] = [Stats(items=items, buttons=[read])]
    if error:
        blocks.append(Text(text=error, status=HealthStatus.CRITICAL))
    for server in state.servers:
        if server.problem:
            blocks.append(
                Text(text=f"{server.name}: {server.problem}", status=HealthStatus.WARNING)
            )
    return PanelContent(blocks=blocks)


def _status(site: Site) -> Cell:
    look = {
        "enabled": (HealthStatus.OK, "Enabled"),
        "maintenance": (HealthStatus.WARNING, "In maintenance"),
    }
    status, text = look.get(site.status, (HealthStatus.UNKNOWN, "Disabled"))
    return Cell(text=text, status=status, dot=True)


def _protection(site: Site) -> Cell:
    if site.problem:
        return Cell(text="Not known", status=HealthStatus.UNKNOWN, info=site.problem[:200])
    if site.partly:
        names = ", ".join(p.name for p in site.open_servers())
        return Cell(text="Partly", status=HealthStatus.WARNING, info=f"Open: {names}"[:200])
    if site.open_servers():
        return PUBLIC
    if not any(p.limited or site.asks(p) for p in site.servers):
        return Cell(text="Nothing to protect", muted=True)
    return Cell(text="Protected", status=HealthStatus.OK)


def _rule_links(files: list[str]) -> Links:
    return Links(links=[Link(text=title(f), href=rule_href(f)) for f in files])


_HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)*", re.ASCII | re.IGNORECASE)


def _address(part: Part, name: str) -> str:
    """Where a browser finds this name of a server, with https if there is a choice. Empty for a
    pattern such as *.example.com, and for a server that only its own machine reaches."""
    if part.local or not _HOST.fullmatch(name):
        return ""
    found = []
    for listen in part.listen.split(", "):
        at, *more = listen.split()
        if at.startswith("unix:") or "quic" in more:
            continue
        port = at if at.isdecimal() else at.rpartition(":")[2]
        port = port if port.isdecimal() else "80"  # an address alone
        usual = "443" if "ssl" in more else "80"
        scheme = "https" if "ssl" in more else "http"
        found.append(f"{scheme}://{name}" + ("" if port == usual else f":{port}"))
    return next((x for x in found if x.startswith("https:")), found[0] if found else "")


def _names(site: Site) -> Links:
    """Each name once, with a button that opens it unless the site is off."""
    found: dict[str, str] = {}
    for p in site.servers:
        for name in p.name.split() if p.name != ANY_NAME else [p.name]:
            at = _address(p, name) if site.status != "disabled" else ""
            if name not in found or (at.startswith("https:") and found[name][:6] != "https:"):
                found[name] = at
    return Links(links=[Link(text=n, open=at or None) for n, at in found.items()])


def _lists(state: State, server: str, slugs: list[str]) -> str:
    return ", ".join(state.lists.get(f"{server}/{x}", x) for x in slugs) or "-"


def _shown(site: Site, show: str) -> bool:
    return {
        "public": site.public,
        "rule": bool(site.rules()),
        "list": bool(site.lists()),
        "password": any(site.asks(p) for p in site.parts),
    }.get(show, True)


def _choose(state: State) -> list[InputField]:
    choices = {f: title(f) for f in state.files() if any(r.rule for r in state.of(f))}
    if not choices:
        return []
    return [
        InputField(
            name="rule",
            label="Apply Rule:",
            type=FieldType.SELECT,
            choices=choices,
            narrow=True,
        )
    ]


def _protect(state: State, params: dict[str, str]) -> list[Button]:
    buttons = []
    if _choose(state):
        buttons.append(Button(action="protect", label="Protect", icon="shield", params=params))
    buttons.append(
        Button(action="unprotect", label="Take the rule away", icon="undo", params=params)
    )
    return buttons


def _access(state: State, site: Site) -> tuple[str, str]:
    """The one part of the ring that a site is in, and what it is called. What lets anyone in
    comes first, and then what decides it."""
    if site.problem:
        return "unknown", "Not known"
    if site.partly:
        return "partly", "Partly public"
    if site.open_servers():
        return "public", "Public"
    if files := site.rules():
        return f"rule {files[0]}", title(files[0])
    if slugs := site.lists():
        name = state.lists.get(f"{site.server}/{slugs[0]}", slugs[0])
        return f"list {name}", f"{name} (access list)"
    if site.files:
        return f"file {site.files[0]}", site.files[0] or "Another password file"
    if any(p.limited for p in site.servers):
        return "own", "Rules of their own"
    return "none", "Nothing to protect"


def _type(state: State, site: Site) -> tuple[str, str]:
    return (site.serves, TYPES[site.serves]) if site.serves in TYPES else ("unknown", "Not known")


_PART_OF = {ACCESS: _access, TYPE: _type}


def _left(state: State, view: dict[str, str], skip: str = "") -> list[Site]:
    """The sites that are chosen in the rings, but not by ``skip``, a ring itself: it still shows
    all of its parts to choose from."""
    left = state.sites
    for by, part_of in _PART_OF.items():
        parts = {s.key: part_of(state, s)[0] for s in state.sites}
        chosen = None if by == skip else chosen_keys(view.get(by, ""), set(parts.values()))
        if chosen is not None:
            left = [s for s in left if parts[s.key] in chosen]
    return left


def ring(state: State, by: str, view: dict[str, str]) -> PanelContent:
    found = [_PART_OF[by](state, s) for s in _left(state, view, skip=by)]
    if not found:
        return PanelContent(blocks=[Text(text="No sites to show.")])
    names, counts = dict(found), Counter(key for key, _ in found)
    keys = sorted(counts, key=lambda k: (-counts[k], names[k].lower()))
    chart = Chart(
        kind="ring",
        title="",
        unit="sites",
        labels=[names[k] for k in keys],
        keys=keys,
        filter=by,
        series=[Series(name="Sites", values=[counts[k] for k in keys])],
    )
    return PanelContent(blocks=[chart])


def sites(state: State, view: dict[str, str], read: Button) -> PanelContent:
    show = view.get("show", "all")
    show = show if show in SHOW else "all"
    rows, keys = [], []
    for s in _left(state, view):
        if not _shown(s, show):
            continue
        row: list[Any] = [_status(s), Cell(text=s.name, href=site_href(s.key))]
        if state.several:
            row.append(s.server)
        row += [
            _protection(s),
            _rule_links(s.rules()),
            _lists(state, s.server, s.lists()),
            "Yes" if any(s.asks(p) for p in s.parts) else "-",
            _names(s),
        ]
        rows.append(row)
        keys.append(s.key)
    where = ["Server"] if state.several else []
    columns = ["Status", "Site", *where, "Access", "Rule", "Access list", "Password", "Names"]
    pick = InputField(
        name="show", label="Show", type=FieldType.SELECT, choices=SHOW, default=show, narrow=True
    )
    select = _protect(state, {})
    select.append(Button(action="enable", label="Enable, or end maintenance", icon="run"))
    select.append(Button(action="maintenance", label="Put in maintenance", icon="barrier"))
    select.append(Button(action="disable", label="Disable", icon="stop", danger=True))
    return PanelContent(
        blocks=[
            Table(
                columns=columns,
                fixed=["Status", "Site", "Access", "Rule", "Access list", "Password"],
                rows=rows,
                keys=keys,
                search=True,
                page_size=50,
                tools=[Button(action="new_site", label="Add a site", icon="add"), read],
                filters=[pick],
                select=select,
                fields=_choose(state),
                favorites=True,
                empty="No sites to show.",
            )
        ]
    )


def _own(state: State, site: Site, part: Part) -> Any:
    if part.rule:
        return _rule_links([part.rule])
    said = []
    if part.lists:
        said.append(f"Access list {_lists(state, site.server, part.lists)}")
    if part.own:
        said.append("Rules of its own")
    if site.asks(part):
        said.append("Password")
    if part.everyone and "." in part.at:
        if part.acme:
            return Cell(text="Open, for Let's Encrypt", muted=True)
        return Cell(text="Open to everyone", status=HealthStatus.WARNING)
    if part.no_password:
        said.append("Asks for no password")
    if said:
        return ", ".join(said)
    if "." in part.at:
        return Cell(text="As the server", muted=True)
    if part.redirect:
        return Cell(text="Only sends visitors on", muted=True)
    if part.local:
        return Cell(text="Only from this machine", muted=True)
    return PUBLIC


def site(state: State, s: Site) -> PanelContent:
    rows, keys = [], []
    for p in s.parts:
        depth = p.at.count(".")
        what = "Server" if not depth else "Location"
        rows.append([what, "\u2003" * depth + p.name, p.listen or "-", _own(state, s, p)])
        keys.append(p.at)
    blocks: list[Any] = []
    if s.problem:
        blocks.append(Text(text=s.problem, status=HealthStatus.WARNING))
    if s.made_by:
        text = f"{s.made_by} makes this site, so Majakka does not change it."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    if s.status == "maintenance":
        text = "This site is in maintenance: visitors see the maintenance page of Nginx UI."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    elif s.status != "enabled":
        blocks.append(Text(text="This site is not on now.", hint=True))
    blocks.append(
        Table(
            columns=["Part", "Name", "Listens on", "Access"],
            fixed=["Part", "Listens on"],
            rows=rows,
            keys=keys,
            select=[] if s.made_by else _protect(state, {"site": s.key}),
            fields=[] if s.made_by else _choose(state),
            empty="This site has no servers.",
        )
    )
    return PanelContent(blocks=blocks)


def _rule_name(state: State, file: str, rule: Rule | None) -> Cell:
    """With the rest about it on a second line, so that the table fits in a narrow panel."""
    if rule is None:
        about = ["Other settings"]
    else:
        about = [KINDS[rule.kind], *([rule.file] if rule.file else [])]
    if state.several:
        about.append(f"On {', '.join(r.server for r in state.of(file))}")
    return Cell(
        text=title(file),
        href=rule_href(file) if rule else None,
        info="" if rule else "It has other settings too: change it in Nginx UI",
        below=" | ".join(about)[:300],
        below_more="The servers differ" if state.differs(file) else "",
    )


def rules(state: State) -> PanelContent:
    rows: list[list[Any]] = []
    for file in state.files():
        rule = next((r.rule for r in state.of(file) if r.rule), None)
        used = state.users_of(file)
        nets = [Link(text=n.value) for n in rule.networks] if rule else []
        sites_ = [
            Link(text=s.key if state.several else s.name, href=site_href(s.key)) for s in used
        ]
        delete = Button(
            action="delete_rule",
            label="In use: take it away from its sites first" if used else "Delete",
            icon="delete",
            danger=True,
            disabled=bool(used),
            confirm=f"Delete the rule {title(file)}?"
            + (" The users in its password file stay." if rule is None or rule.file else ""),
            params={"rule": file},
        )
        rows.append(
            [
                _rule_name(state, file, rule),
                Links(links=nets, shown=1, fit=True),
                Links(links=sites_, shown=1, fit=True),
                delete,
            ]
        )
    return PanelContent(
        blocks=[
            Table(
                columns=["Rule", "Networks", "Used by", ""],
                fixed=["Rule"],
                rows=rows,
                lines=2,
                tools=[Button(action="new_rule", label="Add a rule", icon="add")],
                empty="No rules yet: one says which networks get in, who has to sign in, or both.",
            )
        ]
    )


def on_name(server_id: int) -> str:
    return f"on_{server_id}"


def field_name(name: str, kind: str) -> str:
    """Each type of rule has fields of its own, as they mean something else in each."""
    return name if kind == "any" else f"{name}_{kind}"


def _rule_fields(now: Rule, kind: str, when: dict[str, str]) -> list[InputField]:
    fields = []
    if kind != "password":
        said = "Networks that get in" + (" without a password" if kind == "any" else "")
        more = "" if kind == "any" else " Everyone else is refused."
        fields.append(
            InputField(
                name=field_name("networks", kind),
                label=said,
                lines=8,
                required=True,
                max_length=10_000,
                placeholder="192.0.2.0/24  # office",
                default="\n".join(
                    n.value + (f"  # {n.note}" if n.note else "") for n in now.networks
                ),
                help=f"One on each line. What follows a # is a remark.{more}",
                when=when,
            )
        )
    if kind != "networks":
        who = "Everyone else" if kind == "any" else "Everyone"
        fields += [
            InputField(
                name=field_name("file", kind),
                label="Password file",
                required=True,
                max_length=300,
                default=now.file,
                help=f"{who} signs in as one of its users. Its name ends in .htpasswd.",
                when=when,
            ),
            InputField(
                name=field_name("realm", kind),
                label="Title of the sign-in",
                required=True,
                max_length=100,
                default=now.realm,
                when=when,
            ),
        ]
    return fields


def rule_form(state: State, file: str) -> PanelContent:
    """To add one if ``file`` is empty."""
    found = state.of(file)
    rule = next((r.rule for r in found if r.rule), None)
    if file and rule is None:
        text = "This rule has other settings too, or is gone. Change it in Nginx UI."
        return PanelContent(blocks=[Text(text=text)])
    now = rule or Rule(file="/etc/nginx/.htpasswd")
    fields = []
    if not file:
        fields.append(
            InputField(
                name="name",
                label="Name",
                required=True,
                max_length=60,
                placeholder="internal-or-auth",
                help="Letters, digits, - and _.",
            )
        )
        fields.append(
            InputField(
                name="kind",
                label="Who gets in",
                type=FieldType.SELECT,
                choices={
                    "any": "Networks without a password, and everyone else signs in",
                    "networks": "Only networks",
                    "password": "Only who signs in, from anywhere",
                },
                default="any",
                help="It cannot be changed later.",
            )
        )
        for kind_ in KINDS:
            fields += _rule_fields(now, kind_, {"kind": kind_})
    else:
        fields += _rule_fields(now, now.kind, {})
    if state.several:
        there = {r.server for r in found}
        fields += [
            InputField(
                name=on_name(s.id),
                label=f"On {s.name}",
                type=FieldType.BOOL,
                default=s.name in there if file else True,
            )
            for s in state.servers
        ]
    params = {"rule": file} if file else {}
    save = Button(
        action="save_rule" if file else "add_rule",
        label="Save" if file else "Add",
        primary=True,
        params=params,
    )
    blocks: list[Any] = []
    if file and state.differs(file):
        text = "The servers differ: this is what the first one has. Saving makes them the same."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    if now.docker:
        blocks.append(Text(text=DOCKER, status=HealthStatus.WARNING))
    blocks.append(Form(fields=fields, button=save, stacked=True))
    if file:
        name = InputField(
            name="name", label="Name", required=True, max_length=60, default=title(file)
        )
        rename = Button(action="rename", label="Rename", params=params)
        blocks.append(
            Group(
                title="Rename",
                hint="The sites that use the rule follow.",
                blocks=[Form(fields=[name], button=rename, inline=True)],
            )
        )
    return PanelContent(blocks=blocks)


def users(
    state: State, file: str, path: str, found: dict[str, dict[str, str] | None]
) -> PanelContent:
    """``found``: by server, the users and their hashes, or None without the file."""
    names = sorted({n for own in found.values() for n in own or {}})
    params = {"rule": file}
    rows = []
    for name in names:
        hashes = {server: (own or {}).get(name, "") for server, own in found.items()}
        kinds = {kind(h) for h in hashes.values() if h}
        good = all(ok for _, ok in kinds)
        row: list[Any] = [
            name,
            Cell(text=" and ".join(sorted(k for k, _ in kinds)))
            if good
            else Cell(
                text=" and ".join(sorted(k for k, _ in kinds)),
                status=HealthStatus.WARNING,
                info="Weak: set the password again",
            ),
        ]
        if state.several:
            missing = [s for s, h in hashes.items() if not h]
            if missing:
                row.append(Cell(text=f"Not on {', '.join(missing)}", status=HealthStatus.WARNING))
            elif len(set(hashes.values())) > 1:
                row.append(Cell(text="Other passwords", status=HealthStatus.WARNING))
            else:
                row.append(Cell(text="The same", status=HealthStatus.OK))
        rows.append(row)
    where = ["On all servers"] if state.several else []
    blocks: list[Any] = []
    if gone := [s for s, own in found.items() if own is None]:
        there = f" on {', '.join(gone)}" if state.several else ""
        text = f"{path} is not there{there}: nobody can sign in. Add a user to make it."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    blocks.append(
        Table(
            columns=["User", "Hash", *where],
            fixed=["Hash", *where],
            rows=rows,
            keys=names,
            select=[
                Button(
                    action="remove_users",
                    label="Remove",
                    icon="delete",
                    danger=True,
                    confirm="Remove these users? They can no longer sign in, on every site that "
                    "uses this password file.",
                    params=params,
                )
            ]
            if names
            else [],
            empty="No users yet.",
        )
    )
    form = Form(
        fields=[
            InputField(name="user", label="User", required=True, max_length=64),
            InputField(
                name="password",
                label="Password",
                type=FieldType.SECRET,
                required=True,
                max_length=128,
            ),
        ],
        button=Button(action="set_user", label="Save", primary=True, params=params),
    )
    hint = "For a user who is there already, this sets a new password."
    if state.several:
        hint += " It is the same on every server that has the rule."
    blocks.append(Group(title="Add a user or set a password", hint=hint, blocks=[form]))
    return PanelContent(blocks=blocks, subtitle=path)
