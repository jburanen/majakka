"""The drawer to add a site: the site, who gets in, and HTTPS. The drawer of a site that is there
has the same choice of a certificate. Also what is known about a site while a job works on it."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Buttons,
    DrawerContent,
    DrawerGroup,
    Fields,
    FieldType,
    InputField,
    Suggest,
    Text,
)

from . import placeholder, sites
from .cert_pages import file_fields
from .certs import Certificate
from .pages import title
from .state import MAIN, State

NAMES = (
    *("server", "domains", "name", "kind", "upstream", "root", "target"),
    *("page_title", "page_text"),
    *("rule", "max_body", "websockets", "fallback", "keep_path", "https", "redirect"),
)
AUTO = "auto"  # one that is there for the names
UPLOAD, NONE = "upload", ""
ON_OFF = {"true": "Enabled", "false": "Disabled"}
KINDS = {
    "proxy": "Another server or container (reverse proxy)",
    "files": "Files on the server of nginx",
    "redirect": "Another address (redirect)",
    "page": "A placeholder page",
}


@dataclass
class Work:
    """What happens to a site now, or why it did not work. Only in memory."""

    params: dict[str, str] = field(default_factory=dict)  # to fill in the drawer again
    problem: str = ""  # empty while it runs


def usable(state: State, server: str, names: list[str]) -> list[Certificate]:
    """Those for all of these names, that end last first, and then the others of the user's own:
    some use one for names that it is not for. The others of Let's Encrypt are for one site each."""
    now = datetime.now(UTC)
    good = [
        c
        for c in state.certificates
        if c.server == server
        and c.path
        and c.key_path
        and c.expires
        and not c.ended(now)
        and (c.covers(names) or c.kind == "own")
    ]
    return sorted(good, key=lambda c: (c.covers(names), c.expires or now), reverse=True)


def choices(state: State, server: str, names: list[str]) -> dict[str, str]:
    """For a site with these names that is there."""
    found = {}
    for c in usable(state, server, names):
        note = "" if c.covers(names) else " (not for these names)"
        found[f"have:{c.id}"] = f"{c.name}, until {c.expires:%Y-%m-%d}{note}"
    if names and not any(sites.why_not_public(n) for n in names):
        for key, name in state.credentials.items():
            where, _, id_ = key.rpartition("/")
            if where == server:
                found[f"dns:{id_}"] = f"New from Let's Encrypt, with a DNS record ({name})"
        if not any(n.startswith("*.") for n in names):
            found["http"] = "New from Let's Encrypt, on port 80"
    return found | {UPLOAD: "Upload one"}


def _all_choices(state: State) -> dict[str, str]:
    """For a new site: its names and its server are not known yet. See chosen()."""
    now, found = datetime.now(UTC), {}
    if state.certificates:
        found[AUTO] = "One that is there for all of these names"

    def where(server: str) -> str:
        return f", on {server}" if state.several else ""

    for c in state.certificates:
        if c.kind == "own" and c.path and c.key_path and c.expires and not c.ended(now):
            names = ", ".join(c.names[:3]) + (" and more" if len(c.names) > 3 else "")
            found[f"have:{c.server}/{c.id}"] = f"{c.name} ({names}){where(c.server)}"
    for key, name in state.credentials.items():
        text = f"New from Let's Encrypt, with a DNS record ({name})"
        found[f"dns:{key}"] = text + where(key.rpartition("/")[0])
    found["http"] = "New from Let's Encrypt, on port 80"
    return found | {UPLOAD: "Upload one", NONE: "None: only HTTP"}


def suggested(state: State) -> dict[str, str]:
    """For a workflow, which has no file to upload."""
    return {k: v for k, v in _all_choices(state).items() if k not in (UPLOAD, NONE)}


def chosen(state: State, server: str, names: list[str], https: str) -> str:
    """What was chosen of those, without the server in it. Raises ValueError."""
    if https == AUTO:
        good = [c for c in usable(state, server, names) if c.covers(names)]
        if not good:
            raise ValueError("There is no certificate for all of these names. Choose another way.")
        return f"have:{good[0].id}"
    how, _, key = https.partition(":")
    where, _, id_ = key.rpartition("/")
    if where and where != server:
        raise ValueError(f"That is on {where}, and the site on {server}.")
    return f"{how}:{id_}" if key else https


def page_fields(
    when: dict[str, str] | None = None, now: tuple[str, str] = ("", ""), required: bool = True
) -> list[InputField]:
    """What a placeholder page says. ``now``: its title and text. Without a title, a new one has
    the first name of its site."""
    title, text = now
    return [
        InputField(
            name="page_title",
            label="Title of the page",
            required=required,
            max_length=placeholder.MAX_TITLE,
            default=title or None,
            placeholder="Coming soon",
            help="" if required else "Empty: the first name of the site.",
            when=when or {},
        ),
        InputField(
            name="page_text",
            label="Text of the page",
            lines=5,
            max_length=placeholder.MAX_TEXT,
            default=text or None,
            placeholder="This site is being built.",
            help="An empty line starts a new paragraph.",
            when=when or {},
        ),
    ]


def for_workflow() -> list[InputField]:
    """What a workflow asks for to add a site. The drawer sends the same."""
    proxy, files, redirect, page = ({"kind": k} for k in KINDS)
    return [
        InputField(
            name="domains",
            label="Domains",
            required=True,
            max_length=5000,
            placeholder="www.example.com, example.com",
            help="Separated by commas. Their DNS records have to lead to this nginx.",
        ),
        InputField(
            name="name",
            label="Name of the site",
            max_length=100,
            help="In Nginx UI. Empty: the first of its domains.",
        ),
        InputField(
            name="server",
            label="Server",
            max_length=100,
            suggest=Suggest.PLUGIN,
            help="A node of Nginx UI. Empty: Nginx UI itself.",
        ),
        InputField(
            name="kind",
            label="Visitors get",
            type=FieldType.SELECT,
            choices=KINDS,
            default="proxy",
            required=True,
        ),
        InputField(
            name="upstream",
            label="Forward to",
            required=True,
            max_length=300,
            placeholder="http://192.0.2.10:8080",
            help="As nginx reaches it.",
            when=proxy,
        ),
        InputField(
            name="root",
            label="Folder",
            required=True,
            max_length=300,
            placeholder="/var/www/shop",
            help="On the server of nginx, or in its container.",
            when=files,
        ),
        InputField(
            name="target",
            label="Address that they go to",
            required=True,
            max_length=500,
            placeholder="https://www.example.com",
            when=redirect,
        ),
        InputField(
            name="keep_path",
            label="Keep the page that visitors asked for",
            type=FieldType.BOOL,
            default=True,
            when=redirect,
        ),
        *page_fields(when=page, required=False),
        InputField(
            name="rule",
            label="Rule",
            max_length=100,
            suggest=Suggest.PLUGIN,
            help="Who gets in. Empty: everyone who can reach it.",
        ),
        InputField(
            name="max_body",
            label="Largest upload in MB",
            type=FieldType.NUMBER,
            min=0,
            max=1_000_000,
            help="Empty: what nginx allows, which is usually 1 MB.",
        ),
        InputField(
            name="websockets",
            label="WebSockets",
            type=FieldType.BOOL,
            default=True,
            when=proxy,
        ),
        InputField(
            name="fallback",
            label="Show index.html for pages that are not there",
            type=FieldType.BOOL,
            default=False,
            when=files,
        ),
        InputField(
            name="https",
            label="Certificate",
            max_length=200,
            suggest=Suggest.PLUGIN,
            help="auto for one that is there for all of the domains, or http for a new one from "
            "Let's Encrypt on port 80. Empty: only HTTP. The list has the others.",
        ),
        InputField(
            name="redirect",
            label="With a certificate: send HTTP on to HTTPS",
            type=FieldType.BOOL,
            default=True,
        ),
    ]


def https_fields(found: dict[str, str], redirect: bool) -> list[InputField]:
    """``found``: the certificates to choose from. The first one is chosen."""
    upload = {"https": UPLOAD}
    fields = [
        InputField(
            name="https",
            label="Certificate",
            type=FieldType.SELECT,
            choices=found,
            default=next(iter(found)),
        )
    ]
    fields.append(
        InputField(
            name="cert_name",
            label="Name of the certificate",
            max_length=60,
            placeholder="Lab wildcard",
            when=upload,
        )
    )
    fields += file_fields(upload)
    if redirect:
        fields.append(
            InputField(
                name="redirect",
                label="Send visitors from HTTP to HTTPS",
                type=FieldType.SELECT,
                choices=ON_OFF,
                default="true",
                buttons=True,
            )
        )
    return fields


def _site(state: State) -> list[InputField]:
    server = InputField(
        name="server",
        label="Server",
        type=FieldType.SELECT,
        choices={s.name: s.name for s in state.servers if not s.problem},
    )
    return [
        *([server] if state.several else []),
        InputField(
            name="domains",
            label="Names that visitors use",
            required=True,
            max_length=5000,
            placeholder="www.example.com, example.com",
            help="Separated by commas. Their DNS records have to lead to this nginx.",
        ),
        InputField(
            name="name",
            label="Name of the site in Nginx UI",
            max_length=100,
            help="Empty: the first of its names.",
        ),
        InputField(
            name="kind",
            label="Visitors get",
            type=FieldType.SELECT,
            choices=KINDS,
            default="proxy",
        ),
        InputField(
            name="upstream",
            label="Where it runs",
            required=True,
            max_length=300,
            placeholder="http://192.0.2.10:8080",
            help="As nginx reaches it.",
            when={"kind": "proxy"},
        ),
        InputField(
            name="root",
            label="Folder",
            required=True,
            max_length=300,
            placeholder="/var/www/shop",
            help="On the server of nginx, or in its container.",
            when={"kind": "files"},
        ),
        InputField(
            name="target",
            label="Address that they go to",
            required=True,
            max_length=500,
            placeholder="https://www.example.com",
            when={"kind": "redirect"},
        ),
        *page_fields(when={"kind": "page"}, required=False),
    ]


def _options(state: State) -> list[InputField]:
    """Several kinds of site ask for the same: each has fields of its own, see entered()."""
    rules = {f: title(f) for f in state.files() if any(r.rule for r in state.of(f))}
    fields = []
    for kind in ("proxy", "files", "page"):
        fields.append(
            InputField(
                name=f"rule_{kind}",
                label="Who gets in",
                type=FieldType.SELECT,
                choices={"": "Everyone (public)"} | rules,
                default="",
                help="One of the rules of this plugin.",
                when={"kind": kind},
            )
        )
        if kind != "page":
            fields.append(
                InputField(
                    name=f"max_body_{kind}",
                    label="Largest upload in MB",
                    max_length=7,
                    help="Empty: what nginx allows, which is usually 1 MB.",
                    when={"kind": kind},
                )
            )
    return [
        *fields,
        InputField(
            name="websockets",
            label="Websockets",
            type=FieldType.SELECT,
            choices=ON_OFF,
            default="true",
            buttons=True,
            when={"kind": "proxy"},
        ),
        InputField(
            name="fallback",
            label="Show index.html for pages that are not there",
            type=FieldType.BOOL,
            default=False,
            help="For apps that run in the browser.",
            when={"kind": "files"},
        ),
        InputField(
            name="keep_path",
            label="Keep the page that visitors asked for",
            type=FieldType.BOOL,
            default=True,
            when={"kind": "redirect"},
        ),
    ]


def entered(params: dict[str, str]) -> dict[str, str]:
    """By the names of NAMES, whatever the kind of site."""
    kind = params.get("kind", "proxy")
    found = {k: v for k, v in params.items() if k in NAMES}
    for name in ("rule", "max_body"):
        if (value := params.get(f"{name}_{kind}")) is not None:
            found[name] = value
    return found


def _typed(fields: list[InputField], before: dict[str, str]) -> list[InputField]:
    """With what was entered before."""
    found = []
    for f in fields:
        name = f.name
        for kind in KINDS:
            name = name.removesuffix(f"_{kind}")
        if name in before and f.type not in (FieldType.FILES, FieldType.SECRET):
            value: Any = before[name]
            if name == "https" and ":" in value:  # chosen() took the server out
                value = value.replace(":", f":{before.get('server') or MAIN}/")
            if f.type is FieldType.BOOL:
                value = value == "true"
            elif f.choices and value not in f.choices:
                value = f.default
            f = f.model_copy(update={"default": value})
        found.append(f)
    return found


def drawer(state: State, before: dict[str, str], retry: str = "") -> DrawerContent:
    """``before``: what was entered for one that did not work, and ``retry`` its key."""
    https = https_fields(_all_choices(state), redirect=True)
    groups = {
        "Site": _site(state),
        "Access and options": _options(state),
        "HTTPS": https,
    }
    hints = {"HTTPS": "Let's Encrypt has none for internal names, such as app.example.lan."}
    return DrawerContent(
        columns=[
            [
                DrawerGroup(
                    title=name, hint=hints.get(name, ""), parts=[Fields(fields=_typed(f, before))]
                )
            ]
            for name, f in groups.items()
        ],
        save=Button(action="add_site", label="Add", params={"retry": retry} if retry else {}),
    )


def waiting(key: str, work: Work) -> list[Text | Buttons]:
    """Above the sites, about one that is not there yet, or never came."""
    name = key.partition("/")[2]
    if not work.problem:
        text = f"{name} is being added. A new certificate can take a few minutes."
        return [Text(text=text, hint=True)]
    where = {"retry": key}
    return [
        Text(text=f"{name} was not added. {work.problem}", status=HealthStatus.CRITICAL),
        Buttons(
            items=[
                Button(drawer="add_site", label="Back to the form", params=where),
                Button(action="dismiss", label="Dismiss", params={"site": key}),
            ]
        ),
    ]
