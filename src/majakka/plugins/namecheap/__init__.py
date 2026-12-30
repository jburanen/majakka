"""Namecheap DNS: the public DNS records of the domains in a Namecheap account, over its API.

This plugin uses no hosts. Its credentials are its own settings: the API key is a secret setting,
which only this plugin can read. See api.py for the calls, records.py for how records are changed
without losing the others (setHosts replaces all of them), and pages.py for the panels. Changes
are jobs, so the activity log has them, with all records before and after in their output.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import Any

from majakka.core.models import Host as InventoryHost
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    DrawerContent,
    DrawerSpec,
    FieldType,
    InputField,
    PageSpec,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    Suggest,
    Suggestion,
)

from . import compare, pages
from .api import (
    ENVIRONMENTS,
    IP_NOT_ALLOWED,
    MAX_KEY,
    MAX_USER,
    ApiError,
    Client,
    Credentials,
    Domain,
    DomainInfo,
    Host,
    HostList,
    Limiter,
    check_ip,
    check_username,
)
from .records import (
    CAA_TAGS,
    EMAIL_TYPES,
    MAX_TTL,
    MAX_VALUE,
    MIN_TTL,
    TYPES,
    Edit,
    Unsafe,
    change,
    fingerprint,
    key,
    new_record,
    record_name,
)

DOMAINS_FRESH = 600  # seconds that the list of domains is recent enough
RECORDS_FRESH = 60  # and the records of a domain
INFO_FRESH = 3600  # and what getInfo says
SHOW_TIME = 6  # seconds that a drawer waits for the records of a domain
JUST = 5  # seconds in which a job that a button started should have begun
MAX_SELECTED = 500  # records removed at once

# As a placeholder: one of each usual type.
_EXAMPLE = """\
@ A 192.0.2.10
www CNAME example.com
@ TXT v=spf1 include:_spf.example.com ~all
@ MX 10 mail.example.com
@ CAA 0 issue letsencrypt.org"""
_DOMAIN = InputField(
    name="domain",
    label="Domain",
    required=True,
    placeholder="example.com",
    max_length=80,
    suggest=Suggest.PLUGIN,
)
_NAME = InputField(
    name="hostname", label="Name", placeholder="@", help=pages.NAME_HELP, max_length=253
)
_TYPE = InputField(
    name="type",
    label="Type",
    type=FieldType.SELECT,
    choices=TYPES,
    default="A",
    required=True,
)
_VALUE = InputField(name="value", label="Value", required=True, max_length=MAX_VALUE)
_TTL = InputField(
    name="ttl", label="TTL (seconds)", type=FieldType.NUMBER, min=MIN_TTL, max=MAX_TTL
)
_MXPREF = InputField(
    name="mxpref",
    label="Priority (MX)",
    type=FieldType.NUMBER,
    min=0,
    max=65535,
    default=10,
    when={"type": "MX"},
)
_CAA_TAG = InputField(
    name="caa_tag",
    label="Tag (CAA)",
    type=FieldType.SELECT,
    choices=CAA_TAGS,
    default="issue",
    when={"type": "CAA"},
)
_CAA_FLAG = InputField(
    name="caa_flag",
    label="Flag (CAA)",
    type=FieldType.NUMBER,
    min=0,
    max=255,
    default=0,
    when={"type": "CAA"},
)
_SWITCH_MAIL = InputField(
    name="switch_mail",
    label="If it is the first MX record: mail goes to the MX records from now on",
    type=FieldType.BOOL,
    default=False,
    when={"type": "MX"},
)
_EXPECTED = InputField(
    name="expected",
    label="Fingerprint of the records",
    max_length=40,
    help="Leave it empty. The pages of the plugin set it, so that nothing changes if the records "
    "changed since the page was loaded.",
)
_RECORD = InputField(name="record", label="Record", required=True, max_length=MAX_VALUE + 300)


def _action(short_name: str, name: str, description: str, **more: Any) -> ActionSpec:
    return ActionSpec(
        short_name=short_name, name=name, description=description, timeout_seconds=600, **more
    )


def _panel(id: str, title: str, description: str, **more: Any) -> PanelSpec:
    return PanelSpec(id=id, title=title, description=description, **more)


# The Namecheap logo of Simple Icons (si-namecheap, CC0), filled in the colour of the text.
_ICON = (
    '<path fill="currentColor" stroke="none" d="'
    "M17.295 17.484c.227.403.57.728.985.931-.309.15-.647.229-.99.232h-3.068"
    "a2.26 2.26 0 0 1-1.957-1.143L6.705 6.511a2.27 2.27 0 0 0-.974-.922"
    "c.309-.153.652-.233.997-.232h3.05c.81.003 1.558.438 1.959 1.143l5.558 10.984z"
    "m-9.329-7.392L6.269 6.755"
    "c-.209-.392-.582-.657-.984-.829-.204.165-.391.35-.522.581-.184.349-4.391 8.648-4.569 8.987"
    "a2.245 2.245 0 0 0 4.016 1.999l3.756-7.401zm15.846-1.593"
    "a2.245 2.245 0 0 0-1.162-2.955v-.001a2.243 2.243 0 0 0-.892-.187l-.003-.011"
    "c-.816 0-1.569.443-1.965 1.157l-3.749 7.414 1.689 3.323"
    "c.213.399.59.664.998.839.252-.2.473-.444.605-.742l4.479-8.837z"
    '"/>'
)


class NamecheapPlugin(Plugin):
    manifest = PluginManifest(
        id="namecheap",
        short_name="namecheap",
        long_name="Namecheap DNS",
        icon=_ICON,
        version="0.3.1",
        author="Majakka contributors",
        capabilities=[Capability.DNS],
        homepage="https://www.namecheap.com",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/namecheap",
        description="View, add, change and remove the public DNS records of the domains in a "
        "Namecheap account, over the Namecheap API, with a setup that walks you through the "
        "credentials.",
        tier=PluginTier.CORE,
        api_version="9.8",
        sidebar=True,
        settings=[
            InputField(
                name="username",
                category="Namecheap account",
                label="Username",
                max_length=MAX_USER,
                help="Your Namecheap username, which is also the API username. The setup on the "
                "page of the plugin walks you through all of these.",
            ),
            InputField(
                name="api_key",
                category="Namecheap account",
                label="API key",
                type=FieldType.SECRET,
                max_length=MAX_KEY,
            ),
            InputField(
                name="environment",
                category="Namecheap account",
                label="Environment",
                type=FieldType.SELECT,
                choices=ENVIRONMENTS,
                default="sandbox",
                help="The sandbox is Namecheap's test copy, with an account of its own.",
            ),
            InputField(
                name="client_ip",
                category="Namecheap account",
                label="Majakka's public IPv4 address",
                max_length=15,
                placeholder="192.0.2.10",
                help="The address that Majakka's calls come from on the internet. Whitelist it "
                "at Namecheap.",
            ),
        ],
        actions=[
            _action(
                "read",
                "Read the domains and records",
                "Read the list of domains, or the records of one domain, again.",
                inputs=[_DOMAIN.model_copy(update={"required": False})],
            ),
            _action(
                "read_records",
                "Read the public DNS records of a domain",
                "The output has a line for each record, such as www A 192.0.2.10, so that a "
                "condition can compare it with a zone of another DNS server.",
                workflow=True,
                reads_only=True,
                inputs=[_DOMAIN],
            ),
            _action(
                "check_record",
                "Check that a public DNS record is there",
                "Look for a record at Namecheap. It can also be a condition of If.",
                workflow=True,
                reads_only=True,
                answers="a public DNS record is there",
                fails_with="must",
                inputs=[
                    *(_DOMAIN, _TYPE, _NAME),
                    _VALUE.model_copy(
                        update={
                            "required": False,
                            "help": "Empty: any value. For MX with the priority, such as "
                            "10 mail.example.com. For CAA with the flag and the tag, such as "
                            "0 issue letsencrypt.org.",
                        }
                    ),
                    InputField(
                        name="must",
                        label="Fail if it is missing",
                        type=FieldType.BOOL,
                        default=True,
                    ),
                ],
            ),
            _action(
                "compare_records",
                "Compare public DNS records with a list",
                "Look whether a domain at Namecheap has the records of a list. The output is same, "
                "or what is different. It can also be a condition of If.",
                workflow=True,
                reads_only=True,
                answers="public DNS records are as in a list",
                fails_with="must",
                inputs=[
                    _DOMAIN,
                    InputField(
                        name="records",
                        label="Records",
                        required=True,
                        lines=8,
                        max_length=20_000,
                        placeholder=_EXAMPLE,
                        help="One on each line: its name, type and value. @ is the domain itself. "
                        "The TTL does not count.",
                    ),
                    InputField(
                        name="exact",
                        label="The domain may have no other records",
                        type=FieldType.BOOL,
                        default=False,
                    ),
                    InputField(
                        name="must",
                        label="Fail if they are different",
                        type=FieldType.BOOL,
                        default=True,
                    ),
                ],
            ),
            _action(
                "add",
                "Add a public DNS record",
                "Add a record to a domain at Namecheap. All its other records stay as they are.",
                workflow=True,
                inputs=[
                    _DOMAIN,
                    _TYPE,
                    _NAME,
                    _VALUE,
                    _CAA_TAG,
                    _CAA_FLAG,
                    _MXPREF,
                    _TTL,
                    _SWITCH_MAIL,
                    _EXPECTED,
                ],
            ),
            _action(
                "edit",
                "Change a public DNS record",
                "Change the name, value or TTL of a record. All the other records stay as they "
                "are.",
                inputs=[
                    _DOMAIN,
                    _RECORD,
                    _NAME,
                    _VALUE,
                    _CAA_TAG.model_copy(update={"when": {}}),
                    _CAA_FLAG.model_copy(update={"when": {}}),
                    _MXPREF.model_copy(update={"when": {}}),
                    _TTL,
                    _EXPECTED,
                ],
            ),
            _action(
                "remove",
                "Remove a public DNS record",
                "Remove the record with this name, type and value from a domain at Namecheap. All "
                "the other records stay as they are.",
                workflow=True,
                inputs=[_DOMAIN, _TYPE, _NAME, _VALUE, _CAA_TAG, _CAA_FLAG],
            ),
            _action(
                "remove_many",
                "Remove public DNS records",
                "Remove the selected records of a domain.",
                inputs=[
                    _DOMAIN,
                    InputField(name="records", label="Records", required=True, max_length=20_000),
                    _EXPECTED,
                ],
            ),
            ActionSpec(
                short_name="setup",
                name="Open the setup",
                description="Go to the setup of the Namecheap API. Changes nothing by itself.",
            ),
            ActionSpec(
                short_name="mail",
                name="Choose how a domain receives mail",
                description="Say what Namecheap shows under Mail Settings, where Majakka cannot "
                "tell. Changes nothing at Namecheap.",
            ),
            ActionSpec(
                short_name="connect",
                name="Save the Namecheap credentials",
                description="Save the username, API key, environment and address, from the setup.",
            ),
            ActionSpec(
                short_name="test",
                name="Test the Namecheap API",
                description="Read the list of domains, to see that the credentials work.",
            ),
            ActionSpec(
                short_name="use_ip",
                name="Use the address that Namecheap saw",
                description="Save the address that Namecheap named when it refused a call.",
            ),
        ],
        pages=[
            PageSpec(id="setup", title="Set up"),
            PageSpec(id="domain", title="Domain", about="domain"),
        ],
        drawers=[
            DrawerSpec(id="connect", title="Credentials", actions=["connect"], admin_only=True),
            DrawerSpec(
                id="add_record",
                title="Add a record",
                button="Add Record",
                page="domain",
                actions=["add"],
            ),
            DrawerSpec(id="record", title="Record", actions=["edit", "remove_many"]),
            DrawerSpec(id="mail", title="Mail", actions=["mail"]),
        ],
        panels=[
            _panel(
                "domains",
                "Domains",
                "The domains in the Namecheap account, whether they use Namecheap's DNS, and when "
                "they expire. Click one for its records. A click on a part of Domain expiration "
                "shows only those domains.",
                min_width=420,
                width=8,
                height=6,
                fit="window",
                refresh_seconds=30,
                actions=["read"],
                shares=[pages.DUE],
                kind="table",
            ),
            _panel(
                "expiring",
                "Domain expiration",
                f"All domains. Without auto-renew: red if they expire within {pages.SOON} days, "
                f"orange within {pages.LATER} days, yellow later. Green: with auto-renew. "
                "A click on a part filters Domains.",
                min_width=260,
                width=4,
                height=2,
                refresh_seconds=60,
                shares=[pages.DUE],
            ),
            _panel(
                "account",
                "Namecheap account",
                "Which account and environment Majakka uses, and whether the last test worked.",
                min_width=260,
                width=4,
                height=4,
                fit="height",
                dashboard=False,
                actions=["setup"],
            ),
            _panel(
                "steps",
                "Steps",
                "How to turn on and test API access at Namecheap.",
                page="setup",
                min_width=360,
                width=7,
                height=8,
                fit="height",
            ),
            _panel(
                "connect",
                "Credentials",
                "The credentials for the Namecheap API, and a test.",
                page="setup",
                min_width=300,
                width=5,
                height=6,
                fit="height",
                actions=["test", "use_ip"],
                admin_only=True,
            ),
            _panel(
                "records",
                "Records",
                "The DNS records of a domain.",
                page="domain",
                min_width=480,
                width=8,
                height=8,
                fit="window",
                refresh_seconds=15,
                actions=["read", "remove_many"],
                kind="table",
            ),
            _panel(
                "mail",
                "Mail",
                "How the domain receives mail, which Namecheap needs with every change.",
                page="domain",
                min_width=300,
                width=4,
                height=3,
                fit="height",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._limiter = Limiter()
        self._domains: list[Domain] | None = None
        self._domains_read: datetime | None = None
        self._records: dict[str, tuple[HostList, datetime]] = {}  # by domain
        self._infos: dict[str, tuple[DomainInfo, float]] = {}
        self._tried: dict[str, float] = {}  # "" for the domains, or a domain -> when last tried
        self._problems: dict[str, str] = {}  # the same -> why the last reading failed
        self._reading: dict[str, asyncio.Task[None]] = {}
        self._locks: dict[str, asyncio.Lock] = {}  # by domain: one change at a time
        self._blocked: Credentials | None = None  # refused these: no calls by themselves
        self._tested: tuple[bool, str, datetime] | None = None
        self._suggested_ip = ""
        self._running = 0
        self._pressed = -float(JUST)

    async def setup(self) -> None:
        entry = await self.ctx.cache.get("domains")
        if entry is not None:
            try:
                self._domains = [Domain.model_validate(d) for d in entry.value]
                self._domains_read = entry.updated_at
            except ValueError:  # from another version of this plugin
                await self.ctx.cache.delete("domains")
        for k in await self.ctx.cache.keys():
            kind, _, domain = k.partition(":")
            if kind != "records" or (entry := await self.ctx.cache.get(k)) is None:
                continue
            try:
                self._records[domain] = (HostList.model_validate(entry.value), entry.updated_at)
            except ValueError:
                await self.ctx.cache.delete(k)

    async def suggestions(
        self, action: str, field: str, hosts: Sequence[InventoryHost]
    ) -> list[Suggestion]:
        if field != "domain":
            return []
        return [Suggestion(value=d.name) for d in self._domains or []]

    async def teardown(self) -> None:
        tasks = list(self._reading.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ credentials
    def _credentials(self) -> Credentials | None:
        s = self.ctx.settings()
        secret = self.ctx.secret("api_key")
        username, ip = str(s.get("username") or ""), str(s.get("client_ip") or "")
        if not (username and secret and ip):
            return None
        environment = str(s.get("environment") or "sandbox")
        return Credentials(username, secret.reveal(), ip, environment)

    def _client(self) -> Client:
        """Raises ValueError if the plugin is not set up yet."""
        credentials = self._credentials()
        if credentials is None:
            raise ValueError("Set up the Namecheap API first, on the page of the plugin.")
        return Client(credentials, self.ctx.transports.open_web_api, self._limiter)

    def _paused(self) -> str:
        if self._limiter.minutes_left():
            return (
                f"Majakka makes no calls to Namecheap for {self._limiter.minutes_left()} more "
                "minutes, after Namecheap saw too many failed sign-ins."
            )
        if self._blocked is not None and self._blocked.same_as(self._credentials()):
            return (
                "Namecheap refused the credentials, so Majakka reads nothing by itself until they "
                "change, or you press Test or Refresh."
            )
        return ""

    def _failed(self, what: str, exc: Exception, client: Client | None = None) -> str:
        text = _text(exc)
        self._problems[what] = text
        if isinstance(exc, ApiError) and exc.is_auth and client is not None:
            self._blocked = client.credentials
            self._suggested_ip = exc.address() or self._suggested_ip
        return text

    # ------------------------------------------------------------------ reading
    async def _read_domains(self, client: Client) -> list[Domain]:
        self._tried[""] = time.monotonic()
        found = await client.domains()
        self._domains, self._domains_read = found, datetime.now(UTC)
        self._problems.pop("", None)
        self._blocked = None
        try:
            await self.ctx.cache.set("domains", [d.model_dump(mode="json") for d in found])
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("namecheap.not_cached", error=str(exc))
        return found

    async def _keep(self, domain: str, found: HostList) -> None:
        self._records[domain] = (found, datetime.now(UTC))
        self._problems.pop(domain, None)
        try:
            await self.ctx.cache.set(f"records:{domain}", found.model_dump(mode="json"))
        except ValueError as exc:
            self.ctx.logger.warning("namecheap.not_cached", domain=domain, error=str(exc))

    async def _read_records(self, client: Client, domain: str) -> HostList:
        self._tried[domain] = time.monotonic()
        found = await client.hosts(domain)
        self._blocked = None
        await self._keep(domain, found)
        return found

    def _in_background(self, what: str, *, wait: float, forced: bool = False) -> None:
        """Read the domains (``what`` is "") or the records of a domain, unless that was done
        less than ``wait`` seconds ago, or is being done."""
        if what in self._reading:
            return
        recent = time.monotonic() - self._tried.get(what, -wait) < wait
        if not forced and (recent or self._paused()):
            return
        try:
            client = self._client()
        except ValueError:
            return
        task = asyncio.create_task(self._read_quietly(client, what))
        self._reading[what] = task
        task.add_done_callback(partial(self._done_reading, what))

    def _done_reading(self, what: str, _: asyncio.Task[None]) -> None:
        self._reading.pop(what, None)

    async def _read_quietly(self, client: Client, what: str) -> None:
        try:
            if what:
                await self._read_records(client, what)
                await self._read_info(client, what)
            else:
                await self._read_domains(client)
        except Exception as exc:  # noqa: BLE001 - shown on the page
            self._failed(what, exc, client)

    async def _read_info(self, client: Client, domain: str) -> None:
        known = self._infos.get(domain)
        if known and time.monotonic() - known[1] < INFO_FRESH:
            return
        try:
            self._infos[domain] = (await client.info(domain), time.monotonic())
        except ApiError as exc:  # not needed to show the records
            self.ctx.logger.info("namecheap.no_info", domain=domain, error=str(exc)[:200])

    # ------------------------------------------------------------------ what is known
    def _domain(self, name: str) -> Domain:
        """One of the domains of the account. Raises ValueError."""
        name = name.strip().lower().removesuffix(".")
        found = next((d for d in self._domains or [] if d.name == name), None)
        if found is None:
            raise ValueError(f"There is no domain {name[:80]} in the Namecheap account.")
        return found

    async def _chosen_mail(self, domain: str) -> str | None:
        entry = await self.ctx.store.get(f"mail:{domain}")
        return str(entry.value) if entry and entry.value in EMAIL_TYPES else None

    async def _state(self, domain: str) -> pages.Records:
        d = self._domain(domain)
        known = self._records.get(d.name)
        hosts, read_at = (known[0], known[1]) if known else (None, None)
        info = self._infos.get(d.name, (None, 0.0))[0]
        blocked = ""
        if not d.our_dns or (hosts and not hosts.our_dns):
            blocked = (
                f"{d.name} does not use Namecheap's DNS servers, so its records are elsewhere. "
                "They are only shown here."
            )
        elif d.expired or (info and info.status.lower() == "expired"):
            blocked = f"{d.name} has expired, so its records cannot be changed."
        elif info and not info.can_modify:
            blocked = "This Namecheap account may not change this domain."
        elif self._credentials() is None:
            blocked = "Set up the Namecheap API first."
        return pages.Records(
            domain=d.name,
            hosts=hosts.hosts if hosts else None,
            our_dns=d.our_dns,
            email_type=hosts.email_type if hosts else None,
            fingerprint=fingerprint(hosts) if hosts else "",
            read_at=read_at,
            problem=self._problems.get(d.name, ""),
            blocked=blocked,
        )

    def _busy(self) -> bool:
        return self._running > 0 or time.monotonic() - self._pressed < JUST

    def _progress(self) -> pages.Progress:
        s = self.ctx.settings()
        return pages.Progress(
            environment=str(s.get("environment") or "sandbox"),
            username=str(s.get("username") or ""),
            key_set=self.ctx.secret("api_key") is not None,
            client_ip=str(s.get("client_ip") or ""),
            tested=self._tested,
            suggested_ip=self._suggested_ip,
        )

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        if panel_id in ("steps", "connect"):
            p = self._progress()
            return pages.steps(p) if panel_id == "steps" else pages.connect(p)
        if panel_id == "account":
            p = self._progress()
            account = pages.Account(
                p.username, p.environment, p.client_ip, p.key_set, p.tested, self._paused()
            )
            return pages.account(account)
        if self._credentials() is None:
            return pages.not_set_up()
        self._in_background("", wait=DOMAINS_FRESH)
        busy = self._busy() or "" in self._reading
        if panel_id == "domains":
            counts = {d: pages.count_types(h.hosts) for d, (h, _) in self._records.items()}
            read = {d: at for d, (_, at) in self._records.items()}
            problem = self._problems.get("", "") or self._paused()
            now = datetime.now(UTC)
            return pages.domains(
                self._domains,
                counts,
                self._domains_read,
                problem,
                busy or bool(self._reading),  # also while one domain is read again
                now.date(),
                view.get(pages.DUE, ""),
                records_read=read,
                now=now,
            )
        if panel_id == "expiring":
            return pages.expiring(self._domains, datetime.now(UTC).date(), busy)
        try:
            if self._domains is None:
                text = "Reading the domains…" if busy else "The domains are not read yet."
                return pages.message(
                    text, reload_seconds=pages.READING_RELOAD if busy else pages.FAILED_RELOAD
                )
            r = await self._state(view.get("domain", ""))
            self._in_background(r.domain, wait=RECORDS_FRESH)
            busy = self._busy() or r.domain in self._reading
            if panel_id == "records":
                return pages.records(r, view, busy)
            if r.hosts is None:  # the mail needs them too
                return pages.not_read(r, busy)
            return pages.mail(r, await self._chosen_mail(r.domain), r.email_type)
        except ValueError as exc:
            return pages.message(str(exc), pages.WARNING)

    async def _read_state(self, domain: str) -> pages.Records:
        """With its records, also if they were not read yet. Raises ValueError."""
        r = await self._state(domain)
        self._in_background(r.domain, wait=RECORDS_FRESH)
        if r.hosts is None and (task := self._reading.get(r.domain)):
            await asyncio.wait([task], timeout=SHOW_TIME)
            r = await self._state(domain)
        if r.hosts is None:
            text = "The records of this domain are not read yet. Try again in a moment."
            raise ValueError(r.problem or text)
        return r

    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        if drawer_id == "connect":
            return pages.credentials(self._progress())
        self._client()  # set up?
        r = await self._read_state(view.get("domain", ""))
        if drawer_id == "add_record":
            return pages.add_record(r)
        if drawer_id == "mail":
            return pages.mail_choice(r, await self._chosen_mail(r.domain))
        return pages.record(r, self._record(r, view.get("record", "")))

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """Check what was entered. Changes at Namecheap are jobs."""
        try:
            if action == "connect":
                return await self._setup_step(action, params)
            r = await self._state(params.get("domain", ""))
            if action == "mail":
                choice = params.get("email_type", "")
                if choice not in EMAIL_TYPES or choice == "MXE":
                    raise ValueError("Choose one from the list.")
                await self.ctx.store.set(f"mail:{r.domain}", choice)
                return ActionResult(message=f"Saved how {r.domain} receives mail.")
            if r.blocked:
                raise ValueError(r.blocked)
            return await self._start_change(action, r, params)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

    @staticmethod
    def _record(r: pages.Records, wanted: str) -> Host:
        found = next((h for h in r.hosts or [] if key(h) == wanted), None)
        if found is None:
            raise ValueError("This record is no longer there. It may have changed.")
        return found

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """Check what comes from the browser. Changes at Namecheap are jobs."""
        try:
            if action in ("test", "use_ip"):
                return await self._setup_step(action, params)
            if action == "read":
                return self._read_now(params.get("domain", ""))
            if action == "setup":
                return ActionResult(message="", href=pages.SETUP)
            r = await self._state(params.get("domain", ""))
            if r.blocked:
                raise ValueError(r.blocked)
            return await self._start_change(action, r, params)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

    def _read_now(self, domain: str) -> ActionResult:
        what = self._domain(domain).name if domain else ""
        self._client()  # set up?
        self._blocked = None  # the user asks for it
        self._in_background(what, wait=0, forced=True)
        self._pressed = time.monotonic()
        return ActionResult(
            message=f"Reading {'the records of ' + what if what else 'the domains'}.",
            changed=False,
        )

    async def _start_change(
        self, action: str, r: pages.Records, params: Mapping[str, str]
    ) -> ActionResult:
        here = {"domain": r.domain, "expected": params.get("expected", "")}
        if action == "remove_many":
            chosen = [k for k in params.get("selected", params.get("records", "")).split("\n") if k]
            if not chosen:
                raise ValueError("Select at least one record.")
            if len(chosen) > MAX_SELECTED:
                raise ValueError(f"Select at most {MAX_SELECTED} records at once.")
            known = {key(h) for h in r.hosts or []}
            if any(k not in known for k in chosen):
                raise ValueError("Some of these are no longer there. Reload the page.")
            inputs: dict[str, Any] = {**here, "records": json.dumps(chosen)}
        else:
            inputs = {**here, **_entered(params, action)}
            # Checked now, so that the user sees a mistake right away. The job checks again.
            old = self._record(r, params.get("record", "")) if action == "edit" else None
            _new_host(r.domain, inputs, old)
        spec = self.manifest.action(action)
        assert spec is not None
        job = await self.ctx.start_job(action, [], inputs)
        self._pressed = time.monotonic()
        return ActionResult(message=f"{spec.name}: started for {r.domain}.", job_id=job)

    async def _setup_step(self, action: str, params: Mapping[str, str]) -> ActionResult:
        if action == "use_ip":
            ip = check_ip(params.get("ip", ""))
            await self.ctx.save_settings({"client_ip": ip})
            self._suggested_ip = ""
            return ActionResult(message=f"Majakka's address is {ip} now. Whitelist it, and test.")
        if action == "connect":
            environment = params.get("environment", "sandbox")
            if environment not in ENVIRONMENTS:
                raise ValueError("Environment: choose one from the list.")
            values = {
                "username": check_username(params.get("username", "")),
                "environment": environment,
            }
            if ip := params.get("client_ip", "").strip():
                values["client_ip"] = check_ip(ip)
            key_ = params.get("api_key", "").strip()
            if not key_ and self.ctx.secret("api_key") is None:
                raise ValueError("API key: enter the one that Namecheap gave you.")
            await self.ctx.save_settings(values)
            if key_:
                await self.ctx.save_setting_secret("api_key", key_)
            self._forget()
            if not self.ctx.settings().get("client_ip"):
                return ActionResult(message="Saved. Enter Majakka's public address too.")
            return ActionResult(message="Saved the credentials. Now press Test.")
        return await self._test()

    def _forget(self) -> None:
        """Other credentials may be for another account: what was read is not about it."""
        self._blocked, self._tested = None, None
        self._domains, self._domains_read = None, None
        self._records.clear()
        self._infos.clear()
        self._problems.clear()
        self._tried.clear()

    async def _test(self) -> ActionResult:
        client = self._client()
        now = datetime.now(UTC)
        try:
            found = await self._read_domains(client)
        except Exception as exc:  # noqa: BLE001 - that is the answer
            text = self._failed("", exc, client)
            advice = exc.advice() if isinstance(exc, ApiError) else ""
            seen = exc.address() if isinstance(exc, ApiError) else None
            if isinstance(exc, ApiError) and exc.number in IP_NOT_ALLOWED and seen:
                advice += f" Namecheap saw the calls come from {seen}."
            message = f"Namecheap refused: {text} {advice}".strip()
            self._tested = (False, message, now)
            return ActionResult(ok=False, message=message, persistent=True)
        self._suggested_ip = ""
        ours = sum(d.our_dns for d in found)
        env = ENVIRONMENTS.get(client.credentials.environment, "")
        message = (
            f"It works ({env}): {pages.count(len(found), 'domain', 'domains')}, "
            f"{ours} of them on Namecheap's DNS."
        )
        self._tested = (True, message, now)
        return ActionResult(message=message)

    # ------------------------------------------------------------------ jobs
    async def run_action(
        self, action: str, host: InventoryHost | None, inputs: dict[str, Any]
    ) -> ActionResult:
        self._running += 1
        try:
            client = self._client()
            if action == "read":
                return await self._read_job(client, str(inputs.get("domain") or ""))
            domain = str(inputs["domain"]).strip().lower().removesuffix(".")
            if self._domains is None or domain not in {d.name for d in self._domains}:
                await self._read_domains(client)
            domain = self._domain(domain).name
            async with self._locks.setdefault(domain, asyncio.Lock()):
                if action in ("read_records", "check_record", "compare_records"):
                    return await self._look(client, action, domain, inputs)
                return await self._change(client, action, domain, inputs)
        except Unsafe as exc:
            return ActionResult(ok=False, message=str(exc).split("\n\n")[0], output=str(exc))
        except Exception as exc:  # noqa: BLE001 - the job shows it
            return ActionResult(ok=False, message=_text(exc))
        finally:
            self._running -= 1

    async def _read_job(self, client: Client, domain: str) -> ActionResult:
        if not domain:
            found = await self._read_domains(client)
            return ActionResult(message=f"{pages.count(len(found), 'domain', 'domains')}.")
        found_hosts = await self._read_records(client, self._domain(domain).name)
        return ActionResult(message=f"{pages.count(len(found_hosts.hosts), 'record', 'records')}.")

    async def _look(
        self, client: Client, action: str, domain: str, inputs: dict[str, Any]
    ) -> ActionResult:
        """Read the records now, and say what is in them."""
        compared = action == "compare_records"
        wanted = compare.listed(domain, str(inputs["records"])) if compared else set()
        read = await self._read_records(client, domain)
        if not read.our_dns:  # an empty list would look as if they were missing
            raise ValueError(
                f"{domain} does not use Namecheap's DNS servers, so its records are not there."
            )
        found = compare.rows(read.hosts)
        if action == "read_records":
            message = f"{domain}: {pages.count(len(found), 'record', 'records')}."
            return ActionResult(message=message, output=compare.text(found))
        fails = inputs.get("must", True) is True
        if action == "check_record":
            type_, value = str(inputs["type"]), str(inputs.get("value") or "").strip()
            name = record_name(str(inputs.get("hostname") or ""), domain)
            if there := compare.matching(found, domain, name, type_, value):
                values = ", ".join(r[2] for r in there)
                message = f"There is {name} {type_} {values}."
                return ActionResult(message=message, output=compare.PRESENT, answer=True)
            others = compare.matching(found, domain, name, type_, "")
            now = f" It has {', '.join(r[2] for r in others)}." if others else ""
            message = f"{domain} has no record {f'{name} {type_} {value}'.strip()}.{now}"
            return ActionResult(ok=not fails, message=message, output=compare.MISSING, answer=False)
        lines = compare.differences(found, wanted, inputs.get("exact") is True)
        if not lines:
            return ActionResult(
                message=f"{domain} is as in the list.", output=compare.SAME, answer=True
            )
        number = pages.count(len(lines), "difference", "differences")
        return ActionResult(
            ok=not fails,
            message=f"{domain}: {number}. {lines[0]}",
            output="\n".join(lines),
            answer=False,
        )

    async def _change(
        self, client: Client, action: str, domain: str, inputs: dict[str, Any]
    ) -> ActionResult:
        if action == "add":
            new = _new_host(domain, inputs)
            edit = Edit("add", new=new)
            done = f"Added {new.name} {new.type} {new.address} to {domain}."
        elif action == "edit":
            old = _from_key(str(inputs["record"]))
            new = _new_host(domain, inputs, old)
            edit = Edit("edit", old=(str(inputs["record"]),), new=new)
            done = f"Changed {old.name} {old.type} to {new.name} {new.type} {new.address}."
        elif action == "remove":
            current = (await client.hosts(domain)).hosts
            wanted = _new_host(domain, {**inputs, "ttl": None, "mxpref": None})
            matching = [
                h
                for h in current
                if (h.name.lower(), h.type) == (wanted.name, wanted.type)
                and _same_value(h, wanted.address)
            ]
            if not matching:
                return ActionResult(
                    ok=False,
                    message=f"{domain} has no {wanted.type} record {wanted.name} "
                    f"{wanted.address[:200]}. Nothing was changed.",
                )
            edit = Edit("remove", old=tuple(key(h) for h in matching))
            done = f"Removed {wanted.name} {wanted.type} {wanted.address} from {domain}."
        else:
            chosen = json.loads(str(inputs["records"]))
            if not isinstance(chosen, list) or not all(isinstance(k, str) for k in chosen):
                raise ValueError("Records: not a list of records.")
            edit = Edit("remove", old=tuple(dict.fromkeys(chosen)))
            done = f"Removed {pages.count(len(edit.old), 'record', 'records')} from {domain}."
        try:
            changed = await change(
                client,
                domain,
                edit,
                expected=str(inputs.get("expected") or ""),
                chosen_mail=await self._chosen_mail(domain),
                switch_mail=bool(inputs.get("switch_mail")),
            )
        except Unsafe:
            self._tried.pop(domain, None)  # read it again for the page
            raise
        await self._keep(domain, changed.after)
        return ActionResult(message=done, output=changed.output())


# ------------------------------------------------------------------ helpers
def _number(text: str, label: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    if not (text.isascii() and text.isdecimal() and len(text) < 7):
        raise ValueError(f"{label}: enter a whole number.")
    return int(text)


def _entered(params: Mapping[str, str], action: str) -> dict[str, Any]:
    """What was entered in the form of a record, as inputs of a job. Raises ValueError."""
    found: dict[str, Any] = {
        "hostname": params.get("hostname", ""),
        "value": params.get("value", ""),
    }
    if action == "add":
        found["type"] = params.get("type", "")
        found["switch_mail"] = params.get("switch_mail") == "true"
    else:
        found["record"] = params.get("record", "")
    for name, label in (("ttl", "TTL"), ("mxpref", "Priority"), ("caa_flag", "Flag")):
        if (number := _number(params.get(name, ""), label)) is not None:
            found[name] = number
    if params.get("caa_tag"):
        found["caa_tag"] = params["caa_tag"]
    return found


def _from_key(text: str) -> Host:
    """The record that a key stands for. Raises ValueError."""
    try:
        name, type_, address, mxpref, ttl = json.loads(text)
        return Host(name=name, type=type_, address=address, mxpref=mxpref, ttl=ttl)
    except (ValueError, TypeError):
        raise ValueError("Record: not one that Majakka gave.") from None


def _new_host(domain: str, inputs: Mapping[str, Any], old: Host | None = None) -> Host:
    """The record that the inputs describe. ``old``: the one it replaces, whose type it keeps.
    Raises ValueError."""
    if old is None and "record" in inputs:
        old = _from_key(str(inputs["record"]))
    type_ = old.type if old else str(inputs.get("type", ""))
    mxpref = inputs.get("mxpref")
    return new_record(
        domain,
        name=str(inputs.get("hostname") or ""),
        type_=type_,
        value=str(inputs.get("value") or ""),
        ttl=inputs.get("ttl") if inputs.get("ttl") is not None else (old.ttl if old else None),
        mxpref=mxpref if mxpref is not None else (old.mxpref if old else 10),
        caa_flag=inputs.get("caa_flag"),
        caa_tag=str(inputs.get("caa_tag") or "issue"),
    )


def _same_value(h: Host, address: str) -> bool:
    """Whether a record has this value, as it was entered and checked."""
    if h.type in ("ALIAS", "CNAME", "MX", "NS"):
        return h.address.lower().removesuffix(".") == address.removesuffix(".")
    if h.type == "CAA":
        return " ".join(h.address.split()) == " ".join(address.split())
    return h.address == address


def _text(exc: Exception) -> str:
    """What went wrong, for the user."""
    if isinstance(exc, ApiError):
        advice = exc.advice()
        return f"{exc} {advice}".strip() if advice and advice not in str(exc) else str(exc)
    if isinstance(exc, TimeoutError):
        return "Namecheap did not answer in time."
    if isinstance(exc, ConnectionError | ValueError | Unsafe):
        return str(exc)
    # Not the text: a library could put a secret in it.
    return f"Something went wrong ({type(exc).__name__})."


PLUGIN = NamecheapPlugin
