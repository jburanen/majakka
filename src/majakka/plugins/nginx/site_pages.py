"""The page of a site: its servers, the locations in each, and the file itself. What they show was
read from the host just now, and each button sends the checksum of that along."""

from __future__ import annotations

from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Buttons,
    Cell,
    Divider,
    Link,
    Links,
    PanelContent,
    Table,
    Text,
    drawer_href,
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

    def where(self, at: str = "") -> dict[str, str]:
        return {"host": self.place.id, "path": self.site.path} | ({"at": at} if at else {})

    def params(self, at: str = "") -> dict[str, str]:
        return self.where(at) | {"sum": self.sum}

    def href(self, drawer: str, at: str) -> str:
        """Of a server or location."""
        return drawer_href("nginx", drawer, self.where(at))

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
                Cell(text=name, href=live.href("location", here)),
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
                drawer="add_location",
                label="Add a location",
                icon="add",
                with_label=True,
                params=live.where(at),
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
                    Cell(text=entities.server_title(d), href=live.href("server", at)),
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
                drawer="add_server",
                label="Add a server",
                icon="add",
                with_label=True,
                params=live.where(),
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
