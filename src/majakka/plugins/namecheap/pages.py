"""The contents of the plugin's panels, made from what was read before."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from urllib.parse import urlencode

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Block,
    Button,
    Buttons,
    Cell,
    Chart,
    ChartColor,
    DrawerContent,
    DrawerGroup,
    Fields,
    FieldType,
    Filters,
    InputField,
    PanelContent,
    Series,
    Table,
    Text,
    chosen_keys,
)

from .api import API_ACCESS, ENVIRONMENTS, MAX_KEY, MAX_USER, SITES, Domain, Host
from .records import (
    CAA_TAGS,
    EMAIL_TYPES,
    MAX_TTL,
    MAX_VALUE,
    MIN_TTL,
    REDIRECTS,
    TTL,
    TYPES,
    caa_parts,
    key,
)

OK, WARNING, CRITICAL = HealthStatus.OK, HealthStatus.WARNING, HealthStatus.CRITICAL
UNKNOWN = HealthStatus.UNKNOWN
BASE = "/plugins/namecheap"
SETUP = f"{BASE}/pages/setup"
PAGE = 50  # rows
LONG = 80  # characters: a longer value, such as a DKIM key, takes more than one line
NAME_HELP = "Empty or @ is the domain itself. * is any name."
EXAMPLES = {
    "A": "192.0.2.10",
    "AAAA": "2001:db8::10",
    "ALIAS": "example.herokudns.com",
    "CAA": "letsencrypt.org",
    "CNAME": "www.example.com",
    "MX": "mail.example.com",
    "MXE": "192.0.2.25",
    "NS": "ns1.example.net",
    "TXT": "v=spf1 include:_spf.example.com ~all",
    "URL": "https://www.example.com",
    "URL301": "https://www.example.com",
    "FRAME": "https://www.example.com",
}
# The buttons that filter the records: name -> label, and the types of each.
KINDS = {
    "a": ("A", ("A", "AAAA")),
    "cname": ("CNAME", ("CNAME", "ALIAS")),
    "caa": ("CAA", ("CAA",)),
    "txt": ("TXT", ("TXT",)),
    "redirect": ("Redirects", REDIRECTS),
    "mx": ("Mail", ("MX", "MXE")),
}
OTHER = ("other", "Other")
Row = list[Cell | Button | str | int | None]


@dataclass(frozen=True, slots=True)
class Records:
    """What is known about the records of one domain."""

    domain: str
    hosts: list[Host] | None  # None: not read yet
    our_dns: bool
    email_type: str | None  # as read, or as the user chose it, see mail()
    fingerprint: str
    read_at: datetime | None
    problem: str = ""
    blocked: str = ""  # why it is read-only, if it is


def domain_link(domain: str) -> str:
    return f"{BASE}/pages/domain?" + urlencode({"domain": domain})


def count(number: int, one: str, more: str) -> str:
    return f"{number} {one if number == 1 else more}"


def message(
    text: str, status: HealthStatus | None = None, reload_seconds: int | None = None
) -> PanelContent:
    return PanelContent(blocks=[Text(text=text, status=status)], reload_seconds=reload_seconds)


# A panel that needs the records loads again until they are read: each load also starts reading
# them if no one does. Soon while they are read, less often after a reading failed.
READING_RELOAD = 2
WAITING_RELOAD = 4
FAILED_RELOAD = 15


def not_read(r: Records, busy: bool) -> PanelContent:
    """Instead of what needs the records, until they are read."""
    blocks: list[Block] = [*_status(r)]
    if busy:
        blocks.append(Text(text=f"Reading the records of {r.domain}…", hint=True))
        seconds = READING_RELOAD
    else:
        blocks.append(Text(text=f"The records of {r.domain} are not read yet.", hint=True))
        seconds = FAILED_RELOAD if r.problem else WAITING_RELOAD
    return PanelContent(blocks=blocks, reload_seconds=seconds)


def _link_to_setup(text: str = "Set up the Namecheap API") -> Table:
    return Table(columns=[""], rows=[[Cell(text=text, href=SETUP)]])


def not_set_up() -> PanelContent:
    text = (
        "Majakka does not have credentials for the Namecheap API yet. The setup walks you through "
        "turning API access on, whitelisting Majakka's address, and testing it."
    )
    return PanelContent(blocks=[Text(text=text), _link_to_setup()])


# ------------------------------------------------------------------ the main page
def _refresh(last: datetime | None, domain: str = "") -> Button:
    what = f"Read the records of {domain} again" if domain else "Read the domains again"
    params = {"domain": domain} if domain else {}
    return Button(action="read", label=what, icon="refresh", params=params, last=last)


# The columns of the group Records in the domains table: a type each, and the others together.
COUNTED = ("A", "CNAME", "TXT", "MX", "CAA")
OTHERS = "Other"


def count_types(hosts: Sequence[Host]) -> dict[str, int]:
    """How many records of each type of COUNTED a domain has, and how many of the others."""
    counts = dict.fromkeys((*COUNTED, OTHERS), 0)
    for h in hosts:
        counts[h.type if h.type in COUNTED else OTHERS] += 1
    return counts


def ago(when: datetime, now: datetime) -> str:
    """Such as "5m ago", "3h ago" or "2d ago": in one unit."""
    minutes = max(0, int((now - when).total_seconds() // 60))
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes}m ago"
    return f"{minutes // 60}h ago" if minutes < 1440 else f"{minutes // 1440}d ago"


def domains(
    found: Sequence[Domain] | None,
    counts: dict[str, dict[str, int]],  # by domain, as count_types() gives them
    read_at: datetime | None,
    problem: str,
    busy: bool,
    today: date,
    due: str = "",  # the key of the part chosen in the ring of Domain expiration, if any
    records_read: dict[str, datetime] | None = None,  # when the records of each were read
    now: datetime | None = None,
) -> PanelContent:
    blocks: list[Block] = []
    if problem:
        older = " What is shown is older." if found else ""
        blocks.append(Text(text=f"{problem}{older}", status=CRITICAL))
    if found is None:
        blocks.append(Buttons(items=[_refresh(read_at)]))
        blocks.append(Text(text="Reading the domains." if busy else "Not read yet."))
        return PanelContent(blocks=blocks, reload_seconds=2 if busy else None)
    chosen = chosen_keys(due, KEYS)
    shown = [d for d in found if chosen is None or KEYS[_part(d, today)] in chosen]
    records_read = records_read or {}
    now = now or datetime.now(UTC)
    rows: list[Row] = []
    for d in shown:
        last = records_read.get(d.name)
        dns = (
            Cell(text="Namecheap", dot=True, status=OK)
            if d.our_dns
            else Cell(text="Elsewhere: its records are not at Namecheap", dot=True, status=UNKNOWN)
        )
        state = "Expired" if d.expired else d.expires.isoformat() if d.expires else None
        known = counts.get(d.name)  # None until its records were read
        rows.append(
            [
                Cell(
                    text=d.name,
                    href=domain_link(d.name),
                    hint=f"Refreshed {ago(last, now)}" if last else "",
                ),
                dns,
                *(known[c] if known else None for c in (*COUNTED, OTHERS)),
                state,
                Cell(
                    text="Renews by itself" if d.auto_renew else "Does not renew by itself",
                    icon=True,
                    status=OK if d.auto_renew else CRITICAL,
                ),
                "yes" if d.locked else "no",
                _refresh(last, d.name),
            ]
        )
    types = [*COUNTED, OTHERS]
    table = Table(
        columns=["Domain", "DNS", *types, "Expires", "Auto-renew", "Locked", ""],
        fixed=["DNS", *types, "Expires", "Auto-renew", "Locked"],
        groups={"Records": types},
        hidden=["Locked"],
        rows=rows,
        keys=[d.name for d in shown],
        favorites=True,
        search=len(rows) > 10,
        tools=[_refresh(read_at)],
        page_size=PAGE,
        empty="No domains in this part of Domain expiration."
        if chosen is not None
        else "There are no domains in this account.",
    )
    return PanelContent(blocks=[*blocks, table], reload_seconds=2 if busy else None)


SOON, LATER = 30, 90  # days: the two numbers of the expiring panel


# The parts of the expiring ring, in order: label and colour.
PARTS: list[tuple[str, str, ChartColor]] = [  # key, label, colour
    ("soon", f"Within {SOON} days", "red"),
    ("later", f"{SOON + 1}-{LATER} days", "orange"),
    ("far", f"{LATER + 1}+ days", "yellow"),
    ("renews", "Auto-renew", "green"),
]
KEYS = [key for key, _, _ in PARTS]
DUE = "due"  # the name in ``view`` of the part chosen in the ring, which filters the domains


def _part(d: Domain, today: date) -> int:
    """Which part of the expiring ring a domain is in. Without auto-renew: one that has expired is
    in the first, and one without a date in the third."""
    if d.auto_renew:
        return 3
    if d.expired or (d.expires is not None and (d.expires - today).days <= SOON):
        return 0
    if d.expires is not None and (d.expires - today).days <= LATER:
        return 1
    return 2


def expiring(found: Sequence[Domain] | None, today: date, busy: bool) -> PanelContent:
    """A ring of all domains. Those without auto-renew: red if they expire within SOON days,
    orange within LATER days, and yellow later. Green: those with auto-renew."""
    if found is None:
        text = "Reading the domains." if busy else "Not read yet."
        return PanelContent(blocks=[Text(text=text)], reload_seconds=2 if busy else None)
    if not found:
        return PanelContent(blocks=[Text(text="There are no domains in this account.")])
    parts = Counter(_part(d, today) for d in found)
    chart = Chart(
        kind="ring",
        title="",
        labels=[label for _, label, _ in PARTS],
        series=[Series(name="Domains", values=[parts[n] for n in range(len(PARTS))])],
        colors=[color for _, _, color in PARTS],
        keys=KEYS,
        filter=DUE,
    )
    return PanelContent(blocks=[chart])


@dataclass(frozen=True, slots=True)
class Account:
    username: str
    environment: str
    client_ip: str
    key_set: bool
    tested: tuple[bool, str, datetime] | None  # whether the last test worked, what it said, when
    paused: str = ""  # why Majakka makes no calls for now


def account(a: Account) -> PanelContent:
    rows: list[Row] = [
        ["Environment", ENVIRONMENTS.get(a.environment, a.environment)],
        ["Username", a.username or Cell(text="not set", muted=True)],
        [
            "API key",
            Cell(
                text="Set" if a.key_set else "Not set",
                icon=True,
                status=OK if a.key_set else CRITICAL,
            ),
        ],
    ]
    if a.tested:
        ok, text, at = a.tested
        status = OK if ok else CRITICAL
        rows.append(
            ["Last test", Cell(text=text[:300], status=status, note=f"({at:%Y-%m-%d %H:%M} UTC)")]
        )
    blocks: list[Block] = [Table(columns=["Setting", "Value"], fixed=["Setting"], rows=rows)]
    if a.paused:
        blocks.insert(0, Text(text=a.paused, status=WARNING))
    blocks.append(Buttons(items=[Button(action="setup", label="Setup", primary=True)]))
    return PanelContent(blocks=blocks)


# ------------------------------------------------------------------ the setup
@dataclass(frozen=True, slots=True)
class Progress:
    environment: str
    username: str
    key_set: bool
    client_ip: str
    tested: tuple[bool, str, datetime] | None
    suggested_ip: str = ""  # that Namecheap named in its last error


def _step(heading: str, text: str, done: bool | None) -> Text:
    status = {True: OK, False: UNKNOWN, None: None}[done]
    return Text(heading=heading, text=text, status=status)


def steps(p: Progress) -> PanelContent:
    env = p.environment
    worked = bool(p.tested and p.tested[0])
    saved = bool(p.username and p.key_set and p.client_ip)
    blocks: list[Block] = [
        _step(
            "1. Start in the sandbox",
            "Namecheap asks you to try its API in the sandbox first: a test copy of Namecheap with "
            "an account of its own, which is free. Changes there do not touch your real domains. "
            "Sandbox API access has no requirements. For production, the account must meet "
            "Namecheap's requirements, or ask their support.",
            env == "production" or saved,
        ),
        _step(
            "2. Turn API access on",
            f"Sign in to {'the sandbox' if env == 'sandbox' else 'Namecheap'}. Go to Profile > "
            "Tools, and in Business & Dev Tools click MANAGE next to Namecheap API Access. Turn it "
            "on, accept the terms, and enter your account password. Copy the API key that you "
            "get. Your Namecheap username is the API username.",
            p.key_set,
        ),
        _step(
            "3. Enter the credentials",
            "In the panel Credentials, press Edit: your username, the API key, which environment "
            "it is for, and the public IPv4 address that Majakka's calls come from on the "
            "internet. The key is stored encrypted, and only this plugin can read it.",
            saved,
        ),
        _step(
            "4. Whitelist Majakka's address",
            "On the same page at Namecheap, click Edit next to Whitelisted IPs, then Add IP. Enter "
            f"{p.client_ip or 'the address from step 3'} and Save Changes. Namecheap only takes "
            "IPv4 addresses. If you are not sure of the address, press Test: when Namecheap "
            "refuses it, Majakka shows the address that Namecheap saw.",
            worked,
        ),
        _step(
            "5. Test",
            "Press Test in the panel Credentials. Majakka reads your list of domains, and changes "
            "nothing.",
            worked,
        ),
        _step(
            "6. Later: production",
            "Once it works in the sandbox, repeat steps 2 to 5 with your real account and the "
            "environment Production. If you ever reset the API key at Namecheap, Majakka stops "
            "working until you enter the new one here.",
            worked and env == "production",
        ),
    ]
    links = [
        [Cell(text="Sign up for a sandbox account", href=SITES["sandbox"], window=True)],
        [Cell(text=f"API access ({ENVIRONMENTS[env]})", href=API_ACCESS[env], window=True)],
    ]
    blocks.append(Table(columns=["Links"], rows=links))
    if worked:
        blocks.append(Table(columns=[""], rows=[[Cell(text="Go to your domains", href=BASE)]]))
    return PanelContent(blocks=blocks)


def credentials(p: Progress) -> DrawerContent:
    fields = [
        InputField(
            name="username",
            label="Username",
            default=p.username or None,
            required=True,
            max_length=MAX_USER,
            help="Your Namecheap username, which is also the API username.",
        ),
        InputField(
            name="api_key",
            label="API key",
            type=FieldType.SECRET,
            max_length=MAX_KEY,
            placeholder="Set. Leave empty to keep it" if p.key_set else "",
        ),
        InputField(
            name="environment",
            label="Environment",
            type=FieldType.SELECT,
            choices=ENVIRONMENTS,
            default=p.environment,
        ),
        InputField(
            name="client_ip",
            label="Majakka's public IPv4 address",
            default=p.client_ip or None,
            placeholder="192.0.2.10",
            max_length=15,
            help="The one to whitelist at Namecheap.",
        ),
    ]
    return DrawerContent(
        columns=[[DrawerGroup(title="Namecheap API", parts=[Fields(fields=fields)])]],
        save=Button(action="connect", label="Save"),
    )


def connect(p: Progress) -> PanelContent:
    blocks: list[Block] = [
        Text(label="Username", text=p.username or "Not set"),
        Text(label="API key", text="Set" if p.key_set else "Not set"),
        Text(label="Environment", text=ENVIRONMENTS.get(p.environment, p.environment)),
        Text(label="Majakka's public IPv4 address", text=p.client_ip or "Not set"),
        Buttons(
            items=[
                Button(drawer="connect", label="Edit", icon="pencil", with_label=True),
                Button(action="test", label="Test", icon="run"),
            ]
        ),
    ]
    if p.tested:
        ok, text, at = p.tested
        blocks.append(Text(text=f"{text} ({at:%Y-%m-%d %H:%M} UTC)", status=OK if ok else CRITICAL))
    if p.suggested_ip and p.suggested_ip != p.client_ip:
        blocks.append(
            Text(
                text=f"Namecheap saw the calls come from {p.suggested_ip}. Use that address, and "
                "whitelist it at Namecheap.",
                status=WARNING,
            )
        )
        use = Button(action="use_ip", label=f"Use {p.suggested_ip}", params={"ip": p.suggested_ip})
        blocks.append(Buttons(items=[use]))
    return PanelContent(blocks=blocks)


# ------------------------------------------------------------------ the page of a domain
def _status(r: Records) -> list[Block]:
    blocks: list[Block] = []
    if r.problem:
        older = " What is shown is older." if r.hosts is not None else ""
        blocks.append(Text(text=f"{r.problem}{older}", status=CRITICAL))
    if r.blocked:
        blocks.append(Text(text=r.blocked, status=WARNING))
    return blocks


def _shown(hosts: Sequence[Host], view: dict[str, str]) -> list[Host]:
    chosen = {name for name in [*KINDS, OTHER[0]] if view.get(name) == "true"}
    if not chosen:
        return list(hosts)
    known = {t for _, types in KINDS.values() for t in types}
    wanted = {t for name in chosen if name in KINDS for t in KINDS[name][1]}
    return [h for h in hosts if h.type in wanted or (OTHER[0] in chosen and h.type not in known)]


def _value(h: Host) -> str:
    if h.type == "MX":
        return f"{h.address} (priority {h.mxpref})"
    return h.address


def records(r: Records, view: dict[str, str], busy: bool) -> PanelContent:
    blocks: list[Block] = [*_status(r)]
    if r.hosts is None:
        return not_read(r, busy)
    names = [*KINDS, OTHER[0]]
    filters = Filters(
        buttons=True,
        fields=[
            InputField(
                name=name,
                label=KINDS[name][0] if name in KINDS else OTHER[1],
                type=FieldType.BOOL,
                default=view.get(name) == "true",
            )
            for name in names
        ],
    )
    shown = sorted(_shown(r.hosts, view), key=lambda h: (h.name != "@", h.name, h.type))
    keys = [key(h) for h in shown]
    # Two records that are the same in every way cannot be told apart, so not chosen either. Nor
    # can one with characters that a row's key cannot have.
    unique = len(set(map(key, r.hosts))) == len(r.hosts)
    printable = all(k.isprintable() for k in map(key, r.hosts))
    can_change = not r.blocked and unique and printable
    here = {"domain": r.domain, "expected": r.fingerprint}
    rows: list[Row] = []
    for h in shown:
        what = f"{h.name} {h.type}"
        edit = Button(
            drawer="record",
            label=f"Edit {what}",
            icon="pencil",
            params={"domain": r.domain, "record": key(h)},
        )
        remove = Button(
            action="remove_many",
            label=f"Remove {what}",
            icon="delete",
            danger=True,
            confirm=f"Remove {what} {h.address[:200]} from {r.domain}? Namecheap gets all the "
            "other records again, unchanged.",
            params={**here, "records": key(h)},
        )
        label = TYPES.get(h.type, h.type)
        rows.append(
            [
                h.name,
                label,
                _value(h),
                h.ttl,
                edit if can_change else "",
                remove if can_change else "",
            ]
        )
    select = []
    if can_change:
        select.append(
            Button(
                action="remove_many",
                label="Remove",
                danger=True,
                confirm=f"Remove these records from {r.domain}?",
                params=here,
            )
        )
    fixed = ["Name", "Type", "TTL"]
    if all(len(h.address) <= LONG for h in shown):
        fixed.append("Value")
    table = Table(
        columns=["Name", "Type", "Value", "TTL", "", ""],
        fixed=fixed,
        rows=rows,
        keys=keys if can_change else None,
        select=select,
        search=True,
        tools=[_refresh(r.read_at, r.domain)],
        page_size=PAGE,
        empty="No records to show.",
    )
    if not unique:
        text = "Some records are there twice, the same in every way, so Majakka changes nothing."
        blocks.append(Text(text=text, status=WARNING))
    elif not printable:
        text = "A record has characters that Majakka cannot show, so it changes nothing here."
        blocks.append(Text(text=text, status=WARNING))
    title = f"Records of {r.domain} ({len(r.hosts)})"
    blocks += [filters, table]
    return PanelContent(title=title, blocks=blocks, reload_seconds=2 if busy else None)


def _fields(h: Host | None) -> list[InputField]:
    """Those of a record. ``h``: None for a new one, whose type is chosen first."""
    parts = caa_parts(h.address) if h and h.type == "CAA" else None
    type_ = h.type if h else None
    fields: list[InputField] = []
    if h is None:
        fields.append(
            InputField(
                name="type",
                label="Type",
                type=FieldType.SELECT,
                choices=TYPES,
                default="A",
                narrow=True,
            )
        )
    fields += [
        InputField(
            name="hostname",
            label="Name",
            default=h.name if h else None,
            placeholder="@",
            help=NAME_HELP,
            max_length=253,
        ),
        InputField(
            name="value",
            label="Value",
            required=True,
            default=(parts[2] if parts else h.address) if h else None,
            max_length=MAX_VALUE,
            placeholder=EXAMPLES.get(type_, "") if type_ else EXAMPLES["A"],
            placeholders={} if h else {"type": EXAMPLES},
            help="" if h else "For a redirect, the address to go to.",
        ),
    ]
    when_caa = {} if h else {"type": "CAA"}
    if h is None or parts:
        fields += [
            InputField(
                name="caa_tag",
                label="Tag",
                type=FieldType.SELECT,
                choices=CAA_TAGS,
                default=parts[1] if parts and parts[1] in CAA_TAGS else "issue",
                when=when_caa,
                narrow=True,
            ),
            InputField(
                name="caa_flag",
                label="Flag",
                type=FieldType.NUMBER,
                default=parts[0] if parts else 0,
                min=0,
                max=255,
                when=when_caa,
                help="0, unless you know you need another.",
            ),
        ]
    if h is None or h.type == "MX":
        fields.append(
            InputField(
                name="mxpref",
                label="Priority",
                type=FieldType.NUMBER,
                default=h.mxpref if h else 10,
                min=0,
                max=65535,
                when={} if h else {"type": "MX"},
                help="Lower comes first.",
            )
        )
    fields.append(
        InputField(
            name="ttl",
            label="TTL (seconds)",
            type=FieldType.NUMBER,
            default=h.ttl if h else TTL,
            min=MIN_TTL,
            max=MAX_TTL,
        )
    )
    if h is None:
        fields.append(
            InputField(
                name="switch_mail",
                label="If it is the first MX record: mail goes to the MX records from now on",
                type=FieldType.BOOL,
                default=False,
                when={"type": "MX"},
            )
        )
    return fields


AGAIN = "Namecheap gets all the records of the domain again. The others stay as they are."


def add_record(r: Records) -> DrawerContent:
    """Raises ValueError."""
    if r.blocked:
        raise ValueError(r.blocked)
    group = DrawerGroup(title="Record", hint=AGAIN, parts=[Fields(fields=_fields(None))])
    params = {"domain": r.domain, "expected": r.fingerprint}
    save = Button(action="add", label="Add", params=params)
    return DrawerContent(subtitle=f"In {r.domain}", columns=[[group]], save=save)


def mail(r: Records, chosen: str | None, read: str | None) -> PanelContent:
    """How the domain receives mail, which setHosts needs, see records.email_type()."""
    hosts = r.hosts or []
    if read:
        text = f"Namecheap says: {EMAIL_TYPES.get(read, read)}."
    elif any(h.type == "MX" for h in hosts):
        text = "Custom MX records: the domain has MX records."
    elif any(h.type == "MXE" for h in hosts):
        text = "A mail server by its address (MXE): the domain has an MXE record."
    elif chosen:
        text = f"As you chose: {EMAIL_TYPES.get(chosen, chosen)}."
    else:
        text = (
            "Majakka cannot tell, because Namecheap does not say it. Choose what Namecheap shows "
            "for this domain under Mail Settings, so that changes keep it. Until then, Majakka "
            "changes no records of this domain."
        )
        status = WARNING
        return PanelContent(blocks=[Text(text=text, status=status), _mail_button(r)])
    return PanelContent(blocks=[Text(text=text), _mail_button(r)])


def _mail_button(r: Records) -> Buttons:
    edit = Button(
        drawer="mail",
        label="Choose",
        icon="pencil",
        with_label=True,
        params={"domain": r.domain},
    )
    return Buttons(items=[edit])


def mail_choice(r: Records, chosen: str | None) -> DrawerContent:
    field = InputField(
        name="email_type",
        label="Mail Settings at Namecheap",
        type=FieldType.SELECT,
        choices={k: v for k, v in EMAIL_TYPES.items() if k != "MXE"},
        default=chosen if chosen in EMAIL_TYPES and chosen != "MXE" else "NONE",
        help="Only used when Majakka cannot tell by itself. This changes nothing at Namecheap.",
    )
    return DrawerContent(
        subtitle=f"Of {r.domain}",
        columns=[[DrawerGroup(title="Mail", parts=[Fields(fields=[field])])]],
        save=Button(action="mail", label="Save", params={"domain": r.domain}),
    )


def record(r: Records, h: Host) -> DrawerContent:
    """Raises ValueError."""
    if r.blocked:
        raise ValueError(r.blocked)
    if h.type == "CAA" and caa_parts(h.address) is None:
        raise ValueError(
            "Majakka cannot read this CAA record, so it cannot change it. You can remove it."
        )
    params = {"domain": r.domain, "record": key(h), "expected": r.fingerprint}
    remove = Button(
        action="remove_many",
        label="Remove",
        danger=True,
        confirm=f"Remove {h.name} {h.type} {h.address[:200]} from {r.domain}? Namecheap gets all "
        "the other records again, unchanged.",
        params={"domain": r.domain, "expected": r.fingerprint, "records": key(h)},
    )
    group = DrawerGroup(title="Record", hint=AGAIN, parts=[Fields(fields=_fields(h))])
    return DrawerContent(
        name=h.name,
        subtitle=f"{TYPES.get(h.type, h.type)} in {r.domain}",
        columns=[[group]],
        save=Button(action="edit", label="Save", params=params),
        delete=remove,
    )
