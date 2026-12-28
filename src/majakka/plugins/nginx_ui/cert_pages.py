"""What the panels about certificates show."""

from __future__ import annotations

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
    Link,
    Links,
    PanelContent,
    Table,
    Text,
    drawer_href,
)

from .certs import Certificate
from .pages import on_name, site_href
from .state import State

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
    return drawer_href("nginx_ui", "certificate", {"certificate": c.key})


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


def _edit(c: Certificate) -> Button:
    own = c.kind == "own"
    return Button(
        drawer="certificate",
        label=f"Edit {c.name}" if own else f"{managed(c)} manages it",
        icon="pencil",
        disabled=not own,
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
        row += [names, _expires(c), _uses(state, c), managed(c), c.issuer or "-"]
        row += [_edit(c), _delete(state, c)]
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
                    "",
                ],
                fixed=fixed,
                rows=rows,
                search=True,
                page_size=50,
                tools=[
                    Button(drawer="add_certificate", label="Add a certificate", icon="add"),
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


def add_drawer(state: State) -> DrawerContent:
    name = InputField(
        name="cert_name", label="Name", required=True, max_length=60, placeholder="Lab wildcard"
    )
    text = (
        "For a certificate that Let's Encrypt does not manage, such as one of your own authority. "
        "Replace it here before it ends."
    )
    groups = [
        DrawerGroup(title="Certificate", hint=text, parts=[Fields(fields=[name, *file_fields()])])
    ]
    if state.several:
        on = [
            InputField(name=on_name(s.id), label=s.name, type=FieldType.BOOL, default=not s.id)
            for s in state.servers
        ]
        groups.append(DrawerGroup(title="On these servers", parts=[Fields(fields=on)]))
    return DrawerContent(columns=[groups], save=Button(action="add_certificate", label="Add"))


def _about(state: State, c: Certificate) -> DrawerGroup:
    status, said = _LOOK[c.health()]
    parts: list[Any] = [Text(text=f"{said}.", status=status)] if c.health() != "ok" else []
    if c.error:
        parts.append(Text(label="What Nginx UI said last", text=c.error))
    uses = [s.name for s in state.sites_with(c)] + list(state.others_with(c))
    used = ", ".join(uses) or ("No site" if c.tells_use else "Not known")
    facts = {
        "Names": ", ".join(c.names) or "-",
        "Expires": f"{c.expires:%Y-%m-%d}" if c.expires else "Not known",
        "Issuer": c.issuer or "-",
        "Managed by": managed(c),
        "Used by": used,
        "File": c.path or "-",
    }
    parts += [Text(label=k, text=v) for k, v in facts.items()]
    return DrawerGroup(title="About it", parts=parts)


def edit_drawer(state: State, c: Certificate) -> DrawerContent:
    """What is known about it, and for one of the user's own, what can be changed."""
    subtitle = f"On {c.server}" if state.several else ""
    delete = _delete(state, c, "Delete") if state.unused(c) else None
    if c.kind != "own":
        text = f"{managed(c)} renews it, so there is nothing to change here."
        if c.kind == "acme" and not c.renews:
            text = "Turn its renewal on in Nginx UI, or it ends."
        group = _about(state, c)
        group.parts.append(Text(text=text, hint=True))
        return DrawerContent(name=c.name, subtitle=subtitle, columns=[[group]], delete=delete)
    name = InputField(name="cert_name", label="Name", required=True, max_length=60, default=c.name)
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
    hint = "Its sites go on with the new one: nothing changes in them. Without files, it stays."
    return DrawerContent(
        name=c.name,
        subtitle=subtitle,
        columns=[
            [
                DrawerGroup(title="Certificate", parts=[Fields(fields=[name])]),
                DrawerGroup(title="Replace it", hint=hint, parts=[Fields(fields=fields)]),
                _about(state, c),
            ]
        ],
        save=Button(action="edit_certificate", label="Save", params={"certificate": c.key}),
        delete=delete,
    )


def twins(state: State, c: Certificate) -> list[Certificate]:
    """On other servers."""
    return [
        x
        for x in state.certificates
        if x.server != c.server and x.name == c.name and x.kind == "own"
    ]
