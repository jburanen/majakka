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
    Cell,
    FieldType,
    Filters,
    InputField,
    Link,
    Links,
    PanelContent,
    Table,
    Text,
    drawer_href,
    utc_text,
)

from .components import ACCESS, KINDS
from .files import Entry
from .state import AccessFile, Certificate, Server, SiteFile, State, port_of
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
    return drawer_href("nginx", "access", {"host": host.id, "list": name})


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
                        drawer="add_site",
                        label="Add Site",
                        icon="add",
                        with_label=True,
                        primary=True,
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
            if c.lineage and s.certbot and not c.manual:
                params = {"host": h.id, "name": c.lineage}
                renew = Button(action="renew", label="Renew if due", icon="refresh", params=params)
            rows.append(
                [
                    Cell(text=c.lineage or c.path.rsplit("/", 1)[1], tooltip=c.path),
                    Links(links=[Link(text=n) for n in c.names], shown=2),
                    h.name,
                    _until(c, now),
                    "By you, with a DNS record" if c.manual else "By certbot" if c.lineage else "-",
                    Links(links=[Link(text=x.name, href=site_href(h, x)) for x in used], shown=2),
                    renew,
                ]
            )
    return PanelContent(
        blocks=[
            Table(
                columns=["Name", "Domains", "Host", "Expires in", "Renewed", "Used by", ""],
                fixed=["Expires in"],
                rows=rows,
                search=True,
                empty="No certificates found.",
            )
        ]
    )


# ---------------------------------------------------------------- a site
def https(host: Place, state: State, path: str, found: list[tuple[str, str, str]]) -> PanelContent:
    """``found``: for each server its title, the file of its certificate now, and why there can be
    no new one."""
    now = datetime.now(UTC)
    rows: list[list[Any]] = []
    for n, (title, certificate, blocked) in enumerate(found):
        cert = _expiry(state, certificate)
        until: Any = _until(cert, now) if cert else "Yes" if certificate else "-"
        manual = bool(cert and cert.manual)
        about = blocked or (
            "It needs a new DNS record each time, so it is not renewed by itself." if manual else ""
        )
        params = {"host": host.id, "path": path, "at": str(n), "how": "dns" if manual else "http"}
        get = Button(
            action="certificate_page",
            label="Get it again" if cert and cert.lineage else "Get a certificate",
            outline=True,
            disabled=bool(blocked),
            params=params,
        )
        rows.append([title, until, about or None, get])
    blocks: list[Any] = []
    if state.certbot and not state.renews:
        text = "certbot does not renew certificates by itself on this host: its timer is off."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    blocks.append(
        Table(columns=["Server", "Valid for", "", ""], fixed=["Server", "Valid for"], rows=rows)
    )
    return PanelContent(blocks=blocks)


# ---------------------------------------------------------------- components
def component_href(host: Place, kind: str, name: str) -> str:
    return drawer_href("nginx", "component", {"host": host.id, "kind": kind, "component": name})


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
                tools=[Button(drawer="add_component", label="Add a component", icon="add")],
            )
        ]
    )


# ---------------------------------------------------------------- files
def _size(size: int) -> str:
    return f"{max(1, round(size / 1000)) if size else 0} KB"


def files(
    host: Place,
    s: SiteFile,
    root: str,
    folder: str,
    entries: list[Entry] | None,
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
            tools=[
                Button(
                    drawer="upload",
                    label="Upload",
                    icon="add",
                    with_label=True,
                    primary=True,
                    params=params,
                ),
                Button(
                    drawer="new_folder",
                    label="New Folder",
                    icon="add",
                    with_label=True,
                    params=params,
                ),
            ],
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
    return PanelContent(blocks=blocks, subtitle=subtitle)


def file(host: Place, s: SiteFile, root: str, folder: str, name: str, text: str) -> PanelContent:
    where = f"{root}/{folder}/{name}" if folder else f"{root}/{name}"
    up = Links(links=[Link(text=f"Files of {s.name}", href=files_href(host, s, root, folder))])
    blocks: list[Any] = [Table(columns=["In"], rows=[[up]])]
    blocks.append(Text(text=text or "(empty)", code=True))
    return PanelContent(blocks=blocks, subtitle=f"{where} on {host.name}"[:300])


# ---------------------------------------------------------------- access lists
def user_fields(required: bool) -> list[InputField]:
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


def sources_field(required: bool) -> InputField:
    return InputField(
        name="sources",
        label="Addresses",
        placeholder="192.0.2.0/24, 2001:db8::/32",
        required=required,
        max_length=5000,
        help="Addresses or ranges (CIDR), with commas between them.",
    )


def satisfy_field(now: str) -> InputField:
    return InputField(
        name="satisfy", label="Match", type=FieldType.SELECT, choices=SATISFY, default=now
    )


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


def docker_warning(state: State, a: AccessFile) -> str:
    if docker := _docker(state, a):
        return (
            f"{docker} is Docker itself, and this list allows it. Visitors over IPv6 or through a "
            "proxy on this host can all seem to come from there, and then get in without a "
            "password."
        )
    return ""
