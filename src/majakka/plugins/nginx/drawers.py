"""The drawers: to add a site, and to add and edit a server, a location, a component and an access
list. Also to upload files."""

from __future__ import annotations

import ipaddress
from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    DrawerContent,
    DrawerGroup,
    Fields,
    FieldType,
    InputField,
    Rows,
    Suggest,
    Text,
    rows_of,
)

from . import edit, entities, model, pages
from .components import ACCESS, KINDS
from .pages import Found, Place
from .site_pages import Live
from .state import AccessFile, Component, State

HOW = {
    "http": "New from Let's Encrypt, which visits the site on port 80",
    "dns": "New from Let's Encrypt, with a DNS record",
}
HAVE = "have:"  # before the name of a certificate that is there
NONE = ""
LOCAL = (".lan", ".local", ".internal", ".home", ".localhost", ".test", ".home.arpa", ".arpa")
# How messages about what was entered begin, and the field that each is about.
_ABOUT = {
    "Name": "name",
    "Domains": "domains",
    "Folder": "root",
    "Forward to": "upstream",
    "HTTP port": "port",
    "HTTPS port": "https_port",
    "Largest request": "max_body",
}
_ABOUT_LOCATION = {
    "Address": "address",
    "Code": "answer",
    "Folder": "folder",
    "Forward to": "upstream",
    "Send to": "to",
}
_ABOUT_SERVER = {"Domains": "domains", "Listens on": "listen", "Folder": "root", "Send to": "to"}


def why_not_public(domain: str, how: str) -> str:
    """Why Let's Encrypt cannot check this name, or an empty text."""
    name = domain.removeprefix("*.")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        if "." in name and "_" not in name and model.DOMAIN.fullmatch(domain):
            if not name.endswith(LOCAL):
                if domain != name and how == "http":
                    return f"{domain} has a *, which only works with a DNS record."
                return ""
    return f"{domain} is not a public name, so Let's Encrypt cannot check it."


def errors(drawer_id: str, message: str, params: dict[str, str]) -> dict[str, str]:
    """By the field that a message is about, if it says so."""
    begin, _, rest = message.partition(": ")
    if not rest:
        return {}
    rest = rest[:1].upper() + rest[1:]
    if begin.isdecimal():
        return {f"{'users' if drawer_id == 'access' else 'settings'}.{begin}": rest}
    if drawer_id == "add_component":
        kind = params.get("kind", "")
        about = {f.label: f"{kind}_{f.name}" for f in _settings(kind, pages.SEEN)}
        about |= {"Name": "name", "Username": f"{kind}_username", "Password": f"{kind}_password"}
        about |= {"Largest request": "body_size_size", "Days": "headers_hsts"}
        about |= {"Seconds": "proxy_timeout"}
    elif drawer_id == "component":
        fields = _settings(params.get("kind", ""), "")
        about = {f.label: f.name for f in fields}
        about |= {"Largest request": "size", "Days": "hsts", "Seconds": "timeout"}
    else:
        about = {
            "add_location": _ABOUT_LOCATION,
            "location": _ABOUT_LOCATION,
            "add_server": _ABOUT_SERVER,
            "server": _ABOUT_SERVER,
        }.get(drawer_id, _ABOUT)
    return {about[begin]: rest} if begin in about else {}


def _group(title: str, fields: list[InputField], *texts: Text, hint: str = "") -> DrawerGroup:
    return DrawerGroup(title=title, hint=hint, parts=[*texts, Fields(fields=fields)])


def _host(found: Found, view: dict[str, str]) -> InputField:
    """Also if there is only one: it says where the new thing comes."""
    choices = {p.id: p.name for p, _ in found}
    chosen = view.get("host", "")
    return InputField(
        name="host",
        label="Host",
        type=FieldType.SELECT,
        choices=choices,
        default=chosen if chosen in choices else next(iter(choices)),
    )


def _where(found: Found, names: dict[str, list[str]]) -> dict[str, str]:
    """Names, each with the hosts that have it. ``names``: by the id of a host."""
    places = {p.id: p.name for p, _ in found}
    has: dict[str, list[str]] = {}
    for id_, all_ in names.items():
        for n in all_:
            has.setdefault(n, []).append(places[id_])
    return {
        n: n if len(on) == len(places) else f"{n} (on {', '.join(on[:3])})"
        for n, on in sorted(has.items())
    }


# ---------------------------------------------------------------- a site
def add_site(found: Found, blocked: dict[str, str], view: dict[str, str]) -> DrawerContent:
    """``blocked``: by the id of a host, why there can be no certificate from Let's Encrypt yet."""
    static, proxy = {"kind": "static"}, {"kind": "proxy"}
    lists = _where(found, {p.id: [a.spec.name for a in s.access] for p, s in found})
    certs = _where(
        found, {p.id: [c.lineage for c in s.certificates if c.lineage] for p, s in found}
    )
    folders = {p.id: f"{s.www}/ and the name" if s.www else "" for p, s in found}
    [state, *others] = [s for _, s in found]
    boxed = any(s.container and not s.container.host_network for _, s in found)
    site = [
        _host(found, view),
        InputField(name="name", label="Name", required=True, max_length=64),
        InputField(
            name="domains",
            label="Domains",
            required=True,
            placeholder="www.example.com, example.com",
            max_length=5000,
        ),
        InputField(
            name="kind",
            label="Visitors get",
            type=FieldType.SELECT,
            choices=pages.VISITORS,
            default="static",
        ),
        InputField(
            name="root",
            label="Folder",
            when=static,
            placeholders={"host": folders},
            help=_folder_help(state)
            if not others
            else "Made if it is not there. For nginx in a container: as it is in there, and in one "
            "of its volumes.",
            max_length=250,
        ),
        InputField(
            name="upstream",
            label="Forward to",
            required=True,
            when=proxy,
            placeholder="http://192.0.2.10:8080",
            help="For nginx in a container, 127.0.0.1 is that container." if boxed else "",
            max_length=300,
        ),
    ]

    def yes(name: str, label: str, when: dict[str, str], on: bool, help_: str = "") -> InputField:
        return InputField(
            name=name, label=label, type=FieldType.BOOL, when=when, default=on, help=help_
        )

    options = [
        InputField(
            name="access",
            label="Who gets in",
            type=FieldType.SELECT,
            choices={"": pages.NO_LIST} | lists,
            default="",
            help="One of the access lists.",
        ),
        InputField(
            name="max_body",
            label="Largest request (MB)",
            type=FieldType.NUMBER,
            min=0,
            max=100_000,
            help="Such as an upload. 0 for no limit.",
            default=1,
        ),
        _port("port", "HTTP port", 80),
        _port("https_port", "HTTPS port", 443),
        yes("listing", "List the files of folders without an index.html", static, False),
        yes("fallback", "Unknown addresses get index.html (single-page app)", static, False),
        yes("websockets", "WebSockets", proxy, True),
        yes(
            "pass_login",
            "Send sign-ins on to the server",
            proxy,
            True,
            "Turn it off if the server is confused by the passwords of an access list.",
        ),
    ]
    choices = HOW | {HAVE + n: f"One that is there: {text}" for n, text in certs.items()}
    https = [
        InputField(
            name="https",
            label="Certificate",
            type=FieldType.SELECT,
            choices=choices | {NONE: pages.NO_CERTIFICATE},
            default=NONE if all(blocked.values()) else "http",
            help="You get a new one in the next step, when the site is there. Let's Encrypt has "
            "none for internal names, such as app.example.lan.",
        )
    ]
    if certs:
        https.append(
            yes("redirect", "With one that is there: send HTTP on to HTTPS", {}, True),
        )
    return DrawerContent(
        columns=[
            [_group("Site", site)],
            [_group("Access and options", options)],
            [_group("HTTPS", https, *_not_yet(found, blocked))],
        ],
        save=Button(action="add_site", label="Add"),
    )


def for_workflow() -> list[InputField]:
    """What a workflow asks for to add a site: as in the drawer, see model.check_site()."""
    static, proxy = {"kind": "static"}, {"kind": "proxy"}

    def yes(name: str, label: str, on: bool, when: dict[str, str]) -> InputField:
        return InputField(name=name, label=label, type=FieldType.BOOL, default=on, when=when)

    return [
        InputField(
            name="domains",
            label="Domains",
            required=True,
            placeholder="www.example.com, example.com",
            max_length=5000,
        ),
        InputField(
            name="name",
            label="Name of the site",
            max_length=64,
            help="Empty: the first of its domains.",
        ),
        InputField(
            name="container",
            label="Container",
            max_length=200,
            suggest=Suggest.PLUGIN,
            help="With nginx, or - for that of the host itself. Only needed if the host has more "
            "than one.",
        ),
        InputField(
            name="kind",
            label="Visitors get",
            type=FieldType.SELECT,
            choices=pages.VISITORS,
            default="proxy",
            required=True,
        ),
        InputField(
            name="upstream",
            label="Forward to",
            required=True,
            when=proxy,
            placeholder="http://192.0.2.10:8080",
            help="For nginx in a container, 127.0.0.1 is that container.",
            max_length=300,
        ),
        InputField(
            name="root",
            label="Folder",
            when=static,
            placeholder="/var/www/example",
            help="Made if it is not there. Empty: the usual place, with the name of the site.",
            max_length=250,
        ),
        InputField(
            name="access",
            label="Access list",
            suggest=Suggest.PLUGIN,
            help="Who gets in. Empty: everyone.",
            max_length=64,
        ),
        InputField(
            name="max_body",
            label="Largest request (MB)",
            type=FieldType.NUMBER,
            min=0,
            max=100_000,
            help="Such as an upload. 0 for no limit.",
            default=1,
        ),
        _port("port", "HTTP port", 80),
        _port("https_port", "HTTPS port", 443),
        yes("listing", "List the files of folders without an index.html", False, static),
        yes("fallback", "Unknown addresses get index.html (single-page app)", False, static),
        yes("websockets", "WebSockets", True, proxy),
        yes("pass_login", "Send sign-ins on to the server", True, proxy),
        InputField(
            name="certificate",
            label="Certificate",
            suggest=Suggest.PLUGIN,
            help="One from Let's Encrypt that is on the host. Empty: only HTTP at first.",
            max_length=250,
        ),
        yes("redirect", "With a certificate: send HTTP on to HTTPS", True, {}),
    ]


def _port(name: str, label: str, usual: int) -> InputField:
    return InputField(
        name=name, label=label, type=FieldType.NUMBER, min=1, max=65535, default=usual
    )


def _folder_help(state: State) -> str:
    if state.container is None:
        return "Made if it is not there."
    if not state.shared:
        return "This container has no folder of its host for files. Add a volume to it first."
    return f"In the container, in one of its volumes: {', '.join(state.shared)}."[:200]


def _not_yet(found: Found, blocked: dict[str, str]) -> list[Text]:
    """Why Let's Encrypt is not possible yet: each reason once, with its hosts if not all."""
    hosts: dict[str, list[str]] = {}
    for p, _ in found:
        if why := blocked.get(p.id):
            hosts.setdefault(why, []).append(p.name)
    texts = []
    for why, on in hosts.items():
        where = "" if len(on) == len(found) else f" on {', '.join(on[:5])}"
        said = f"Let's Encrypt is not possible{where} yet. {why}"
        texts.append(Text(text=said, status=HealthStatus.WARNING))
    if texts:
        texts.append(Text(text="You can add the site, and get a certificate later.", hint=True))
    return texts


# ---------------------------------------------------------------- parts of a site
def add_server(live: Live) -> DrawerContent:
    return _part(
        live,
        _group(
            "Server",
            entities.server_fields(None, live.state),
            hint="You add its locations and components after this.",
        ),
        Button(action="add_server", label="Add", params=live.params()),
    )


def add_location(live: Live, at: str) -> DrawerContent:
    inside = edit.find(live.text, at)
    title = (
        f"the server {entities.server_title(inside)}"
        if inside.name == "server"
        else f"the location {entities.location_title(inside)}"
    )
    return _part(
        live,
        _group(
            "Location",
            entities.location_fields(None),
            hint=f"In {title}. You choose its components, such as an access list, after this."[
                :500
            ],
        ),
        Button(action="add_location", label="Add", params=live.params(at)),
    )


def _part(live: Live, group: DrawerGroup, save: Button) -> DrawerContent:
    if not live.can_edit:
        raise ValueError("This file is only in the container, so it stays as it is.")
    return DrawerContent(columns=[[group]], subtitle=live.subtitle, save=save)


# ---------------------------------------------------------------- a component
def _settings(kind: str, seen: str) -> list[InputField]:
    if kind == ACCESS:
        sources = pages.sources_field(required=False)
        return [
            pages.satisfy_field("any"),
            sources.model_copy(update={"help": f"{sources.help} {seen}"}),
            *pages.user_fields(required=False),
        ]
    return KINDS[kind].fields(None) if kind in KINDS else []


def add_component(found: Found, view: dict[str, str]) -> DrawerContent:
    [state, *others] = [s for _, s in found]
    kind = view.get("kind", "")
    settings: list[Any] = []
    for k in KINDS:  # each has names of its own: see entered()
        settings += [
            f.model_copy(update={"name": f"{k}_{f.name}", "when": {"kind": k}})
            for f in _settings(k, pages.seen(None if others else state))
        ]
    fields = [
        _host(found, view),
        InputField(
            name="kind",
            label="Type",
            type=FieldType.SELECT,
            choices={k.id: k.title for k in KINDS.values()},
            default=kind if kind in KINDS else ACCESS,
        ),
        InputField(name="name", label="Name", required=True, max_length=64),
        *settings,
    ]
    hint = (
        "Any server or location of the same nginx can use it. You choose it where you edit those."
    )
    return DrawerContent(
        columns=[[_group("Component", fields, hint=hint)]],
        save=Button(action="add_component", label="Add"),
    )


def entered(params: dict[str, str]) -> dict[str, str]:
    """The settings of the chosen kind of component, by their own names."""
    begin = f"{params.get('kind', '')}_"
    given = {k.removeprefix(begin): v for k, v in params.items() if k.startswith(begin)}
    return given | {k: params.get(k, "") for k in ("host", "kind", "name")}


# ---------------------------------------------------------------- a server or location
SETTINGS = Rows(
    name="settings",
    columns=[
        InputField(name="setting", label="Setting", placeholder="gzip", max_length=100),
        InputField(name="value", label="Value", placeholder="on", max_length=2000),
    ],
    add="Add Setting",
)


def part(live: Live, what: str, at: str) -> DrawerContent:
    """``what``: server or location. Raises ValueError, also if it is no longer there."""
    d = edit.find(live.text, at)
    if d.name != what:
        raise ValueError(f"This {what} is no longer there.")
    title = entities.server_title(d) if what == "server" else entities.location_title(d)
    found = entities.settings(d)
    said = ""
    if not live.can_edit:
        said = "This file is only in the container, so it stays as it is."
    elif what == "location" and entities.is_acme(d):
        said = "certbot needs this location to renew the certificate, so leave it as it is."
    if said:
        lines = [Text(label=x.name[:100], text=edit.value(x) or "-") for x in d.block if x.body < 0]
        about = Text(text=said, status=HealthStatus.WARNING)
        group = DrawerGroup(title=what.title(), parts=[about, *lines])
        return DrawerContent(name=title[:300], subtitle=live.subtitle, columns=[[group]])
    fields = (
        entities.server_fields(d, live.state) if what == "server" else entities.location_fields(d)
    )
    hint = (
        "Parts that any server and location can share. One that you choose comes in place of "
        "rules of its own for the same."
    )
    more = "The other lines of it. nginx tests a change before it counts."
    blocks = [x.name for x in d.block if x.body >= 0 and x.name != "location"]
    parts: list[Any] = [SETTINGS.model_copy(update={"rows": [[n, v] for n, v, _ in found]})]
    if blocks:
        text = f"It also has blocks that stay as they are: {', '.join(blocks)}."
        parts.append(Text(text=text, hint=True))
    delete = None
    if what == "location" or len(live.site.servers) > 1:
        delete = Button(
            action="remove_block",
            label=f"Delete {what}",
            danger=True,
            confirm=f"Delete the {what} {title[:200]}, with all that is in it?",
            params=live.params(at),
        )
    return DrawerContent(
        name=title[:300],
        subtitle=live.subtitle,
        columns=[
            [
                _group(what.title(), fields),
                DrawerGroup(title="Other settings", hint=more, parts=parts),
            ],
            [_group("Components", entities.component_fields(d, live.state), hint=hint)],
        ],
        save=Button(action=f"save_{what}", label="Save", params=live.params(at)),
        delete=delete,
    )


def save_part(live: Live, what: str, at: str, given: dict[str, str]) -> str:
    """All of its drawer, in one change. The components come last: one takes the place of the
    settings that it is about."""
    text = live.text
    if "settings" in given:
        rows = [(name or "", value or "") for name, value in rows_of(given, SETTINGS)]
        text, wrong = entities.save_settings(text, at, rows)
        for n, said in wrong.items():
            raise ValueError(f"{n}: {said}")
    if what == "server":
        text = entities.save_server(text, at, given, live.state)
    else:
        text = entities.save_location(text, at, given)
    return entities.save_components(text, at, given, live.state)


# ---------------------------------------------------------------- a component that is there
EDITED = (
    "This was changed by hand since Majakka wrote it. If you save here, those changes are lost."
)


def _uses(state: State, kind: str, name: str) -> tuple[str, bool]:
    used = state.uses(name, kind)
    return (f"Used by {', '.join(x.name for x in used)}" if used else "No site uses it"), bool(used)


def _delete(kind: str, name: str, params: dict[str, str]) -> Button:
    return Button(
        action="delete_list" if kind == ACCESS else "delete_component",
        label="Delete",
        danger=True,
        confirm=f"Delete the {KINDS[kind].title.lower()} {name}?",
        params=params,
    )


def component(place: Place, state: State, c: Component) -> DrawerContent:
    kind = KINDS[c.kind]
    assert kind.spec is not None
    spec = kind.spec.model_validate(c.spec)
    params = {"host": place.id, "kind": c.kind, "component": c.name}
    texts = [Text(text=EDITED, status=HealthStatus.WARNING)] if c.edited else []
    says, used = _uses(state, c.kind, c.name)
    code = Text(text="\n".join(kind.lines(spec)), code=True)
    return DrawerContent(
        name=c.name,
        subtitle=f"{kind.title} on {place.name}. {says}."[:300],
        columns=[
            [
                _group("Settings", kind.fields(spec), *texts),
                DrawerGroup(title="In nginx", parts=[code]),
            ]
        ],
        save=Button(action="save_component", label="Save", params=params),
        delete=None if used else _delete(c.kind, c.name, params),
    )


USERS = Rows(
    name="users",
    columns=[
        InputField(name="user", label="User", placeholder="ann", max_length=64),
        InputField(
            name="password",
            label="Password",
            type=FieldType.SECRET,
            placeholder="Password",
            max_length=200,
        ),
    ],
    add="Add User",
)


def access(place: Place, state: State, a: AccessFile) -> DrawerContent:
    name = a.spec.name
    params = {"host": place.id, "list": name}
    texts = [Text(text=f"Now: {pages.says(a)}", hint=True)]
    for warning in (pages.docker_warning(state, a), EDITED if a.edited else ""):
        if warning:
            texts.append(Text(text=warning, status=HealthStatus.WARNING))
    sources = InputField(
        name="sources",
        label="Addresses",
        lines=6,
        placeholder="192.0.2.0/24",
        max_length=20_000,
        default="\n".join(a.spec.sources) or None,
        help=f"Addresses or ranges (CIDR), one on each line. {pages.seen(state)}",
    )
    users = USERS.model_copy(update={"rows": [[u, None] for u in a.users]})
    says, used = _uses(state, ACCESS, name)
    return DrawerContent(
        name=name,
        subtitle=f"On {place.name}. {says}."[:300],
        columns=[
            [_group("Who gets in", [pages.satisfy_field(a.spec.satisfy), sources], *texts)],
            [
                DrawerGroup(
                    title="Users",
                    hint="Who can sign in. Passwords are kept on the host only, as a hash.",
                    parts=[users],
                )
            ],
        ],
        save=Button(action="save_list", label="Save", params=params | {"had": "\n".join(a.users)}),
        delete=None if used else _delete(ACCESS, name, params),
    )


# ---------------------------------------------------------------- files
def upload(params: dict[str, str], where: str, largest: int) -> DrawerContent:
    fields = [
        InputField(
            name="files",
            label="Files",
            type=FieldType.FILES,
            help=f"Up to {largest} MB together. For folders, use a .zip or .tar.gz.",
        ),
        InputField(name="unpack", label="Unpack archives", type=FieldType.BOOL, default=True),
        InputField(
            name="replace",
            label="Delete all that is in this folder now",
            type=FieldType.BOOL,
        ),
    ]
    hint = "A file with the name of one that is there replaces it."
    return DrawerContent(
        subtitle=f"To {where}"[:300],
        columns=[[_group("Files", fields, hint=hint)]],
        save=Button(action="upload", label="Upload", params=params),
    )


def new_folder(params: dict[str, str], where: str) -> DrawerContent:
    name = InputField(name="name", label="Name", required=True, max_length=200)
    return DrawerContent(
        subtitle=f"In {where}"[:300],
        columns=[[_group("Folder", [name])]],
        save=Button(action="make_folder", label="Create", params=params),
    )
