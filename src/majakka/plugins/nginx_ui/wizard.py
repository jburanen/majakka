"""Adding a site, step by step: the site, who gets in, and HTTPS. The steps only collect: what was
entered goes along in the buttons, and nothing is made until the end of the last one. The page of a
site has the same choice of a certificate."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Buttons,
    FieldType,
    Form,
    Group,
    InputField,
    PanelContent,
    Text,
)

from . import sites
from .cert_pages import file_fields
from .certs import Certificate
from .pages import HOME, title
from .state import MAIN, Site, State

ADD = f"{HOME}/pages/add_site"
STEPS = ("Site", "Access and options", "HTTPS")
ASKS = (
    ("server", "domains", "name", "kind", "upstream", "root", "target"),
    ("rule", "max_body", "websockets", "fallback", "keep_path"),
    ("https", "redirect"),
)
NAMES = [n for asks in ASKS for n in asks]
UPLOAD, NONE = "upload", ""
ON_OFF = {"true": "Enabled", "false": "Disabled"}
KINDS = {
    "proxy": "Another server or container (reverse proxy)",
    "files": "Files on the server of nginx",
    "redirect": "Another address (redirect)",
}


@dataclass
class Work:
    """What happens to a site now, or why it did not work. Only in memory."""

    params: dict[str, str] = field(default_factory=dict)  # to fill in the steps again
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


def _https(state: State, server: str, names: list[str], new: bool) -> InputField:
    choices, usual = {}, ""
    for c in usable(state, server, names):
        good = c.covers(names)
        note = "" if good else " (not for these names)"
        choices[f"have:{c.id}"] = f"{c.name}, until {c.expires:%Y-%m-%d}{note}"
        usual = usual or (f"have:{c.id}" if good else "")
    if names and not any(sites.why_not_public(n) for n in names):
        for key, name in state.credentials.items():
            where, _, id_ = key.rpartition("/")
            if where == server:
                choices[f"dns:{id_}"] = f"New from Let's Encrypt, with a DNS record ({name})"
                usual = usual or f"dns:{id_}"
        if not any(n.startswith("*.") for n in names):
            choices["http"] = "New from Let's Encrypt, on port 80"
            usual = usual or "http"
    choices[UPLOAD] = "Upload one"
    if new:
        choices[NONE] = "None: only HTTP"
    return InputField(
        name="https",
        label="Certificate",
        type=FieldType.SELECT,
        choices=choices,
        default=usual or (NONE if new else UPLOAD),
    )


def https_fields(
    state: State, server: str, names: list[str], new: bool, redirect: bool
) -> list[InputField]:
    upload = {"https": UPLOAD}
    fields = [_https(state, server, names, new)]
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


def _fields(state: State) -> dict[str, InputField]:
    rules = {f: title(f) for f in state.files() if any(r.rule for r in state.of(f))}
    found = [
        InputField(
            name="server",
            label="Server",
            type=FieldType.SELECT,
            choices={s.name: s.name for s in state.servers if not s.problem},
            default=MAIN,
        ),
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
            max_length=300,
            placeholder="http://192.0.2.10:8080",
            help="As nginx reaches it.",
            when={"kind": "proxy"},
        ),
        InputField(
            name="root",
            label="Folder",
            max_length=300,
            placeholder="/var/www/shop",
            help="On the server of nginx, or in its container.",
            when={"kind": "files"},
        ),
        InputField(
            name="target",
            label="Address that they go to",
            max_length=500,
            placeholder="https://www.example.com",
            when={"kind": "redirect"},
        ),
        InputField(
            name="rule",
            label="Who gets in",
            type=FieldType.SELECT,
            choices={"": "Everyone (public)"} | rules,
            default="",
            help="One of the rules of this plugin.",
        ),
        InputField(
            name="max_body",
            label="Largest upload in MB",
            max_length=7,
            help="Empty: what nginx allows, which is usually 1 MB.",
        ),
        InputField(
            name="websockets",
            label="Websockets",
            type=FieldType.SELECT,
            choices=ON_OFF,
            default="true",
            buttons=True,
        ),
        InputField(
            name="fallback",
            label="Show index.html for pages that are not there",
            type=FieldType.BOOL,
            default=False,
            help="For apps that run in the browser.",
        ),
        InputField(
            name="keep_path",
            label="Keep the page that visitors asked for",
            type=FieldType.BOOL,
            default=True,
        ),
    ]
    return {f.name: f for f in found}


_ONLY = {
    "rule": ("proxy", "files"),
    "max_body": ("proxy", "files"),
    "websockets": ("proxy",),
    "fallback": ("files",),
    "keep_path": ("redirect",),
}


def _typed(fields: list[InputField], view: dict[str, str]) -> list[InputField]:
    """With what was entered before."""
    found = []
    for f in fields:
        if f.name in view and f.type not in (FieldType.FILES, FieldType.SECRET):
            value: Any = view[f.name]
            if f.type is FieldType.BOOL:
                value = value == "true"
            elif f.choices and value not in f.choices:
                value = f.default
            f = f.model_copy(update={"default": value})
        found.append(f)
    return found


def _asked(state: State, view: dict[str, str], step: int) -> list[InputField]:
    """The fields of one of the first two steps, with what was entered."""
    fields, kind = _fields(state), view.get("kind", "proxy")
    asked = [fields[n] for n in ASKS[step] if kind in _ONLY.get(n, (kind,))]
    return _typed([f for f in asked if f.name != "server" or state.several], view)


def _done(state: State, view: dict[str, str], step: int) -> Text:
    """What was entered in a step before this one. It only changes after going back."""
    kind, lines = view.get("kind", "proxy"), []
    for f in _asked(state, view, step):
        if f.when.get("kind", kind) != kind:
            continue
        value = "" if f.default is None else str(f.default)
        if f.type is FieldType.BOOL:
            value = "Enabled" if f.default else "Disabled"
        elif f.choices:
            value = f.choices.get(value, value)
        elif not value:
            value = {"name": sites.check(view).name, "max_body": "What nginx allows"}[f.name]
        lines.append(f"{f.label}: {value}")
    return Text(text="\n".join(lines))


def page(state: State, view: dict[str, str]) -> PanelContent:
    """The steps up to this one: those before it as they were entered, and this one to fill in."""
    text = view.get("step", "0")
    step = int(text) if text in ("0", "1", "2") else 0
    titles = [f"Step {n + 1} of {len(STEPS)}: {x}" for n, x in enumerate(STEPS)]
    blocks: list[Any] = []
    now: list[Any] = []
    if step:
        try:
            spec = sites.check(view)
        except ValueError as exc:  # an old address
            return PanelContent(blocks=[Text(text=str(exc), status=HealthStatus.WARNING)])
        for n in range(step):
            blocks.append(Group(title=f"✓ {titles[n]}", blocks=[_done(state, view, n)]))
    if step == 2:
        server = view.get("server", MAIN) if state.several else MAIN
        asked = _typed(https_fields(state, server, spec.domains, new=True, redirect=True), view)
        if said := next(filter(None, map(sites.why_not_public, spec.domains)), ""):
            now.append(Text(text=said, hint=True))
    else:
        asked = _asked(state, view, step)
    here = {f.name for f in asked}
    # What the other steps have, so that nothing is lost on the way back either.
    params = {k: v for k, v in view.items() if k in NAMES and k not in here}
    params["step"] = str(step)
    more = [Button(action="back", label="Back", params=params)] if step else []
    button = Button(
        action="add_site" if step == 2 else "next",
        label="Add the site" if step == 2 else "Next",
        primary=True,
        params=params,
    )
    now.append(Form(fields=asked, button=button, more=more, stacked=True))
    blocks.append(Group(title=titles[step], blocks=now))
    return PanelContent(blocks=blocks)


def https_group(state: State, s: Site) -> Group | None:
    """On the page of a site that is there."""
    names = sites.names_of(s.parts)
    if s.made_by or s.problem or not s.servers:
        return None
    now = [
        c
        for c in state.certificates
        if c.server == s.server and s.key in {x.key for x in state.sites_with(c)}
    ]
    has = sites.has_https(s.parts)
    if has:
        hint = (
            f"It uses {', '.join(c.name for c in now)}."
            if now
            else "It uses one that Nginx UI does not list."
        )
    else:
        hint = "This site has only HTTP. It gets the same servers for HTTPS, on port 443."
    save = Button(
        action="secure",
        label="Use this certificate" if has else "Turn on HTTPS",
        primary=True,
        params={"site": s.key},
    )
    fields = https_fields(state, s.server, names, new=False, redirect=not has)
    if now:  # the one that it has
        fields = _typed(fields, {"https": f"have:{now[0].id}"})
    return Group(title="HTTPS", hint=hint, blocks=[Form(fields=fields, button=save, stacked=True)])


def waiting(work: Work) -> PanelContent:
    """In place of a site that is not there yet, or never came."""
    if not work.problem:
        text = "This site is being added. A new certificate can take a few minutes."
        return PanelContent(blocks=[Text(text=text)], reload_seconds=3)
    again = Button(action="try_again", label="Back to the form", primary=True)
    return PanelContent(
        blocks=[
            Text(text=f"The site was not added. {work.problem}", status=HealthStatus.CRITICAL),
            Buttons(items=[again]),
        ]
    )
