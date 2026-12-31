"""What the panels of the Nginx UI plugin show."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any
from urllib.parse import quote

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Cell,
    Chart,
    FieldType,
    InputField,
    Link,
    Links,
    PanelContent,
    Placed,
    Series,
    Stat,
    Stats,
    Table,
    Text,
    chosen_keys,
    drawer_href,
)

from .rules import ANY_NAME, Part, Rule
from .state import MAIN, Site, State

HOME = "/plugins/nginx_ui"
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
    "page": "Placeholder page",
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
    return drawer_href("nginx_ui", "rule", {"rule": title(file)})


def site_href(key: str) -> str:
    return drawer_href("nginx_ui", "site", {"site": key})


def title(file: str) -> str:
    return file.removesuffix(".conf")


def overview(
    state: State, error: str, read: Button, where: Placed | None = None, wrong: str = ""
) -> PanelContent:
    """The versions: of the first server, or of each if there are several. ``where``: the host and
    the container of the first, and ``wrong``: what is not right in the settings about them."""
    items = []
    for server in state.servers:
        on = f" on {server.name}" if state.several else ""
        nginx, _, number = server.nginx.partition("/")
        items.append(Stat(label=f"Nginx UI{on}", value=server.version or "Not known"))
        items.append(Stat(label=f"{nginx or 'nginx'}{on}", value=number or "Not known"))
    if where:
        on = f" of {MAIN}" if state.several else ""
        host = where.host
        items.append(
            Stat(
                label=f"Host{on}", value=host.name, href=f"/hosts/{quote(host.id, safe='')}/details"
            )
        )
        if where.item:
            kind = where.item.kind
            items.append(Stat(label=f"{kind}{on}", value=where.item.name, href=where.item.href))
    blocks: list[Any] = [Stats(items=items, buttons=[read])]
    if error:
        blocks.append(Text(text=error, status=HealthStatus.CRITICAL))
    if wrong:
        blocks.append(Text(text=wrong, status=HealthStatus.WARNING))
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


def list_names(state: State, server: str, slugs: list[str]) -> str:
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


def _protect(state: State) -> list[Button]:
    buttons = []
    if _choose(state):
        buttons.append(Button(action="protect", label="Protect", icon="shield"))
    buttons.append(Button(action="unprotect", label="Take the rule away", icon="undo"))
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


def sites(
    state: State, view: dict[str, str], read: Button, problems: dict[str, str], new: list[Any]
) -> PanelContent:
    """``problems``: of the last change, by the key of the site. ``new``: about sites that are not
    there yet."""
    show = view.get("show", "all")
    show = show if show in SHOW else "all"
    rows, keys = [], []
    for s in _left(state, view):
        if not _shown(s, show):
            continue
        problem = problems.get(s.key, "")
        failed = f"The last change failed. {problem}"[:200] if problem else ""
        row: list[Any] = [
            _status(s),
            Cell(text=s.name, href=site_href(s.key), info=failed),
        ]
        if state.several:
            row.append(s.server)
        row += [
            _protection(s),
            _rule_links(s.rules()),
            list_names(state, s.server, s.lists()),
            "Yes" if any(s.asks(p) for p in s.parts) else "-",
            _names(s),
            Button(
                drawer="site",
                label=f"{s.made_by} makes this site" if s.made_by else f"Edit {s.name}",
                icon="pencil",
                disabled=bool(s.made_by),
                params={"site": s.key},
            ),
        ]
        rows.append(row)
        keys.append(s.key)
    where = ["Server"] if state.several else []
    columns = ["Status", "Site", *where, "Access", "Rule", "Access list", "Password", "Names", ""]
    pick = InputField(
        name="show", label="Show", type=FieldType.SELECT, choices=SHOW, default=show, narrow=True
    )
    select = _protect(state)
    select.append(Button(action="enable", label="Enable, or end maintenance", icon="run"))
    select.append(Button(action="maintenance", label="Put in maintenance", icon="barrier"))
    select.append(Button(action="disable", label="Disable", icon="stop", danger=True))
    add = Button(drawer="add_site", label="Add Site", icon="add", with_label=True, primary=True)
    return PanelContent(
        blocks=[
            *new,
            Table(
                columns=columns,
                fixed=["Status", "Site", "Access", "Rule", "Access list", "Password"],
                rows=rows,
                keys=keys,
                search=True,
                page_size=50,
                tools=[add, read],
                filters=[pick],
                select=select,
                fields=_choose(state),
                favorites=True,
                empty="No sites to show.",
            ),
        ]
    )


def own(state: State, site: Site, part: Part) -> Any:
    if part.rule:
        return _rule_links([part.rule])
    said = []
    if part.lists:
        said.append(f"Access list {list_names(state, site.server, part.lists)}")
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
        return Cell(text="Redirects to 443" if part.to_https else "Redirects", muted=True)
    if part.local:
        return Cell(text="Only from this machine", muted=True)
    return PUBLIC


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


def delete_rule(file: str, rule: Rule | None, used: list[Site]) -> Button:
    return Button(
        action="delete_rule",
        label="In use: take it away from its sites first" if used else "Delete",
        icon="delete",
        danger=True,
        disabled=bool(used),
        confirm=f"Delete the rule {title(file)}?"
        + (" The users in its password file stay." if rule is None or rule.file else ""),
        params={"rule": file},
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
        edit = Button(
            drawer="rule",
            label=f"Edit {title(file)}" if rule else "It has other settings: change it in Nginx UI",
            icon="pencil",
            disabled=rule is None,
            params={"rule": title(file)},
        )
        rows.append(
            [
                _rule_name(state, file, rule),
                Links(links=nets, shown=1, fit=True),
                Links(links=sites_, shown=1, fit=True),
                edit,
                delete_rule(file, rule, used),
            ]
        )
    return PanelContent(
        blocks=[
            Table(
                columns=["Rule", "Networks", "Used by", "", ""],
                fixed=["Rule"],
                rows=rows,
                lines=2,
                tools=[Button(drawer="add_rule", label="Add a rule", icon="add")],
                empty="No rules yet: one says which networks get in, who has to sign in, or both.",
            )
        ]
    )


def on_name(server_id: int) -> str:
    return f"on_{server_id}"


def field_name(name: str, kind: str) -> str:
    """Each type of rule has fields of its own, as they mean something else in each."""
    return name if kind == "any" else f"{name}_{kind}"


def rule_fields(now: Rule, kind: str, when: dict[str, str]) -> list[InputField]:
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
