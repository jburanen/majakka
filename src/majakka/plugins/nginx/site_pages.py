"""The pages of a site: its servers, the locations in each, and the file itself. What they show was
read from the host just now, and each button sends the checksum of that along."""

from __future__ import annotations

from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Buttons,
    Cell,
    Divider,
    FieldType,
    Form,
    Group,
    InputField,
    Link,
    Links,
    PanelContent,
    Table,
    Text,
)

from . import edit, entities, pages
from .components import ACCESS, KINDS
from .conf import ConfError, Directive, parse, servers
from .pages import Place
from .state import SiteFile, State

SHORT = {ACCESS: "Access", "body_size": "Size", "headers": "Headers", "proxy": "Proxy"}


class Live:
    """A file as it is on the host now."""

    def __init__(self, place: Place, state: State, site: SiteFile, text: str, sum_: str) -> None:
        self.place, self.state, self.site = place, state, site
        self.text, self.sum = text, sum_

    def params(self, at: str = "") -> dict[str, str]:
        found = {"host": self.place.id, "path": self.site.path, "sum": self.sum}
        return found | ({"at": at} if at else {})

    def href(self, page: str, at: str, d: Directive | None = None) -> str:
        more = {"at": at, "path": self.site.path}
        if d:
            title = entities.server_title(d) if d.name == "server" else entities.location_title(d)
            more[d.name] = title[:200]
        return pages.href(page, self.place, **more)

    @property
    def can_edit(self) -> bool:
        return not self.site.only_inside

    @property
    def subtitle(self) -> str:
        return f"{self.site.path} on {self.place.name}"[:300]


def _component_href(live: Live, kind: str, name: str) -> str | None:
    if name == entities.OWN or name not in live.state.names(kind):
        return None
    if kind == ACCESS:
        return pages.list_href(live.place, name)
    return pages.component_href(live.place, kind, name)


def _uses(live: Live, d: Directive) -> Links:
    links = []
    for kind, name in entities.used(d):
        if (name == entities.OWN and entities.is_acme(d)) or (kind == "redirect" and name == "own"):
            continue  # what it does says so
        text = "its own" if name == entities.OWN else name
        label = f"{SHORT.get(kind, KINDS[kind].title)}: {text}"
        links.append(Link(text=label, href=_component_href(live, kind, name)))
    return Links(links=links, shown=3)


def _rows(live: Live, block: Directive, at: str, depth: int) -> list[list[Any]]:
    rows = []
    for n, d in enumerate(edit.locations(block)):
        here = f"{at}.{n}"
        title = entities.location_title(d)
        remove = None
        if live.can_edit:
            remove = Button(
                action="remove_block",
                label="Delete this location",
                icon="delete",
                confirm=f"Delete the location {title}, with all that is in it?",
                params=live.params(here),
            )
        name = "\u2003" * depth + title
        rows.append(
            [
                Cell(text=name, href=live.href("location", here, d)),
                entities.says(d),
                _uses(live, d),
                remove,
            ]
        )
        rows += _rows(live, d, here, depth + 1)
    return rows


def _table(live: Live, d: Directive, at: str, empty: str) -> Table:
    tools = []
    if live.can_edit:
        tools = [
            Button(
                action="new_location",
                label="Add a location",
                icon="add",
                with_label=True,
                params=live.params(at),
            )
        ]
    return Table(
        columns=["Location", "Visitors get", "Components", ""],
        rows=_rows(live, d, at, 0),
        tools=tools,
        empty=empty,
    )


def structure(live: Live) -> PanelContent:
    """Each server, and the locations in it."""
    blocks: list[Any] = []
    notes = _notes(live)
    found = servers(parse(live.text))
    for n, d in enumerate(found):
        at = str(n)
        if n:
            blocks.append(Divider())
        tls = "HTTPS" if entities.is_tls(d) else "HTTP"
        server = Table(
            columns=["Server", "Listens on", "Visitors get", "Components", ""],
            rows=[
                [
                    Cell(text=entities.server_title(d), href=live.href("server", at, d)),
                    Cell(text=entities.listens(d), note=tls),
                    entities.says(d),
                    _uses(live, d),
                    Button(
                        action="remove_block",
                        label="Delete this server",
                        icon="delete",
                        confirm=f"Delete the server {entities.server_title(d)}, with its "
                        "locations?",
                        params=live.params(at),
                    )
                    if live.can_edit and len(found) > 1
                    else None,
                ]
            ],
        )
        blocks += [server, _table(live, d, at, "No locations: the server itself answers.")]
    items = []
    if live.can_edit:
        items.append(
            Button(
                action="new_server",
                label="Add a server",
                icon="add",
                with_label=True,
                params=live.params(),
            )
        )
    if live.site.roots:
        items.append(Button(action="files", label="Files", params=live.params(), outline=True))
    if live.can_edit and live.site.can_toggle:
        items.append(
            Button(action="delete", label="Delete the site", danger=True, params=live.params())
        )
    blocks = [*notes, *blocks, *([Divider(), Buttons(items=items)] if items else [])]
    return PanelContent(blocks=blocks, subtitle=live.subtitle)


def _notes(live: Live) -> list[Any]:
    s, found = live.site, []
    if s.only_inside:
        found.append(
            Text(
                text="This file is only in the container, so Majakka does not change it: it would "
                "be lost with the container. Add a volume for the folder it is in.",
                status=HealthStatus.WARNING,
            )
        )
    elif live.state.container and not s.roots and any(x.root for x in s.servers):
        found.append(
            Text(
                text="The files of this site are only in the container, so they cannot be managed "
                "here.",
                hint=True,
            )
        )
    if not s.enabled:
        text = "This site is off. nginx only tests it when it is turned on."
        found.append(Text(text=text, hint=True))
    return found


def contents(live: Live) -> PanelContent:
    text = "What looks like a secret is hidden, by its name. That can miss some."
    return PanelContent(
        blocks=[Text(text=edit.shown(live.text), code=True), Text(text=text, hint=True)],
        subtitle=live.subtitle,
    )


def unreadable(live: Live, exc: ConfError) -> PanelContent:
    text = f"Majakka cannot read this file: {exc}. Its text is below."
    return PanelContent(blocks=[Text(text=text, status=HealthStatus.WARNING)])


# ---------------------------------------------------------------- one server or location
def settings(live: Live, at: str) -> PanelContent:
    """Each line of a server or location, one by one."""
    d = edit.find(live.text, at)
    rows: list[list[Any]] = []
    for n, x in enumerate(d.block):
        if x.name == "location" and x.body >= 0:
            continue
        remove = None
        if live.can_edit and x.body < 0:
            remove = Button(
                action="remove_setting",
                label=f"Remove {x.name}",
                icon="delete",
                confirm=f"Remove {x.name} from here?",
                params=live.params(at) | {"number": str(n)},
            )
        value = edit.value(x) + (" { … }" if x.body >= 0 else "")
        rows.append([x.name, value, remove])
    blocks: list[Any] = [
        Table(
            columns=["Setting", "Value", ""],
            fixed=["Setting"],
            rows=rows,
            search=True,
            empty="Nothing is set here.",
        ),
    ]
    if live.can_edit:
        fields = [
            InputField(
                name="setting",
                label="Setting",
                type=FieldType.SELECT,
                choices={x: x for x in sorted(entities.SETTINGS)},
                default="gzip",
            ),
            InputField(name="value", label="Value", required=True, placeholder="on"),
        ]
        button = Button(action="save_setting", label="Set", params=live.params(at))
        hint = (
            "In place of the value that is there. Those that can be there more than once, such as "
            "add_header, are added. nginx tests it before it counts."
        )
        blocks.append(
            Group(title="Set one", hint=hint, blocks=[Form(fields=fields, button=button)])
        )
    return PanelContent(blocks=blocks)


def _up(text: str, href: str) -> Table:
    return Table(columns=["In"], rows=[[Links(links=[Link(text=text, href=href)])]])


def _components(live: Live, d: Directive, at: str) -> Group:
    button = Button(action="save_components", label="Save", primary=True, params=live.params(at))
    return Group(
        title="Components",
        hint="Parts that any server and location can share. One that you choose comes in place of "
        "rules of its own for the same.",
        blocks=[Form(fields=entities.component_fields(d, live.state), button=button)],
    )


def server(live: Live, at: str) -> PanelContent:
    d = edit.find(live.text, at)
    up = _up(f"Site {live.site.name}", pages.site_href(live.place, live.site))
    blocks: list[Any] = [*_notes(live), up]
    if live.can_edit:
        button = Button(action="save_server", label="Save", primary=True, params=live.params(at))
        form = Form(fields=entities.server_fields(d, live.state), button=button)
        blocks += [Group(title="Server", blocks=[form]), _components(live, d, at)]
    blocks += [
        Text(heading="Locations", text="The parts of its addresses that have rules of their own."),
        _table(live, d, at, "No locations yet."),
    ]
    return PanelContent(blocks=blocks, subtitle=live.subtitle)


def location(live: Live, at: str) -> PanelContent:
    d = edit.find(live.text, at)
    if "." not in at:
        raise ValueError("This location is no longer there.")
    blocks: list[Any] = _notes(live)
    top = edit.find(live.text, at.split(".")[0])
    href = live.href("server", at.split(".")[0], top)
    blocks.append(_up(f"Server {entities.server_title(top)}", href))
    if entities.is_acme(d):
        text = "certbot needs this location to renew the certificate, so leave it as it is."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    elif live.can_edit:
        button = Button(action="save_location", label="Save", primary=True, params=live.params(at))
        form = Form(fields=entities.location_fields(d), button=button)
        blocks += [Group(title="Location", blocks=[form]), _components(live, d, at)]
    if edit.locations(d):
        blocks.append(_table(live, d, at, ""))
    return PanelContent(blocks=blocks, subtitle=live.subtitle)


def new_location(live: Live, at: str) -> PanelContent:
    edit.find(live.text, at)
    button = Button(action="add_location", label="Add", primary=True, params=live.params(at))
    form = Form(fields=entities.location_fields(None), button=button)
    hint = "You choose its components, such as an access list, after this."
    return PanelContent(blocks=[form, Text(text=hint, hint=True)], subtitle=live.subtitle)


def new_server(live: Live) -> PanelContent:
    button = Button(action="add_server", label="Add", primary=True, params=live.params())
    form = Form(fields=entities.server_fields(None, live.state), button=button)
    hint = "You add its locations and components after this."
    return PanelContent(blocks=[form, Text(text=hint, hint=True)], subtitle=live.subtitle)
