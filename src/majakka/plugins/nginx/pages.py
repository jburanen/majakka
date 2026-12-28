"""What the panels of the nginx plugin show, from what was last read."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Button,
    Buttons,
    Cell,
    FieldType,
    Filters,
    Form,
    Group,
    InputField,
    Link,
    Links,
    PanelContent,
    Table,
    Text,
    utc_text,
)

from .components import ACCESS, KINDS
from .files import Entry
from .state import AccessFile, Certificate, Component, Server, SiteFile, State, port_of
from .state import Found as Everything

HOME = "/plugins/nginx"
SOON = timedelta(days=21)  # certbot renews 30 days before the end, so it did not work by then
VISITORS = {"static": "Files on this host", "proxy": "Another server (reverse proxy)"}
SATISFY = {
    "any": "Any: from one of the addresses, or with a password",
    "all": "All: from one of the addresses, and with a password",
}
NO_LIST, NO_CERTIFICATE = "Everyone", "None: only HTTP"
SEEN = (
    "nginx looks at the address that connects to it. Behind another proxy or NAT that can be the "
    "address of the proxy for everyone, so do not allow that one."
)


@dataclass(frozen=True, slots=True)
class Place:
    """One nginx: that of a host, or that in a container there."""

    host: Host
    container: str = ""  # its name, as it is another one after an update

    @property
    def id(self) -> str:
        return f"{self.host.id}/{self.container}" if self.container else self.host.id

    @property
    def name(self) -> str:
        return f"{self.host.name} / {self.container}" if self.container else self.host.name


Found = list[tuple[Place, State]]


def seen(state: State | None) -> str:
    box = state.container if state else None
    if box is None or box.host_network:
        return SEEN
    which = f", {' and '.join(box.gateways)}," if box.gateways else ""
    return (
        f"{SEEN} In a container, nginx can also see the gateway of Docker{which} for visitors over "
        "IPv6 or from the same host."
    )


def href(page: str, host: Place, **query: str) -> str:
    return f"{HOME}/pages/{page}?{urlencode({'host': host.id} | query)}"


def site_href(host: Place, site: SiteFile) -> str:
    return href("site", host, site=site.name, path=site.path)


def files_href(host: Place, site: SiteFile, root: str = "", folder: str = "") -> str:
    more = {k: v for k, v in (("root", root), ("folder", folder)) if v}
    return href("files", host, site=site.name, path=site.path, **more)


def file_href(host: Place, site: SiteFile, root: str, folder: str, name: str) -> str:
    return href("file", host, file=name, path=site.path, root=root, folder=folder)


def list_href(host: Place, name: str) -> str:
    return href("access", host, list=name)


def message(text: str, status: HealthStatus | None = None) -> PanelContent:
    return PanelContent(blocks=[Text(text=text, status=status)])


def no_hosts() -> PanelContent:
    return message(
        "No host uses this plugin yet. Give a Linux host with nginx, or with Docker and nginx in a "
        "container, the tag nginx, or tick it there."
    )


def _host(host: Host) -> Cell:
    return Cell(text=host.name, href=f"/hosts/named/{quote(host.name, safe='')}", os_logo=host.id)


def _read(last: datetime | None) -> Button:
    return Button(action="list", label="Read again", icon="refresh", last=last)


# ---------------------------------------------------------------- overview
def hosts(
    all_hosts: list[Host], read: dict[str, Everything], errors: dict[str, str]
) -> PanelContent:
    if not all_hosts:
        return no_hosts()
    rows: list[list[Any]] = []

    def nothing(h: Host, box: str, text: str, status: HealthStatus) -> None:
        icon = Cell(text=text, status=status, icon=True)
        rows.append([icon, _host(h), box, "-", text, "-", None])

    for h in all_hosts:
        found, error = read.get(h.id), errors.get(h.id, "")
        if found is None:
            status = HealthStatus.CRITICAL if error else HealthStatus.UNKNOWN
            nothing(h, "-", error or "Not read yet", status)
        elif not found.places:
            text = error or "There is no nginx on this host, and none in a container"
            nothing(h, "-", text, HealthStatus.UNKNOWN)
        for name, s in found.places.items() if found else ():
            box = name or "The host itself"
            if s.problem:
                nothing(h, box, error or s.problem, HealthStatus.WARNING)
                continue
            good = s.ok and s.running and not error
            said = (
                error
                or ("" if s.ok else "nginx refuses its configuration")
                or ("" if s.running else "Stopped")
                or "Running"
            )
            status = HealthStatus.OK if good else HealthStatus.CRITICAL
            renews: Any = "-" if not s.certbot else "Automatic"
            if s.certbot and not s.renews:
                renews = Cell(text="Not scheduled", status=HealthStatus.WARNING)
            reload = Button(
                action="reload",
                label="Load the configuration again",
                icon="restart",
                params={"host": Place(h, name).id},
            )
            rows.append(
                [
                    Cell(text=said, status=status, icon=True),
                    _host(h),
                    box,
                    s.version or "-",
                    Cell(text=said, tooltip=s.test),
                    renews,
                    reload,
                ]
            )
    return PanelContent(
        blocks=[
            Table(
                columns=["Status", "Host", "Container", "Version", "State", "Renewal", ""],
                fixed=["Status", "Version", "Renewal"],
                rows=rows,
                tools=[_read(min((f.read_at for f in read.values()), default=None))],
            )
        ]
    )


def _expiry(state: State, file: str) -> Certificate | None:
    return next((c for c in state.certificates if c.path == file), None)


def expires_soon(cert: Certificate, now: datetime) -> bool:
    return cert.expires is not None and cert.expires - now < SOON


def _until(cert: Certificate, now: datetime) -> Cell | str:
    if cert.expires is None:
        return "-"
    days = (cert.expires - now).days
    status = HealthStatus.OK
    if expires_soon(cert, now):
        status = HealthStatus.WARNING if days >= 7 else HealthStatus.CRITICAL
    text = f"{days} days" if cert.expires > now else "Expired"
    return Cell(text=text, status=status, tooltip=utc_text(cert.expires))


def _address(state: State, server: Server, name: str) -> str | None:
    if name.startswith(("*", "~", ".")) or name == "_" or not name:
        return None
    scheme, usual = ("https", "443") if server.tls else ("http", "80")
    port = next((port_of(x) for x in server.listens), usual)
    port = str(state.outside(int(port)))
    return f"{scheme}://{name}" + ("" if port == usual else f":{port}")


def _domains(state: State, site: SiteFile) -> Links:
    links: dict[str, Link] = {}
    for server in sorted(site.servers, key=lambda s: not s.tls):
        for name in server.names:
            if name and name != "_" and name not in links:
                links[name] = Link(text=name, href=_address(state, server, name))
    return Links(links=list(links.values()), shown=2)


def _does(site: SiteFile) -> str:
    server = next((s for s in site.servers if s.upstream or s.root), None)
    if server is None:
        redirect = next((s.redirect for s in site.servers if s.redirect), "")
        return f"Redirects to {redirect}" if redirect else "Other"
    return server.upstream or server.root


def sites(all_hosts: list[Host], found: Found, last: datetime | None) -> PanelContent:
    if not all_hosts:
        return no_hosts()
    now = datetime.now(UTC)
    rows: list[list[Any]] = []
    keys = []
    for h, s in found:
        for site in s.sites:
            certs = [c for x in site.servers if (c := _expiry(s, x.certificate))]
            tls = any(x.tls for x in site.servers)
            access: Any = Cell(text="Everyone", muted=True)
            if site.access:
                access = Links(
                    links=[Link(text=a, href=list_href(h, a)) for a in site.access], shown=2
                )
            elif site.own_rules:
                access = Cell(text="Its own rules", muted=True)
            name = Cell(
                text=site.name,
                href=site_href(h, site),
                info=site.problem[:200],
            )
            params = {"host": h.id, "path": site.path}
            toggle = Button(
                action="disable" if site.enabled else "enable",
                label="Turn off"
                if site.enabled and site.can_toggle
                else "Turn on"
                if site.can_toggle
                else "It is only in the container, or a single file from the host"
                if s.container
                else "This file is always loaded",
                icon="power",
                on=site.enabled,
                disabled=not site.can_toggle,
                confirm=f"Turn off {site.name} on {h.name}? Its visitors then get the default site."
                if site.enabled and site.can_toggle
                else "",
                params=params,
            )
            files = Cell(text="Files", href=files_href(h, site)) if site.roots else None
            until: Any = _until(min(certs, key=_ends), now) if certs else "Yes" if tls else "-"
            rows.append(
                [toggle, name, _domains(s, site), h.name, _does(site), until, access, files]
            )
            keys.append(f"{h.id} {site.path}")
    return PanelContent(
        blocks=[
            Table(
                columns=["On", "Site", "Domains", "Host", "Serves", "HTTPS", "Access", "Files"],
                fixed=["On", "HTTPS", "Access", "Files"],
                rows=rows,
                keys=keys,
                favorites=True,
                search=True,
                page_size=50,
                empty="No sites yet.",
                tools=[
                    _read(last),
                    Button(
                        action="new", label="Add a site", icon="add", with_label=True, primary=True
                    ),
                ],
            )
        ]
    )


def _ends(cert: Certificate) -> datetime:
    return cert.expires or datetime.max.replace(tzinfo=UTC)


def certificates(found: Found) -> PanelContent:
    now = datetime.now(UTC)
    rows: list[list[Any]] = []
    for h, s in found:
        for c in s.certificates:
            used = [x for x in s.sites if any(v.certificate == c.path for v in x.servers)]
            renew = None
            if c.lineage and s.certbot:
                params = {"host": h.id, "name": c.lineage}
                renew = Button(action="renew", label="Renew if due", icon="refresh", params=params)
            rows.append(
                [
                    Cell(text=c.lineage or c.path.rsplit("/", 1)[1], tooltip=c.path),
                    Links(links=[Link(text=n) for n in c.names], shown=2),
                    h.name,
                    _until(c, now),
                    Links(links=[Link(text=x.name, href=site_href(h, x)) for x in used], shown=2),
                    renew,
                ]
            )
    return PanelContent(
        blocks=[
            Table(
                columns=["Name", "Domains", "Host", "Expires in", "Used by", ""],
                fixed=["Expires in"],
                rows=rows,
                search=True,
                empty="No certificates found.",
            )
        ]
    )


# ---------------------------------------------------------------- a site
def _choose_host(found: Found, host: Place | None) -> Filters:
    choices = {"": "Choose a host"} | {h.id: h.name for h, _ in found}
    default = host.id if host else ""
    return Filters(
        fields=[
            InputField(
                name="host", label="Host", type=FieldType.SELECT, choices=choices, default=default
            )
        ]
    )


def _folder_help(state: State) -> str:
    if state.container is None:
        return "Made if it is not there."
    if not state.shared:
        return "This container has no folder of its host for files. Add a volume to it first."
    return f"In the container, in one of its volumes: {', '.join(state.shared)}."[:200]


def _site_fields(state: State) -> list[InputField]:
    static, proxy = {"kind": "static"}, {"kind": "proxy"}
    lists = {"": NO_LIST} | {a.spec.name: a.spec.name for a in state.access}
    certs = {"": NO_CERTIFICATE} | {c.lineage: c.lineage for c in state.certificates if c.lineage}

    fields = [
        InputField(
            name="kind",
            label="Visitors get",
            type=FieldType.SELECT,
            choices=VISITORS,
            default="static",
        ),
        InputField(
            name="domains",
            label="Domains",
            required=True,
            placeholder="www.example.com, example.com",
            max_length=5000,
            default=None,
        ),
        InputField(
            name="root",
            label="Folder",
            when=static,
            placeholder=f"{state.www}/ and the name" if state.www else "",
            help=_folder_help(state),
            max_length=250,
            default=None,
        ),
        InputField(
            name="upstream",
            label="Forward to",
            when=proxy,
            placeholder="http://192.0.2.10:8080",
            help="For nginx in a container, 127.0.0.1 is that container."
            if state.container and not state.container.host_network
            else "",
            max_length=300,
            default=None,
        ),
        InputField(
            name="access",
            label="Who gets in",
            type=FieldType.SELECT,
            choices=lists,
            default="",
        ),
        InputField(
            name="certificate",
            label="Certificate for HTTPS",
            type=FieldType.SELECT,
            choices=certs,
            default="",
        ),
        InputField(
            name="listing",
            label="List the files of folders without an index.html",
            type=FieldType.BOOL,
            when=static,
            default=False,
        ),
        InputField(
            name="fallback",
            label="Unknown addresses get index.html (single-page app)",
            type=FieldType.BOOL,
            when=static,
            default=False,
        ),
        InputField(
            name="websockets",
            label="WebSockets",
            type=FieldType.BOOL,
            when=proxy,
            default=True,
        ),
        InputField(
            name="pass_login",
            label="Send sign-ins on to the server",
            type=FieldType.BOOL,
            when=proxy,
            help="Turn it off if the server is confused by the passwords of an access list.",
            default=True,
        ),
        InputField(
            name="port",
            label="HTTP port",
            type=FieldType.NUMBER,
            min=1,
            max=65535,
            default=80,
        ),
        InputField(
            name="https_port",
            label="HTTPS port",
            type=FieldType.NUMBER,
            min=1,
            max=65535,
            default=443,
        ),
        InputField(
            name="max_body",
            label="Largest request (MB)",
            type=FieldType.NUMBER,
            min=0,
            max=100_000,
            help="0 for no limit.",
            default=1,
        ),
        InputField(
            name="redirect",
            label="Send HTTP on to HTTPS, with a certificate",
            type=FieldType.BOOL,
            default=True,
        ),
    ]
    fields.insert(0, InputField(name="name", label="Name", required=True, max_length=64))
    # The checkboxes last: those are next to the button.
    return sorted(fields, key=lambda f: f.type is FieldType.BOOL)


def new_site(found: Found, host: Place | None, state: State | None) -> PanelContent:
    if not found:
        return message("Nothing to add a site to: no host with nginx was read yet.")
    blocks: list[Any] = [_choose_host(found, host)]
    if host and state:
        button = Button(action="save", label="Add", primary=True, params={"host": host.id})
        blocks.append(Form(fields=_site_fields(state), button=button))
        blocks.append(
            Text(
                text="Get a certificate from Let's Encrypt on the page of the site, once it is "
                "there. You upload the files of the site after this.",
                hint=True,
            )
        )
    return PanelContent(blocks=blocks)


def https(
    host: Place, state: State, path: str, at: str, certificate: str, blocked: str
) -> PanelContent:
    """``certificate``: the file that the server has now."""
    now = datetime.now(UTC)
    blocks: list[Any] = []
    if (cert := _expiry(state, certificate)) and cert.expires:
        late = expires_soon(cert, now)
        blocks.append(
            Text(
                text=f"{', '.join(cert.names)}: valid until {utc_text(cert.expires)}.",
                status=HealthStatus.WARNING if late else HealthStatus.OK,
            )
        )
    if blocked:
        return PanelContent(blocks=[*blocks, Text(text=blocked, hint=True)])
    if state.certbot and not state.renews:
        blocks.append(
            Text(
                text="certbot does not renew certificates by itself on this host: its timer is "
                "off.",
                status=HealthStatus.WARNING,
            )
        )
    params = {"host": host.id, "path": path, "at": at}
    test = Button(action="certificate", label="Test", params=params | {"dry_run": "true"})
    get = Button(action="certificate", label="Get a certificate", primary=True, params=params)
    blocks.append(
        Buttons(
            items=[get, test],
            hint="From Let's Encrypt, for all domains of the server. They must lead to this host "
            "on port 80 from the internet. HTTPS is then turned on, and HTTP sent on to it.",
        )
    )
    return PanelContent(blocks=blocks)


# ---------------------------------------------------------------- components
def component_href(host: Place, kind: str, name: str) -> str:
    return href("component", host, component=name, kind=kind)


def _component_row(h: Place, s: State, kind: str, name: str, says: Any, link: str) -> list[Any]:
    used = [Link(text=x.name, href=site_href(h, x)) for x in s.uses(name, kind)]
    return [Cell(text=name, href=link), KINDS[kind].title, says, Links(links=used, shown=3), h.name]


def components(found: Found, only: str) -> PanelContent:
    rows: list[list[Any]] = []
    for kind in KINDS.values():
        if only not in ("", kind.id):
            continue
        for h, s in found:
            for a in s.access if kind.id == ACCESS else []:
                name = a.spec.name
                rows.append(_component_row(h, s, kind.id, name, short(a), list_href(h, name)))
            for c in s.components:
                if c.kind == kind.id and kind.spec:
                    said = kind.says(kind.spec.model_validate(c.spec))
                    link = component_href(h, kind.id, c.name)
                    rows.append(_component_row(h, s, kind.id, c.name, said, link))
    choices = {"": "All types"} | {k.id: k.title for k in KINDS.values()}
    return PanelContent(
        blocks=[
            Table(
                columns=["Name", "Type", "What it does", "Used by", "Host"],
                fixed=["Type"],
                rows=rows,
                search=True,
                page_size=50,
                empty="No components yet.",
                filters=[
                    InputField(
                        name="only",
                        label="Type",
                        type=FieldType.SELECT,
                        choices=choices,
                        default=only if only in choices else "",
                    )
                ],
                tools=[Button(action="new_component", label="Add a component", icon="add")],
            )
        ]
    )


def new_component(found: Found, host: Place | None, kind: str) -> PanelContent:
    if not found:
        return message("Nothing to add a component to: no host with nginx was read yet.")
    kind = kind if kind in KINDS else ACCESS
    choose = _choose_host(found, host)
    which = InputField(
        name="kind",
        label="Type",
        type=FieldType.SELECT,
        choices={k.id: k.title for k in KINDS.values()},
        default=kind,
    )
    blocks: list[Any] = [Filters(fields=[*choose.fields, which])]
    blocks.append(Text(text=f"{KINDS[kind].what}.", hint=True))
    if host and kind == ACCESS:
        blocks += new_list(found, host)
    elif host:
        name = InputField(name="name", label="Name", required=True, max_length=64)
        params = {"host": host.id, "kind": kind}
        button = Button(action="save_component", label="Add", primary=True, params=params)
        blocks.append(Form(fields=[name, *KINDS[kind].fields(None)], button=button))
    return PanelContent(blocks=blocks)


def component(host: Place, state: State, c: Component) -> PanelContent:
    kind = KINDS[c.kind]
    assert kind.spec is not None
    spec = kind.spec.model_validate(c.spec)
    params = {"host": host.id, "kind": c.kind, "component": c.name}
    blocks: list[Any] = [Text(text=f"{kind.title}: {kind.says(spec)}.")]
    if c.edited:
        text = "This file was changed by hand. If you save here, those changes are lost."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    button = Button(action="save_component", label="Save", primary=True, params=params)
    blocks.append(Form(fields=kind.fields(spec), button=button))
    said = Text(text="\n".join(kind.lines(spec)), code=True)
    blocks.append(Group(title="In nginx", blocks=[said]))
    blocks.append(_delete_component(state, c.kind, c.name, params))
    return PanelContent(blocks=blocks, subtitle=f"on {host.name}")


def _delete_component(state: State, kind: str, name: str, params: dict[str, str]) -> Buttons:
    used = state.uses(name, kind)
    delete = Button(
        action="delete_list" if kind == ACCESS else "delete_component",
        label="Delete",
        danger=True,
        disabled=bool(used),
        confirm=f"Delete the {KINDS[kind].title.lower()} {name}?",
        params=params,
    )
    hint = f"Used by {', '.join(x.name for x in used)}." if used else "No site uses it."
    return Buttons(items=[delete], hint=hint)


# ---------------------------------------------------------------- files
def _size(size: int) -> str:
    return f"{max(1, round(size / 1000)) if size else 0} KB"


def files(
    host: Place,
    s: SiteFile,
    root: str,
    folder: str,
    entries: list[Entry] | None,
    largest: int,
) -> PanelContent:
    params = {"host": host.id, "path": s.path, "root": root, "folder": folder}
    where = f"{root}/{folder}" if folder else root
    subtitle = f"{where} on {host.name}"
    if entries is None:
        text = "This folder is not there. Files that you upload to a site need it: save the site."
        return PanelContent(blocks=[Text(text=text)], subtitle=subtitle)
    blocks: list[Any] = []
    if len(s.roots) > 1:
        blocks.append(
            Filters(
                fields=[
                    InputField(
                        name="root",
                        label="Folder of the site",
                        type=FieldType.SELECT,
                        choices={r: r for r in s.roots},
                        default=root,
                    )
                ]
            )
        )
    rows: list[list[Any]] = []
    keys = []
    for e in entries:
        try:
            inside = f"{folder}/{e.name}" if folder else e.name
            if not e.name.isprintable():
                continue  # nothing can be done with it here
            link = None
            if e.folder:
                link = files_href(host, s, root, inside)
            elif not e.link and not e.name.startswith("."):
                link = file_href(host, s, root, folder, e.name)
        except UnicodeError:
            continue
        kind = "Folder" if e.folder else "Link" if e.link else "File"
        rows.append([Cell(text=e.name, href=link), kind, _size(e.size) if kind == "File" else "-"])
        rows[-1].append(e.changed)
        keys.append(e.name)
    if folder:
        above = files_href(host, s, root, folder.rpartition("/")[0])
        up = Links(links=[Link(text=f"Up from {folder}", href=above)])
        blocks.append(Table(columns=["Folder"], rows=[[up]]))
    blocks.append(
        Table(
            columns=["Name", "Type", "Size", "Changed"],
            fixed=["Type", "Size", "Changed"],
            rows=rows,
            keys=keys,
            search=True,
            page_size=100,
            empty="No files yet.",
            fields=[InputField(name="new_name", label="New name", max_length=200)],
            select=[
                Button(action="rename", label="Rename", params=params),
                Button(
                    action="delete_files",
                    label="Delete",
                    icon="delete",
                    danger=True,
                    confirm="Delete these files and folders?",
                    params=params,
                ),
            ],
        )
    )
    upload = Form(
        fields=[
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
        ],
        button=Button(action="upload", label="Upload", primary=True, params=params),
    )
    hint = "A file with the name of one that is there replaces it."
    blocks.append(Group(title="Upload", hint=hint, blocks=[upload]))
    name = InputField(name="name", label="New folder", required=True, max_length=200)
    make = Button(action="make_folder", label="Create", params=params)
    blocks.append(Form(fields=[name], button=make, inline=True))
    return PanelContent(blocks=blocks, subtitle=subtitle)


def file(host: Place, s: SiteFile, root: str, folder: str, name: str, text: str) -> PanelContent:
    where = f"{root}/{folder}/{name}" if folder else f"{root}/{name}"
    up = Links(links=[Link(text=f"Files of {s.name}", href=files_href(host, s, root, folder))])
    blocks: list[Any] = [Table(columns=["In"], rows=[[up]])]
    blocks.append(Text(text=text or "(empty)", code=True))
    return PanelContent(blocks=blocks, subtitle=f"{where} on {host.name}"[:300])


# ---------------------------------------------------------------- access lists
def _user_fields(required: bool) -> list[InputField]:
    return [
        InputField(name="username", label="Username", required=required, max_length=64),
        InputField(
            name="password",
            label="Password",
            type=FieldType.SECRET,
            required=required,
            max_length=200,
            help="Kept on the host only, as a hash.",
        ),
    ]


def _sources_field(required: bool) -> InputField:
    return InputField(
        name="sources",
        label="Addresses",
        placeholder="192.0.2.0/24, 2001:db8::/32",
        required=required,
        max_length=5000,
        help="Addresses or ranges (CIDR), with commas between them.",
    )


def _satisfy_field(now: str) -> InputField:
    return InputField(
        name="satisfy", label="Match", type=FieldType.SELECT, choices=SATISFY, default=now
    )


def new_list(found: Found, host: Place) -> list[Any]:
    state = next((s for p, s in found if p == host), None)
    fields = [
        InputField(name="name", label="Name", required=True, max_length=64),
        _satisfy_field("any"),
        _sources_field(required=False),
        *_user_fields(required=False),
    ]
    button = Button(action="create_list", label="Add", primary=True, params={"host": host.id})
    return [Form(fields=fields, button=button), Text(text=seen(state), hint=True)]


def short(a: AccessFile) -> str:
    people = "1 user" if len(a.users) == 1 else f"{len(a.users)} users"
    places = ", ".join(a.spec.sources[:2]) + (" and more" if len(a.spec.sources) > 2 else "")
    word = " and" if a.spec.satisfy == "all" else ", or"
    return f"{places}{word} {people}" if places and a.users else places or people


def says(a: AccessFile) -> str:
    """The rule in words."""
    one = len(a.users) == 1
    people = f"signs in as {a.users[0]}" if one else f"signs in as one of {len(a.users)} users"
    alone = len(a.spec.sources) == 1
    places = a.spec.sources[0] if alone else f"one of {len(a.spec.sources)} addresses or ranges"
    if a.spec.satisfy == "all":
        return f"Lets in who comes from {places} and also {people}."
    if not a.users:
        return f"Lets in who comes from {places}, without a password. No one else."
    if not a.spec.sources:
        return f"Lets in who {people}, from anywhere."
    return (
        f"Lets in who comes from {places} without a password, and from anywhere else who {people}."
    )


def _docker(state: State, a: AccessFile) -> str:
    """The gateway of Docker, if this list lets it in by its address alone."""
    box = state.container
    if box is None or box.host_network or a.spec.satisfy == "all":
        return ""
    allowed = [ipaddress.ip_network(x) for x in a.spec.sources]
    return next((g for g in box.gateways if any(ipaddress.ip_address(g) in n for n in allowed)), "")


def access(host: Place, state: State, a: AccessFile) -> PanelContent:
    params = {"host": host.id, "list": a.spec.name}
    rows, keys = [], []
    for source in a.spec.sources:
        rows.append(["Address", source])
        keys.append(f"address {source}")
    for user in a.users:
        rows.append(["User", user])
        keys.append(f"user {user}")
    blocks: list[Any] = [Text(text=says(a)), Text(text=seen(state), hint=True)]
    if docker := _docker(state, a):
        blocks.insert(
            1,
            Text(
                text=f"{docker} is Docker itself, and this list allows it. Visitors over IPv6 or "
                "through a proxy on this host can all seem to come from there, and then get in "
                "without a password.",
                status=HealthStatus.WARNING,
            ),
        )
    if a.edited:
        blocks.append(
            Text(
                text="This list was changed by hand since Majakka wrote it. If you change it "
                "here, those changes are lost.",
                status=HealthStatus.WARNING,
            )
        )
    remove = Button(
        action="remove_rules",
        label="Remove",
        icon="delete",
        danger=True,
        confirm="Remove these from the list?",
        params=params,
    )
    blocks.append(
        Table(columns=["Type", "Who"], fixed=["Type"], rows=rows, keys=keys, select=[remove])
    )

    def form(title: str, action: str, label: str, fields: list[InputField]) -> Group:
        button = Button(action=action, label=label, params=params)
        return Group(title=title, blocks=[Form(fields=fields, button=button)])

    blocks += [
        form("Add addresses", "add_sources", "Add", [_sources_field(required=True)]),
        form("Add a user, or change a password", "set_user", "Save", _user_fields(required=True)),
        form("Match", "set_match", "Save", [_satisfy_field(a.spec.satisfy)]),
    ]
    blocks.append(_delete_component(state, ACCESS, a.spec.name, params))
    return PanelContent(blocks=blocks, subtitle=f"on {host.name}")
