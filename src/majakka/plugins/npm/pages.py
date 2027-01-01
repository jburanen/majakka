"""What the panels and drawers of the Nginx Proxy Manager plugin show."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Button,
    Cell,
    Chart,
    ChartColor,
    DrawerContent,
    DrawerGroup,
    FieldType,
    Fields,
    Filters,
    InputField,
    Link,
    Links,
    PanelContent,
    Rows,
    Series,
    Table,
    Text,
    chosen_keys,
)

from . import editing
from .state import AccessList, Certificate, HostState, ProxyHost

HOME = "/plugins/npm"
NO_DATA = "Nothing was read yet. Use the refresh button next to the title."
# The rings: their panels, and in view the part of each that is chosen.
STATUS, SSL, CERT_STATUS = "status", "ssl", "cert_status"
MORE = "⋮"  # opens what can be done with the thing in the row
KEY_TYPES = {"ecdsa": "ECDSA", "rsa": "RSA"}
LOG_LINES = {"100": "100 lines", "200": "200 lines", "500": "500 lines", "1000": "1000 lines"}
CHANNELS = {"access": "Access log", "error": "Error log"}

_Part = tuple[str, str, ChartColor]  # of a ring: its key, what it is called, and its colour
_HEALTH: dict[str, tuple[str, HealthStatus, ChartColor]] = {
    "ok": ("Valid", HealthStatus.OK, "green"),
    "soon": ("Expires soon", HealthStatus.WARNING, "orange"),
    "ended": ("Expired", HealthStatus.CRITICAL, "red"),
    "unknown": ("Not known", HealthStatus.UNKNOWN, "grey"),
}
_WEB_NAME = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*", re.ASCII | re.IGNORECASE)

USERS = Rows(
    name="users",
    columns=[
        InputField(name="username", label="Username", placeholder="Username", max_length=200),
        InputField(
            name="password",
            label="Password",
            placeholder="Password",
            type=FieldType.SECRET,
            max_length=200,
        ),
    ],
    add="Add user",
)
RULES = Rows(
    name="rules",
    columns=[
        InputField(name="rule", label="Rule", placeholder="allow 192.0.2.0/24", max_length=100)
    ],
    add="Add rule",
)
LOCATIONS = Rows(
    name="locations",
    columns=[
        InputField(name="path", label="Path", placeholder="/api", max_length=500),
        InputField(
            name="to", label="Forward to", placeholder="http://192.0.2.10:8080", max_length=500
        ),
    ],
    add="Add location",
)
CREDENTIALS = Rows(
    name="credentials",
    columns=[
        InputField(
            name="line",
            label="Line",
            placeholder="dns_cloudflare_api_token=CHANGEME",
            type=FieldType.SECRET,
            max_length=2000,
        )
    ],
    add="Add line",
)


@dataclass(frozen=True, slots=True)
class Seen:
    """A host, and what was last read from it."""

    host: Host
    state: HostState

    def certificate(self, id: int) -> Certificate | None:
        return next((c for c in self.state.certificates if c.id == id), None)

    def access_list(self, id: int) -> AccessList | None:
        return next((a for a in self.state.access_lists if a.id == id), None)

    def with_certificate(self, id: int) -> list[ProxyHost]:
        return [p for p in self.state.proxy_hosts if p.certificate_id == id]

    def with_list(self, id: int) -> list[ProxyHost]:
        return [p for p in self.state.proxy_hosts if p.access_list_id == id]


def key_of(seen: Seen, p: ProxyHost) -> str:
    """Of a row. Questions about selected rows show it too."""
    text = f"{p.primary_domain} ({p.id}) on {seen.host.name}"
    return "".join(c if c.isprintable() else "?" for c in text)


def proxies(all_: Sequence[Seen]) -> Iterator[tuple[Seen, ProxyHost]]:
    found = [(s, p) for s in all_ for p in s.state.proxy_hosts]
    yield from sorted(found, key=lambda x: (x[1].primary_domain.lower(), x[0].host.name))


def names(found: Sequence[ProxyHost]) -> str:
    more = f" and {len(found) - 5} more" if len(found) > 5 else ""
    return ", ".join(p.primary_domain for p in found[:5]) + more


# ------------------------------------------------------------------ every panel
def read_again(all_: Sequence[Seen]) -> Button:
    last = min((s.state.read_at for s in all_), default=None)
    return Button(action="check", label="Read again", icon="refresh", last=last)


def beside_title(refresh: Button) -> Table:
    """The refresh button of a panel without a table. Core puts that of a table beside the title of
    the panel, so this is a table with nothing else."""
    return Table(columns=["Refresh"], rows=[], tools=[refresh], empty="")


def message(
    text: str, all_: Sequence[Seen] = (), status: HealthStatus | None = None
) -> PanelContent:
    blocks: list[Any] = [Text(text=text, status=status), beside_title(read_again(all_))]
    return PanelContent(blocks=blocks)


def _more(drawer: str, seen: Seen, id: int) -> Button:
    return Button(drawer=drawer, label=MORE, params={"host": seen.host.id, "item": str(id)})


def _add(drawer: str, label: str, all_: Sequence[Seen]) -> list[Button]:
    """One for each Nginx Proxy Manager: they have certificates and lists of their own."""
    return [
        Button(
            drawer=drawer,
            label=f"{label} on {s.host.name}" if len(all_) > 1 else label,
            icon="add",
            with_label=True,
            primary=True,
            params={"host": s.host.id},
        )
        for s in all_
    ]


# ------------------------------------------------------------------ rings
def _status_part(seen: Seen, p: ProxyHost) -> _Part:
    if not p.is_enabled:
        return "disabled", "Disabled", "grey"
    return ("offline", "Offline", "red") if p.problem else ("online", "Online", "green")


def _ssl_part(seen: Seen, p: ProxyHost) -> _Part:
    if not p.has_ssl:
        return "none", "HTTP only", "grey"
    c = seen.certificate(p.certificate_id)
    if c and not c.is_letsencrypt:
        return "own", "Custom", "blue"
    return "le", "Let's Encrypt", "green"


_PART_OF: dict[str, Callable[[Seen, ProxyHost], _Part]] = {STATUS: _status_part, SSL: _ssl_part}


def _left(
    all_: Sequence[Seen], view: Mapping[str, str], skip: str = ""
) -> list[tuple[Seen, ProxyHost]]:
    """The proxy hosts that are chosen in the rings, but not by ``skip``, a ring itself: it still
    shows all of its parts to choose from."""
    left = list(proxies(all_))
    for by, part_of in _PART_OF.items():
        keys = {part_of(s, p)[0] for s, p in proxies(all_)}
        chosen = None if by == skip else chosen_keys(view.get(by, ""), keys)
        if chosen is not None:
            left = [(s, p) for s, p in left if part_of(s, p)[0] in chosen]
    return left


def _ring(by: str, unit: str, parts: Sequence[_Part]) -> Chart:
    counts = Counter(parts)
    found = sorted(counts, key=lambda x: (-counts[x], x[1]))
    return Chart(
        kind="ring",
        title="",
        unit=unit,
        labels=[label for _, label, _ in found],
        keys=[key for key, _, _ in found],
        colors=[color for _, _, color in found],
        filter=by,
        series=[Series(name=unit.capitalize(), values=[counts[x] for x in found])],
    )


def proxy_ring(
    all_: Sequence[Seen], by: str, view: Mapping[str, str], errors: Sequence[str] = ()
) -> PanelContent:
    parts = [_PART_OF[by](s, p) for s, p in _left(all_, view, skip=by)]
    blocks: list[Any] = [
        _ring(by, "proxy hosts", parts) if parts else Text(text="No proxy hosts to show.")
    ]
    blocks += [Text(text=e, status=HealthStatus.CRITICAL) for e in errors]
    return PanelContent(blocks=[*blocks, beside_title(read_again(all_))])


def certificate_ring(all_: Sequence[Seen]) -> PanelContent:
    now = datetime.now(UTC)
    healths = [c.health(now) for s in all_ for c in s.state.certificates]
    if not healths:
        return message("No certificates to show.", all_)
    parts: list[_Part] = [(h, _HEALTH[h][0], _HEALTH[h][2]) for h in healths]
    return PanelContent(
        blocks=[_ring(CERT_STATUS, "certificates", parts), beside_title(read_again(all_))]
    )


# ------------------------------------------------------------------ tables
def _source(p: ProxyHost) -> Links:
    """Its domains, each with a button that opens it while it is on."""
    scheme = "https" if p.has_ssl else "http"

    def link(name: str) -> Link:
        there = p.is_enabled and _WEB_NAME.fullmatch(name)
        return Link(text=name, open=f"{scheme}://{name}" if there else None)

    return Links(links=[link(d) for d in p.domain_names if d], shown=1, fit=True)


def _status(seen: Seen, p: ProxyHost) -> Cell:
    _, text, _ = _status_part(seen, p)
    look = {"Online": HealthStatus.OK, "Offline": HealthStatus.CRITICAL}
    return Cell(
        text=text,
        status=look.get(text, HealthStatus.UNKNOWN),
        info=p.problem[:200] if p.is_enabled else "",
    )


def proxy_hosts(all_: Sequence[Seen], view: Mapping[str, str]) -> PanelContent:
    rows, keys = [], []
    for s, p in _left(all_, view):
        c = s.certificate(p.certificate_id)
        access = s.access_list(p.access_list_id)
        if p.access_list_id:
            who = Cell(text=access.name if access else f"List {p.access_list_id}")
        else:
            who = Cell(text="Public", mark="globe")
        rows.append(
            [
                _source(p),
                p.forward_target,
                Cell(text=_ssl_part(s, p)[1], tooltip=c.name if c else ""),
                who,
                _status(s, p),
                *([s.host.name] if len(all_) > 1 else []),
                _more("proxy_host", s, p.id),
            ]
        )
        keys.append(key_of(s, p))
    where = ["On"] if len(all_) > 1 else []
    return PanelContent(
        blocks=[
            Table(
                columns=["Source", "Destination", "SSL", "Access", "Status", *where, ""],
                fixed=["SSL", "Access", "Status", *where],
                rows=rows,
                keys=keys,
                search=True,
                page_size=50,
                tools=[*_add("add_proxy_host", "Add Proxy Host", all_), read_again(all_)],
                select=[
                    Button(
                        action="enable",
                        label="Enable",
                        icon="run",
                        confirm="Enable the selected proxy hosts?",
                    ),
                    Button(
                        action="disable",
                        label="Disable",
                        icon="stop",
                        confirm="Disable the selected proxy hosts?",
                    ),
                    Button(
                        action="delete",
                        label="Delete",
                        icon="delete",
                        danger=True,
                        confirm="Delete the selected proxy hosts?",
                    ),
                ],
                empty="No proxy hosts to show.",
            )
        ]
    )


def certificates(all_: Sequence[Seen], view: Mapping[str, str]) -> PanelContent:
    now = datetime.now(UTC)
    found = [(s, c) for s in all_ for c in s.state.certificates]
    chosen = chosen_keys(view.get(CERT_STATUS, ""), {c.health(now) for _, c in found})
    rows = []
    for s, c in sorted(found, key=lambda x: (x[1].name.lower(), x[1].id)):
        health = c.health(now)
        if chosen is not None and health not in chosen:
            continue
        text, status, _ = _HEALTH[health]
        used = len(s.with_certificate(c.id))
        rows.append(
            [
                Cell(text=c.name, tooltip=", ".join(c.domain_names)[:1000]),
                "Let's Encrypt" if c.is_letsencrypt else "Custom",
                c.expires,
                Cell(
                    text=text,
                    status=status,
                    hint=f"{used} proxy host{'' if used == 1 else 's'}" if used else "",
                ),
                *([s.host.name] if len(all_) > 1 else []),
                _more("certificate", s, c.id),
            ]
        )
    where = ["On"] if len(all_) > 1 else []
    upload = [
        b.model_copy(update={"icon": "key", "primary": False, "with_label": False})
        for b in _add("upload_certificate", "Upload a certificate", all_)
    ]
    add = _add("add_certificate", "Add Certificate", all_)
    return PanelContent(
        blocks=[
            Table(
                columns=["Name", "Provider", "Expires", "Status", *where, ""],
                fixed=["Provider", "Expires", "Status", *where],
                rows=rows,
                search=True,
                page_size=50,
                tools=[*add, *upload, read_again(all_)],
                empty="No certificates to show.",
            )
        ]
    )


def access_lists(all_: Sequence[Seen]) -> PanelContent:
    found = [(s, a) for s in all_ for a in s.state.access_lists]
    where = ["On"] if len(all_) > 1 else []
    rows = [
        [
            a.name,
            f"{a.users} user{'' if a.users == 1 else 's'}",
            f"{a.rules} rule{'' if a.rules == 1 else 's'}",
            "Any" if a.satisfy_any else "All",
            len(s.with_list(a.id)),
            *([s.host.name] if len(all_) > 1 else []),
            _more("access_list", s, a.id),
        ]
        for s, a in sorted(found, key=lambda x: (x[1].name.lower(), x[1].id))
    ]
    titles = ["Authorization", "Access", "Satisfy", "Proxy hosts"]
    return PanelContent(
        blocks=[
            Table(
                columns=["Name", *titles, *where, ""],
                fixed=[*titles, *where],
                rows=rows,
                search=True,
                page_size=50,
                tools=[*_add("add_access_list", "Add Access List", all_), read_again(all_)],
                empty="No access lists to show.",
            )
        ]
    )


# ------------------------------------------------------------------ logs
def logs_href(seen: Seen, p: ProxyHost) -> str:
    about = {"host": seen.host.id, "item": str(p.id), "name": p.primary_domain}
    return f"{HOME}/pages/logs?{urlencode(about)}"


def logs_view(view: Mapping[str, str]) -> dict[str, str]:
    channel, lines = view.get("channel", ""), view.get("lines", "")
    return {
        **{k: view.get(k, "") for k in ("host", "item", "name")},
        "channel": channel if channel in CHANNELS else "access",
        "lines": lines if lines in LOG_LINES else "200",
        "find": view.get("find", "").strip()[:200],
    }


def logs(view: Mapping[str, str], lines: Sequence[str] | str) -> PanelContent:
    """``lines``: of the log, or why there are none."""
    now = logs_view(view)
    fields = [
        InputField(
            name="channel",
            label="Log",
            type=FieldType.SELECT,
            choices=CHANNELS,
            default=now["channel"],
        ),
        InputField(
            name="lines",
            label="Show the last",
            type=FieldType.SELECT,
            choices=LOG_LINES,
            default=now["lines"],
        ),
        InputField(name="find", label="Only lines with", default=now["find"], max_length=200),
    ]
    if isinstance(lines, str):
        text = Text(text=lines, status=HealthStatus.WARNING)
    elif lines:
        text = Text(text="\n".join(lines), code=True)
    else:
        text = Text(text="There is nothing in this log." if not now["find"] else "Nothing matches.")
    again = Button(
        action="logs", label="Read again", icon="refresh", last=datetime.now(UTC), params=now
    )
    return PanelContent(blocks=[Filters(fields=fields), text, beside_title(again)])


# ------------------------------------------------------------------ drawers
def _bool(name: str, label: str, on: Any, help: str = "") -> InputField:
    return InputField(name=name, label=label, type=FieldType.BOOL, default=bool(on), help=help)


def _choose_certificate(seen: Seen, now: int) -> dict[str, str]:
    found = {"0": "None: HTTP only", editing.NEW: "Request a new one from Let's Encrypt"}
    for c in sorted(seen.state.certificates, key=lambda c: c.name.lower()):
        until = f", until {c.expires:%Y-%m-%d}" if c.expires else ""
        found[str(c.id)] = f"{c.name}{until}"
    if now and str(now) not in found:
        found[str(now)] = f"Certificate {now}"
    return found


def _choose_list(seen: Seen, now: int) -> dict[str, str]:
    found = {"0": "Public: everyone gets in"}
    for a in sorted(seen.state.access_lists, key=lambda a: a.name.lower()):
        found[str(a.id)] = a.name
    if now and str(now) not in found:
        found[str(now)] = f"Access list {now}"
    return found


_NEW_HOST = {
    "forward_scheme": "http",
    "forward_port": 80,
    "allow_websocket_upgrade": True,
    "block_exploits": True,
    "ssl_forced": True,
    "http2_support": True,
}


def proxy_host(seen: Seen, item: Mapping[str, Any] | None) -> DrawerContent:
    """To edit ``item``, as the API has it now, or to add one."""
    now = item or _NEW_HOST
    certificate = int(now.get("certificate_id") or 0)
    access = int(now.get("access_list_id") or 0)
    config = str(now.get("advanced_config") or "")
    to = Fields(
        fields=[
            InputField(
                name="domains",
                label="Domains",
                required=True,
                lines=3,
                max_length=20_000,
                placeholder="www.example.com",
                default="\n".join(now.get("domain_names") or []),
                help="One on each line.",
            ),
            InputField(
                name="forward_scheme",
                label="Scheme",
                type=FieldType.SELECT,
                choices={"http": "http", "https": "https"},
                default="https" if now.get("forward_scheme") == "https" else "http",
            ),
            InputField(
                name="forward_host",
                label="Forward to: name or address",
                required=True,
                max_length=255,
                placeholder="192.0.2.10",
                default=str(now.get("forward_host") or ""),
            ),
            InputField(
                name="forward_port",
                label="Port",
                type=FieldType.NUMBER,
                required=True,
                min=1,
                max=65535,
                default=int(now.get("forward_port") or 80),
            ),
        ]
    )
    options = Fields(
        fields=[
            InputField(
                name="access_list",
                label="Access list",
                type=FieldType.SELECT,
                choices=_choose_list(seen, access),
                default=str(access),
            ),
            *(_bool(k, label, now.get(k)) for k, label in editing.SWITCHES.items()),
        ]
    )
    secure = Fields(
        fields=[
            InputField(
                name="certificate",
                label="Certificate",
                type=FieldType.SELECT,
                choices=_choose_certificate(seen, certificate),
                default=str(certificate),
                help="For a new one, the domains have to reach this Nginx Proxy Manager from the "
                "internet on port 80.",
            ),
            *(_bool(k, label, now.get(k)) for k, label in editing.SSL_SWITCHES.items()),
        ]
    )
    if len(config) > editing.MAX_CONFIG:
        own: Any = Text(text="It is too long to change here. It stays as it is.", hint=True)
    else:
        own = Fields(
            fields=[
                InputField(
                    name="advanced_config",
                    label="Configuration",
                    lines=8,
                    max_length=editing.MAX_CONFIG,
                    default=config,
                )
            ]
        )
    places = LOCATIONS.model_copy(update={"rows": editing.location_rows(now)})
    content = DrawerContent(
        columns=[
            [
                DrawerGroup(title="Proxy", parts=[to]),
                DrawerGroup(title="Options", parts=[options]),
            ],
            [
                DrawerGroup(title="SSL", parts=[secure]),
                DrawerGroup(
                    title="Custom locations",
                    hint="Paths that go somewhere else.",
                    collapsible=True,
                    open=bool(places.rows),
                    parts=[places],
                ),
                DrawerGroup(
                    title="Custom nginx configuration",
                    collapsible=True,
                    open=bool(config),
                    parts=[own],
                ),
            ],
        ],
        subtitle=seen.host.name,
        save=Button(action="save_host", label="Add", params={"host": seen.host.id}),
    )
    if item is None:
        return content
    about = {"host": seen.host.id, "item": str(item["id"])}
    name = str((item.get("domain_names") or [f"host-{item['id']}"])[0])
    on = bool(item.get("enabled"))
    params = {**about, "seen": str(item.get("modified_on") or "")}
    return content.model_copy(
        update={
            "name": name[:300],
            "save": Button(action="save_host", label="Save", params=params),
            "more": [
                Button(action="logs", label="Logs", icon="search", params=params),
                Button(
                    action="disable" if on else "enable",
                    label="Disable" if on else "Enable",
                    icon="stop" if on else "run",
                    params=params,
                ),
            ],
            "delete": Button(
                action="delete",
                label="Delete",
                danger=True,
                confirm=f"Delete the proxy host {name}?",
                params=about,
            ),
        }
    )


def access_list(seen: Seen, item: Mapping[str, Any] | None) -> DrawerContent:
    now = item or {}
    about = Fields(
        fields=[
            InputField(
                name="name",
                label="Name",
                required=True,
                max_length=200,
                default=str(now.get("name") or ""),
            ),
            InputField(
                name="satisfy",
                label="Satisfy",
                type=FieldType.SELECT,
                choices={"all": "All: a user and an address", "any": "Any: a user or an address"},
                default="any" if now.get("satisfy_any") else "all",
            ),
            _bool(
                "pass_auth",
                "Pass the sign-in on",
                now.get("pass_auth"),
                "The server behind the proxy host gets the username and password too.",
            ),
        ]
    )
    content = DrawerContent(
        columns=[
            [
                DrawerGroup(title="Access list", parts=[about]),
                DrawerGroup(
                    title="Authorization",
                    hint="Who can sign in, with a username and password.",
                    parts=[USERS.model_copy(update={"rows": editing.user_rows(now)})],
                ),
                DrawerGroup(
                    title="Access",
                    hint="Addresses, in this order: the first that fits decides. If there are any, "
                    "everyone else is denied.",
                    parts=[RULES.model_copy(update={"rows": editing.rule_rows(now)})],
                ),
            ]
        ],
        subtitle=seen.host.name,
        save=Button(action="save_access", label="Add", params={"host": seen.host.id}),
    )
    if item is None:
        return content
    params = {"host": seen.host.id, "item": str(item["id"])}
    used = seen.with_list(int(item["id"]))
    warning = f" Everyone then gets in to {names(used)}." if used else ""
    return content.model_copy(
        update={
            "name": str(item.get("name") or "")[:300],
            "save": Button(
                action="save_access",
                label="Save",
                params={**params, "seen": str(item.get("modified_on") or "")},
            ),
            "delete": Button(
                action="delete_access",
                label="Delete",
                danger=True,
                confirm=f"Delete the access list {item.get('name')}?{warning}",
                params=params,
            ),
        }
    )


def certificate(seen: Seen, c: Certificate) -> DrawerContent:
    used = seen.with_certificate(c.id)
    facts = [
        Text(label="Domains", text=", ".join(c.domain_names) or "Not known"),
        Text(label="Provider", text="Let's Encrypt" if c.is_letsencrypt else "Custom"),
        Text(label="Expires", text=f"{c.expires:%Y-%m-%d}" if c.expires else "Not known"),
        Text(label="Proxy hosts", text=names(used) or "None"),
    ]
    groups = [DrawerGroup(title="Certificate", parts=[*facts])]
    params = {"host": seen.host.id, "item": str(c.id)}
    save, more = None, []
    if c.is_letsencrypt:
        more = [
            Button(action="renew", label="Renew", icon="refresh", params=params),
            Button(
                action="download",
                label="Download",
                icon="download",
                params=params,
                confirm="Download this certificate? The private key is in the file too: keep it "
                "safe.",
            ),
        ]
    else:
        groups.append(
            DrawerGroup(
                title="Replace it",
                hint="Nginx Proxy Manager only renews and downloads those of Let's Encrypt.",
                parts=[Fields(fields=[_files()])],
            )
        )
        save = Button(action="upload_cert", label="Replace", params=params)
    lost = f" These then have no HTTPS: {names(used)}." if used else ""
    return DrawerContent(
        columns=[groups],
        name=c.name[:300],
        subtitle=seen.host.name,
        save=save,
        more=more,
        delete=Button(
            action="delete_cert",
            label="Delete",
            danger=True,
            confirm=f"Delete the certificate {c.name}?{lost} Majakka does not know if redirection "
            "hosts, 404 hosts or streams use it.",
            params=params,
        ),
    )


def _files() -> InputField:
    return InputField(
        name="files",
        label="Files",
        type=FieldType.FILES,
        required=True,
        help="The certificate, its private key and, if there are any, the certificates that signed "
        "it, as PEM files.",
    )


def upload_certificate(seen: Seen) -> DrawerContent:
    name = InputField(name="name", label="Name", required=True, max_length=100)
    return DrawerContent(
        columns=[[DrawerGroup(title="Certificate", parts=[Fields(fields=[name, _files()])])]],
        subtitle=seen.host.name,
        save=Button(action="upload_cert", label="Upload", params={"host": seen.host.id}),
    )


def add_certificate(seen: Seen, providers: Mapping[str, str]) -> DrawerContent:
    about = Fields(
        fields=[
            InputField(
                name="domains",
                label="Domains",
                required=True,
                lines=3,
                max_length=20_000,
                placeholder="www.example.com",
                help="One on each line.",
            ),
            InputField(
                name="key_type",
                label="Key",
                type=FieldType.SELECT,
                choices=KEY_TYPES,
                default="ecdsa",
            ),
        ]
    )
    dns = Fields(
        fields=[
            InputField(
                name="provider",
                label="DNS provider",
                type=FieldType.SELECT,
                choices={editing.HTTP: "None: HTTP challenge", **providers},
                default=editing.HTTP,
            ),
            InputField(
                name="propagation",
                label="Seconds to wait for DNS",
                type=FieldType.NUMBER,
                min=0,
                max=400,
                help="Empty: as is usual for the provider.",
            ),
        ]
    )
    return DrawerContent(
        columns=[
            [
                DrawerGroup(
                    title="Let's Encrypt",
                    hint="The domains have to reach this Nginx Proxy Manager from the internet on "
                    "port 80, unless you use a DNS challenge.",
                    parts=[about],
                ),
                DrawerGroup(
                    title="DNS challenge",
                    hint="For domains with *, or that are not reachable from the internet. Enter "
                    "the credentials as the Certbot plugin of the provider wants them, one setting "
                    "in each row. Nginx Proxy Manager keeps them, and Majakka does not.",
                    collapsible=True,
                    parts=[dns, CREDENTIALS],
                ),
            ]
        ],
        subtitle=seen.host.name,
        save=Button(action="request_cert", label="Request", params={"host": seen.host.id}),
    )
