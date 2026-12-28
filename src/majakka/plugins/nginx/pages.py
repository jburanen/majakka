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

from .files import Entry
from .state import AccessFile, Certificate, Server, SiteFile, State
from .state import Found as Everything

HOME = "/plugins/nginx"
SOON = timedelta(days=21)  # certbot renews 30 days before the end, so it did not work by then
KINDS = {"static": "Files on this host", "proxy": "Another server (reverse proxy)"}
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


def port_of(listen: str) -> str:
    first = listen.split()[0] if listen.split() else "80"
    last = first.rsplit(":", 1)[-1]
    return last if last.isdecimal() else "80"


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
                info=(
                    site.problem
                    or ("Changed by hand since Majakka wrote it." if site.edited else "")
                )[:200],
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


def access_lists(found: Found) -> PanelContent:
    rows: list[list[Any]] = []
    for h, s in found:
        for a in s.access:
            used = [Link(text=x.name, href=site_href(h, x)) for x in s.uses(a.spec.name)]
            rows.append(
                [
                    Cell(text=a.spec.name, href=list_href(h, a.spec.name)),
                    h.name,
                    "Any" if a.spec.satisfy == "any" else "All",
                    Links(links=[Link(text=x) for x in a.spec.sources], shown=3),
                    Links(links=[Link(text=x) for x in a.users], shown=3),
                    Links(links=used, shown=3),
                ]
            )
    return PanelContent(
        blocks=[
            Table(
                columns=["Name", "Host", "Match", "Addresses", "Users", "Used by"],
                fixed=["Match"],
                rows=rows,
                search=True,
                empty="No access lists yet.",
                tools=[Button(action="new_list", label="Add an access list", icon="add")],
            )
        ]
    )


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


def _site_fields(state: State, site: SiteFile | None) -> list[InputField]:
    spec = site.spec if site else None
    static, proxy = {"kind": "static"}, {"kind": "proxy"}
    lists = {"": NO_LIST} | {a.spec.name: a.spec.name for a in state.access}
    certs = {"": NO_CERTIFICATE} | {c.lineage: c.lineage for c in state.certificates if c.lineage}

    def known(value: str, choices: dict[str, str]) -> str:
        return value if value in choices else ""

    fields = [
        InputField(
            name="kind",
            label="Visitors get",
            type=FieldType.SELECT,
            choices=KINDS,
            default=spec.kind if spec else "static",
        ),
        InputField(
            name="domains",
            label="Domains",
            required=True,
            placeholder="www.example.com, example.com",
            max_length=5000,
            default=", ".join(spec.domains) if spec else None,
        ),
        InputField(
            name="root",
            label="Folder",
            when=static,
            placeholder=f"{state.www}/ and the name" if state.www else "",
            help=_folder_help(state),
            max_length=250,
            default=spec.root if spec else None,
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
            default=spec.upstream if spec else None,
        ),
        InputField(
            name="access",
            label="Who gets in",
            type=FieldType.SELECT,
            choices=lists,
            default=known(spec.access, lists) if spec else "",
        ),
        InputField(
            name="certificate",
            label="Certificate for HTTPS",
            type=FieldType.SELECT,
            choices=certs,
            default=known(spec.certificate, certs) if spec else "",
        ),
        InputField(
            name="listing",
            label="List the files of folders without an index.html",
            type=FieldType.BOOL,
            when=static,
            default=spec.listing if spec else False,
        ),
        InputField(
            name="fallback",
            label="Unknown addresses get index.html (single-page app)",
            type=FieldType.BOOL,
            when=static,
            default=spec.fallback if spec else False,
        ),
        InputField(
            name="websockets",
            label="WebSockets",
            type=FieldType.BOOL,
            when=proxy,
            default=spec.websockets if spec else True,
        ),
        InputField(
            name="pass_login",
            label="Send sign-ins on to the server",
            type=FieldType.BOOL,
            when=proxy,
            help="Turn it off if the server is confused by the passwords of an access list.",
            default=spec.pass_login if spec else True,
        ),
        InputField(
            name="port",
            label="HTTP port",
            type=FieldType.NUMBER,
            min=1,
            max=65535,
            default=spec.port if spec else 80,
        ),
        InputField(
            name="https_port",
            label="HTTPS port",
            type=FieldType.NUMBER,
            min=1,
            max=65535,
            default=spec.https_port if spec else 443,
        ),
        InputField(
            name="max_body",
            label="Largest request (MB)",
            type=FieldType.NUMBER,
            min=0,
            max=100_000,
            help="0 for no limit.",
            default=spec.max_body if spec else 1,
        ),
        InputField(
            name="redirect",
            label="Send HTTP on to HTTPS, with a certificate",
            type=FieldType.BOOL,
            default=spec.redirect if spec else True,
        ),
    ]
    if site is None:
        name = InputField(name="name", label="Name", required=True, max_length=64)
        fields.insert(0, name)
    # The checkboxes last: those are next to the button.
    return sorted(fields, key=lambda f: f.type is FieldType.BOOL)


def new_site(found: Found, host: Place | None, state: State | None) -> PanelContent:
    if not found:
        return message("Nothing to add a site to: no host with nginx was read yet.")
    blocks: list[Any] = [_choose_host(found, host)]
    if host and state:
        button = Button(action="save", label="Add", primary=True, params={"host": host.id})
        blocks.append(Form(fields=_site_fields(state, None), button=button))
        blocks.append(
            Text(
                text="Get a certificate from Let's Encrypt on the page of the site, once it is "
                "there. You upload the files of the site after this.",
                hint=True,
            )
        )
    return PanelContent(blocks=blocks)


def site(host: Place, state: State, s: SiteFile) -> PanelContent:
    params = {"host": host.id, "path": s.path}
    blocks: list[Any] = []
    if s.problem:
        blocks.append(Text(text=s.problem, status=HealthStatus.WARNING))
    if s.only_inside:
        blocks.append(
            Text(
                text="This file is only in the container, so Majakka does not change it: it would "
                "be lost with the container. Add a volume for the folder it is in.",
                status=HealthStatus.WARNING,
            )
        )
    elif state.container and not s.roots and any(x.root for x in s.servers):
        blocks.append(
            Text(
                text="The files of this site are only in the container, so they cannot be managed "
                "here.",
                hint=True,
            )
        )
    if s.edited:
        blocks.append(
            Text(
                text="This file was changed by hand since Majakka wrote it. If you save here, "
                "those changes are lost.",
                status=HealthStatus.WARNING,
            )
        )
    if s.spec:
        button = Button(action="save", label="Save", primary=True, params=params)
        blocks.append(Form(fields=_site_fields(state, s), button=button))
    elif not s.problem and not s.only_inside:
        blocks.append(
            Text(
                text="Majakka did not make this site, so it only changes who gets in, whether it "
                "is on, and its files. The rest of its configuration stays as it is.",
                hint=True,
            )
        )
        lists = {"": NO_LIST} | {a.spec.name: a.spec.name for a in state.access}
        now = s.access[0] if s.access and s.access[0] in lists else ""
        field = InputField(
            name="access",
            label="Access list",
            type=FieldType.SELECT,
            choices=lists,
            default=now,
        )
        save = Button(action="attach", label="Save", primary=True, params=params)
        group: list[Any] = [Form(fields=[field], button=save)]
        if s.own_rules:
            group.insert(
                0,
                Text(
                    text="Some locations in this file have access rules of their own. Those count "
                    "there in place of the list.",
                    status=HealthStatus.WARNING,
                ),
            )
        blocks.append(Group(title="Who gets in", hint=seen(state), blocks=group))
    buttons = []
    if s.roots:
        buttons.append(Button(action="files", label="Files", params=params, outline=True))
    if s.spec:
        buttons.append(Button(action="delete", label="Delete", danger=True, params=params))
    if buttons:
        blocks.append(Buttons(items=buttons))
    return PanelContent(blocks=blocks, subtitle=f"{s.path} on {host.name}")


def https(host: Place, state: State, s: SiteFile, blocked: str) -> PanelContent:
    now = datetime.now(UTC)
    blocks: list[Any] = []
    for cert in state.certificates:
        if any(v.certificate == cert.path for v in s.servers) and cert.expires:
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
    params = {"host": host.id, "path": s.path}
    test = Button(action="certificate", label="Test", params=params | {"dry_run": "true"})
    get = Button(action="certificate", label="Get a certificate", primary=True, params=params)
    blocks.append(
        Buttons(
            items=[get, test],
            hint="From Let's Encrypt, for all domains of the site. They must lead to this host on "
            "port 80 from the internet. HTTPS is then turned on.",
        )
    )
    return PanelContent(blocks=blocks)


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
            link = files_href(host, s, root, inside) if e.folder else None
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


def new_list(found: Found, host: Place | None) -> PanelContent:
    if not found:
        return message("Nothing to add a list to: no host with nginx was read yet.")
    blocks: list[Any] = [_choose_host(found, host)]
    if host:
        blocks.append(
            Form(
                fields=[
                    InputField(name="name", label="Name", required=True, max_length=64),
                    _satisfy_field("any"),
                    _sources_field(required=False),
                    *_user_fields(required=False),
                ],
                button=Button(
                    action="create_list", label="Add", primary=True, params={"host": host.id}
                ),
            )
        )
        state = next((s for p, s in found if p == host), None)
        blocks.append(Text(text=seen(state), hint=True))
    return PanelContent(blocks=blocks)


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
    used = state.uses(a.spec.name)
    delete = Button(
        action="delete_list",
        label="Delete the list",
        danger=True,
        disabled=bool(used),
        confirm=f"Delete the access list {a.spec.name}?",
        params=params,
    )
    hint = f"Used by {', '.join(x.name for x in used)}." if used else "No site uses it."
    blocks.append(Buttons(items=[delete], hint=hint))
    return PanelContent(blocks=blocks, subtitle=f"on {host.name}")
