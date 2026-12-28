"""What the panels about certificates show."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Cell,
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

from .certs import Certificate
from .pages import HOME, on_name, site_href
from .state import State

ADD = f"{HOME}/pages/add_certificate"
SHOW = {
    "all": "All certificates",
    "unused": "Without a site",
    "soon": "Ended, ends soon or failed",
    "own": "Managed by you",
}
_KIND = {"acme": "Let's Encrypt", "own": "You", "self": "Nginx UI (self-signed)"}
_LOOK = {
    "ok": (HealthStatus.OK, "Valid"),
    "soon": (HealthStatus.WARNING, "Ends soon"),
    "ended": (HealthStatus.CRITICAL, "Ended"),
    "failed": (HealthStatus.WARNING, "The last renewal failed"),
    "unknown": (HealthStatus.UNKNOWN, "Not known"),
}


def href(c: Certificate) -> str:
    return f"{HOME}/pages/certificate?{urlencode({'name': c.name, 'certificate': c.key})}"


def managed(c: Certificate) -> str:
    if c.kind == "synced":
        return "Another Nginx UI"
    if c.kind == "acme" and not c.renews:
        return "Let's Encrypt, renewal is off"
    return _KIND[c.kind]


def _status(c: Certificate) -> Cell:
    status, text = _LOOK[c.health()]
    return Cell(text=text, status=status, dot=True)


def _expires(c: Certificate) -> Any:
    return c.expires or Cell(text="Not known", muted=True)


def _uses(state: State, c: Certificate) -> Any:
    links = [Link(text=s.name, href=site_href(s.key)) for s in state.sites_with(c)]
    links += [Link(text=x) for x in state.others_with(c)]
    if links:
        return Links(links=links, shown=2, fit=True)
    if not c.tells_use:
        text = "This version of Nginx UI does not say what uses a certificate"
        return Cell(text="Not known", muted=True, tooltip=text)
    return Cell(text="No site", status=HealthStatus.WARNING)


def _delete(state: State, c: Certificate, label: str = "Delete") -> Button:
    free = state.unused(c)
    return Button(
        action="delete_certificate",
        label=label if free else "Only one that surely nothing uses can be deleted",
        icon="delete",
        danger=True,
        disabled=not free,
        confirm=f"Delete the certificate {c.name} from Nginx UI? It is no longer renewed. Its "
        "files stay on the server.",
        params={"certificate": c.key},
    )


def _shown(state: State, c: Certificate, show: str) -> bool:
    return {
        "unused": state.unused(c),
        "soon": c.health() in ("soon", "ended", "failed"),
        "own": c.kind == "own",
    }.get(show, True)


def certificates(state: State, view: dict[str, str], read: Button) -> PanelContent:
    show = view.get("certs", "all")
    show = show if show in SHOW else "all"
    rows = []
    for c in state.certificates:
        if not _shown(state, c, show):
            continue
        row: list[Any] = [_status(c), Cell(text=c.name, href=href(c))]
        if state.several:
            row.append(c.server)
        names = Links(links=[Link(text=n) for n in c.names], shown=2) if c.names else "-"
        row += [names, _expires(c), _uses(state, c), managed(c), c.issuer or "-", _delete(state, c)]
        rows.append(row)
    where = ["Server"] if state.several else []
    pick = InputField(
        name="certs", label="Show", type=FieldType.SELECT, choices=SHOW, default=show, narrow=True
    )
    fixed = ["Status", "Certificate", *where, "Expires", "Sites", "Managed by", "Issuer"]
    return PanelContent(
        blocks=[
            Table(
                columns=[
                    "Status",
                    "Certificate",
                    *where,
                    "Names",
                    "Expires",
                    "Sites",
                    "Managed by",
                    "Issuer",
                    "",
                ],
                fixed=fixed,
                rows=rows,
                search=True,
                page_size=50,
                tools=[
                    Button(action="new_certificate", label="Add a certificate", icon="add"),
                    read,
                ],
                filters=[pick],
                empty="No certificates to show.",
            )
        ]
    )


def file_fields(when: dict[str, str] | None = None) -> list[InputField]:
    return [
        InputField(
            name="files",
            label="Certificate and private key",
            type=FieldType.FILES,
            help="One file with both, or one for each: PEM, DER or PKCS #12 (.pfx, .p12). Add the "
            "certificates of the authority that signed it, if you have them. The key goes to Nginx "
            "UI, and Majakka does not keep it.",
            when=when or {},
        ),
        InputField(
            name="cert_password",
            label="Password of the key",
            type=FieldType.SECRET,
            max_length=200,
            help="Only if it has one. nginx gets the key without it.",
            when=when or {},
        ),
    ]


def add_form(state: State) -> PanelContent:
    fields = [
        InputField(
            name="cert_name",
            label="Name",
            required=True,
            max_length=60,
            placeholder="Lab wildcard",
        ),
        *file_fields(),
    ]
    if state.several:
        fields += [
            InputField(
                name=on_name(s.id), label=f"On {s.name}", type=FieldType.BOOL, default=not s.id
            )
            for s in state.servers
        ]
    text = (
        "For a certificate that Let's Encrypt does not manage, such as one of your own authority. "
        "Replace it here before it ends."
    )
    save = Button(action="add_certificate", label="Add", primary=True)
    return PanelContent(
        blocks=[Text(text=text, hint=True), Form(fields=fields, button=save, stacked=True)]
    )


def certificate(state: State, c: Certificate) -> PanelContent:
    status, said = _LOOK[c.health()]
    blocks: list[Any] = []
    if c.health() != "ok":
        blocks.append(Text(text=f"{said}.", status=status))
    if c.error:
        blocks.append(Text(heading="What Nginx UI said last", text=c.error))
    if state.unused(c):
        blocks.append(Text(text="No site uses this certificate.", status=HealthStatus.WARNING))
    rows: list[list[Any]] = [
        ["Names", Links(links=[Link(text=n) for n in c.names]) if c.names else "-"],
        ["Expires", _expires(c)],
        ["Issuer", c.issuer or "-"],
        ["Managed by", managed(c)],
        ["Used by", _uses(state, c)],
        ["File", c.path or "-"],
    ]
    if state.several:
        rows.insert(0, ["Server", c.server])
    blocks.append(Table(columns=["What", "Value"], fixed=["What"], rows=rows))
    params = {"certificate": c.key}
    if c.kind == "own":
        fields = file_fields()
        fields += [
            InputField(
                name=on_name(s.id),
                label=f"Also on {s.name}",
                type=FieldType.BOOL,
                default=True,
                help="It has one with the same name.",
            )
            for s in state.servers
            if s.name in {t.server for t in twins(state, c)}
        ]
        replace = Button(action="replace_certificate", label="Replace", primary=True, params=params)
        blocks.append(
            Group(
                title="Replace",
                hint="Its sites go on with the new one: nothing changes in them.",
                blocks=[Form(fields=fields, button=replace, stacked=True)],
            )
        )
        name = InputField(
            name="cert_name", label="Name", required=True, max_length=60, default=c.name
        )
        rename = Button(action="rename_certificate", label="Rename", params=params)
        blocks.append(
            Group(title="Rename", blocks=[Form(fields=[name], button=rename, inline=True)])
        )
    else:
        text = f"{managed(c)} renews it, so there is nothing to replace here."
        if c.kind == "acme" and not c.renews:
            text = "Turn its renewal on in Nginx UI, or it ends."
        blocks.append(Text(text=text, hint=True))
    return PanelContent(blocks=blocks)


def twins(state: State, c: Certificate) -> list[Certificate]:
    """On other servers."""
    return [
        x
        for x in state.certificates
        if x.server != c.server and x.name == c.name and x.kind == "own"
    ]
