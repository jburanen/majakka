"""Nginx Proxy Manager: view and manage proxy hosts, certificates and access lists over its API."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from majakka.core.models import Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    CertificateError,
    DrawerContent,
    DrawerSpec,
    FieldType,
    InputField,
    OSTypeSpec,
    PageSpec,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    RefreshSpec,
    Suggest,
    Suggestion,
    Text,
    UploadedFile,
    rows_of,
)

from . import certs, editing, pages
from .adding import FIELDS, check, new_host
from .api import (
    ACCESS_LISTS,
    CERTIFICATES,
    PORT,
    PROXY_HOSTS,
    REQUEST_TIMEOUT,
    SHOW_TIMEOUT,
    Api,
    ApiError,
    AuthError,
)
from .editing import nginx_problem
from .state import AccessList, Certificate, HostState, ProxyHost

OS_TYPE = "nginx_proxy_manager"
# Refresh the bearer token this long before it actually expires.
TOKEN_MARGIN = timedelta(minutes=10)
# Most things that one action can touch at once.
MAX_IDS = 500
# How long what a user entered for a DNS provider waits for its job, and a link for a download.
WAITS = timedelta(hours=1)
LINK_WAITS = timedelta(minutes=1)
AFTER_TIMEOUT = 6.0  # seconds to read the host again, once something was saved
NO_HOSTS = "No hosts to show. Add a host with the OS type Nginx Proxy Manager."

# Icon: two boxes (client · server) joined by a right arrow, representing a reverse proxy.
_ICON = '<path d="M2 8h7v8H2zM15 8h7v8h-7M9 12h6M13 10l2 2-2 2"/>'
# Logo for the OS type: same shape, in the NPM brand colour.
_LOGO = (
    '<path fill="#F4645F" d="M2 8h7v8H2z"/>'
    '<path fill="#F4645F" d="M15 8h7v8h-7z"/>'
    '<path fill="currentColor" d="M9 12h6M13 10l2 2-2 2"/>'
)



def _ids(label: str, suggest: bool = True) -> InputField:
    return InputField(
        name="ids",
        label=label,
        placeholder="1, 2, 3",
        required=True,
        help="Separated by commas.",
        max_length=4000,
        suggest=Suggest.PLUGIN if suggest else None,
        several=suggest,
    )


@dataclass(frozen=True, slots=True)
class _Dns:
    """What a user entered for a DNS challenge. Only in memory: the inputs of a job are stored."""

    host: str
    provider: str
    credentials: str = field(repr=False)
    propagation: int
    until: datetime


@dataclass(frozen=True, slots=True)
class _Download:
    host: str
    certificate: int
    name: str
    until: datetime


class NpmPlugin(Plugin):
    manifest = PluginManifest(
        id="npm",
        short_name="npm",
        long_name="Nginx Proxy Manager",
        icon=_ICON,
        version="0.3.0",
        author="Majakka contributors",
        capabilities=[Capability.PROXY],
        homepage="https://nginxproxymanager.com",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/npm",
        description="View and manage the proxy hosts, SSL certificates and access lists of Nginx "
        "Proxy Manager.",
        tier=PluginTier.CORE,
        api_version="9.17",
        uses_hosts=True,
        # Not along with the hosts: that is only for those with a service account.
        refresh=RefreshSpec(action="check", schedule="*/15 * * * *"),
        sidebar=True,
        os_types=[
            OSTypeSpec(
                id=OS_TYPE,
                label="Nginx Proxy Manager",
                description="Majakka connects to the Nginx Proxy Manager admin API over HTTPS.",
                transport="api",
                logo=_LOGO,
                fields=[
                    InputField(
                        name="port",
                        label="Admin port",
                        type=FieldType.NUMBER,
                        default=PORT,
                        min=1,
                        max=65535,
                        help="The port of the Nginx Proxy Manager admin interface (default 81).",
                    ),
                    InputField(
                        name="email",
                        label="Admin email",
                        required=True,
                        placeholder="admin@example.com",
                        help="The email address of the admin account.",
                    ),
                    InputField(
                        name="password",
                        label="Admin password",
                        type=FieldType.SECRET,
                        required=True,
                        help="The password of the admin account.",
                    ),
                ],
            )
        ],
        actions=[
            ActionSpec(
                short_name="check",
                name="Read proxy hosts and certificates",
                description="Read all proxy hosts, SSL certificates and access lists from Nginx "
                "Proxy Manager.",
                uses_hosts=True,
                workflow=True,
                reads_only=True,
                timeout_seconds=120,
            ),
            ActionSpec(
                short_name="add",
                name="Add a site",
                description="Add a proxy host to Nginx Proxy Manager, and turn it on.",
                uses_hosts=True,
                workflow=True,
                inputs=FIELDS,
                timeout_seconds=180,
            ),
            ActionSpec(
                short_name="enable",
                name="Enable proxy hosts",
                description="Enable one or more proxy hosts by their ID.",
                uses_hosts=True,
                workflow=True,
                inputs=[_ids("Proxy host IDs")],
                timeout_seconds=120,
            ),
            ActionSpec(
                short_name="disable",
                name="Disable proxy hosts",
                description="Disable one or more proxy hosts by their ID.",
                uses_hosts=True,
                workflow=True,
                inputs=[_ids("Proxy host IDs")],
                timeout_seconds=120,
            ),
            ActionSpec(
                short_name="delete",
                name="Delete proxy hosts",
                uses_hosts=True,
                inputs=[_ids("Proxy host IDs", suggest=False)],
                timeout_seconds=300,
            ),
            ActionSpec(short_name="save_host", name="Save a proxy host"),
            ActionSpec(short_name="logs", name="Show the log of a proxy host", reads_only=True),
            ActionSpec(
                short_name="request_cert",
                name="Request a certificate",
                description="From Let's Encrypt.",
                uses_hosts=True,
                inputs=[
                    InputField(name="domains", label="Domains", required=True, max_length=20_000),
                    InputField(
                        name="key_type",
                        label="Key",
                        type=FieldType.SELECT,
                        choices=pages.KEY_TYPES,
                        default="ecdsa",
                    ),
                    InputField(name="proxy_host", label="For proxy host", type=FieldType.NUMBER),
                    InputField(name="redirect", label="HTTP to HTTPS", type=FieldType.BOOL),
                    InputField(name="dns", label="DNS challenge", max_length=100),
                ],
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="renew",
                name="Renew certificates",
                description="Renew certificates of Let's Encrypt by their ID.",
                uses_hosts=True,
                workflow=True,
                inputs=[_ids("Certificate IDs")],
                timeout_seconds=3600,
            ),
            ActionSpec(
                short_name="delete_cert",
                name="Delete certificates",
                uses_hosts=True,
                inputs=[_ids("Certificate IDs", suggest=False)],
                timeout_seconds=900,
            ),
            ActionSpec(short_name="upload_cert", name="Upload a certificate"),
            ActionSpec(
                short_name="download",
                name="Download a certificate",
                description="With its private key.",
                reads_only=True,
            ),
            ActionSpec(short_name="save_access", name="Save an access list"),
            ActionSpec(
                short_name="delete_access",
                name="Delete access lists",
                uses_hosts=True,
                inputs=[_ids("Access list IDs", suggest=False)],
                timeout_seconds=300,
            ),
        ],
        drawers=[
            DrawerSpec(
                id="proxy_host",
                title="Proxy host",
                columns=2,
                actions=["save_host", "logs", "enable", "disable", "delete"],
            ),
            DrawerSpec(
                id="add_proxy_host", title="Add a proxy host", columns=2, actions=["save_host"]
            ),
            DrawerSpec(
                id="certificate",
                title="Certificate",
                actions=["renew", "download", "upload_cert", "delete_cert"],
            ),
            DrawerSpec(id="add_certificate", title="Add a certificate", actions=["request_cert"]),
            DrawerSpec(
                id="upload_certificate", title="Upload a certificate", actions=["upload_cert"]
            ),
            DrawerSpec(
                id="access_list", title="Access list", actions=["save_access", "delete_access"]
            ),
            DrawerSpec(id="add_access_list", title="Add an access list", actions=["save_access"]),
        ],
        pages=[PageSpec(id="logs", title="Logs of proxy host", about="name")],
        panels=[
            PanelSpec(
                id="overview",
                title="Nginx Proxy Manager",
                description="A ring of all proxy hosts, by their status: online, offline or "
                "disabled. Click a part to see only those.",
                min_width=260,
                width=4,
                height=2.5,
                refresh_seconds=30,
                actions=["check"],
                shares=[pages.STATUS, pages.SSL],
                kind="ring",
            ),
            PanelSpec(
                id="ssl",
                title="Proxy Hosts by SSL",
                description="A ring of all proxy hosts, by where their certificate comes from. "
                "Click a part to see only those.",
                min_width=260,
                width=4,
                height=2.5,
                refresh_seconds=30,
                actions=["check"],
                shares=[pages.STATUS, pages.SSL],
                kind="ring",
            ),
            PanelSpec(
                id="cert_status",
                title="Certificates by Status",
                description="A ring of all certificates: valid, expiring within 30 days, or "
                "expired. Click a part to see only those.",
                min_width=260,
                width=4,
                height=2.5,
                refresh_seconds=30,
                actions=["check"],
                shares=[pages.CERT_STATUS],
                kind="ring",
            ),
            PanelSpec(
                id="proxy_hosts",
                title="Proxy Hosts",
                description="All proxy hosts: where they go, their certificate, who gets in, and "
                "their status. Add, edit, enable, disable and delete them, and see their logs.",
                min_width=480,
                width=12,
                height=6,
                fit="height",
                refresh_seconds=30,
                actions=["check", "enable", "disable", "delete"],
                shares=[pages.STATUS, pages.SSL],
                kind="table",
            ),
            PanelSpec(
                id="certificates",
                title="Certificates",
                description="All SSL certificates, and when they expire. Request, upload, renew, "
                "download and delete them.",
                min_width=480,
                width=12,
                height=5,
                fit="height",
                refresh_seconds=30,
                actions=["check"],
                shares=[pages.CERT_STATUS],
                kind="table",
            ),
            PanelSpec(
                id="access_lists",
                title="Access Lists",
                description="Who gets in to the proxy hosts that use them: with a password, from "
                "certain addresses, or both.",
                min_width=480,
                width=12,
                height=4,
                fit="height",
                refresh_seconds=30,
                actions=["check"],
                kind="table",
            ),
            PanelSpec(
                id="log",
                title="Log",
                description="The end of a log of one proxy host.",
                page="logs",
                width=12,
                height=8,
                fit="window",
                actions=["logs"],
                kind="text",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, HostState] = {}  # Majakka host id → last state
        self._errors: dict[str, str] = {}  # host id → why the last read failed
        # Host id → the sign-in that a token is for, the token, and when it ends. Only in memory:
        # a token is a secret, which the cache is not for.
        self._tokens: dict[str, tuple[tuple[str, int, str], str, datetime]] = {}
        self._dns: dict[str, _Dns] = {}  # by what the job gets in place of it
        self._downloads: dict[str, _Download] = {}  # by the last part of their links

    # ------------------------------------------------------------------ lifecycle
    async def setup(self) -> None:
        for key in await self.ctx.cache.keys():
            kind, _, host_id = key.partition(":")
            if kind == "token":  # versions before 0.3.0 kept them here
                await self.ctx.cache.delete(key)
            if kind != "state":
                continue
            entry = await self.ctx.cache.get(key)
            if entry is None:
                continue
            try:
                self._states[host_id] = HostState.model_validate(entry.value)
            except ValueError:
                await self.ctx.cache.delete(key)

    def router(self) -> APIRouter:
        r = APIRouter()

        @r.get("/downloads/{link}", include_in_schema=False)
        async def download(link: str) -> Response:
            """Reading needs only the role read-only, and there is a private key in this file. So
            the link works once and not for long, and only operators can get one, from the drawer
            of the certificate."""
            return await self._send_download(link)

        return r

    # ------------------------------------------------------------------ helpers
    def _hosts(self) -> list[Host]:
        return sorted(
            [h for h in self.ctx.hosts() if h.os_type == OS_TYPE],
            key=lambda h: h.name.lower(),
        )

    def _state(self, host: Host) -> HostState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

    def _seen(self) -> list[pages.Seen]:
        return [pages.Seen(h, s) for h in self._hosts() if (s := self._state(h))]

    def _of(self, params: Mapping[str, str]) -> pages.Seen:
        """The host that a drawer or a button is about. Raises ValueError."""
        for seen in self._seen():
            if seen.host.id == params.get("host"):
                return seen
        raise ValueError("This host is not there any more, or was not read yet.")

    async def suggestions(self, action: str, field: str, hosts: Sequence[Host]) -> list[Suggestion]:
        states = [s for h in hosts if (s := self._state(h))]
        if field == "certificate":
            names = {c.nice_name or c.primary_domain: c for s in states for c in s.certificates}
            return [
                Suggestion(value="auto", label="One that is there for all of the domains"),
                *(
                    Suggestion(value=n[:1000], label=", ".join(c.domain_names)[:200])
                    for n, c in names.items()
                ),
            ]
        if action == "renew" and field == "ids":
            return [
                Suggestion(value=str(c.id), label=c.name[:200])
                for s in states
                for c in s.certificates
                if c.is_letsencrypt
            ]
        if field != "ids":
            return []
        return [
            Suggestion(value=str(p.id), label=", ".join(p.domain_names)[:200])
            for s in states
            for p in s.proxy_hosts
        ]

    # ------------------------------------------------------------------ connecting
    async def _get_token(self, host: Host) -> str:
        """A valid bearer token: the last one while it lasts, for the same address and account."""
        email = str(host.settings.get("email", ""))
        if not email:
            raise ApiError("No email address is set for this host.")
        account = (host.connection.address, _port(host), email)
        known = self._tokens.get(host.id)
        if known and known[0] == account and known[2] > datetime.now(UTC) + TOKEN_MARGIN:
            return known[1]
        password_ref = host.secret_refs.get("password")
        if not password_ref:
            raise ApiError("No password is set for this host.")
        password = self.ctx.secrets.get(password_ref).reveal()

        async with self.ctx.transports.open_api(host, port=_port(host)) as http:
            token_data = await Api(http).authenticate(email, password)

        try:
            expires = _utc(datetime.fromisoformat(token_data["expires"]))
        except ValueError:
            expires = datetime.now(UTC)  # unknown: use it only now
        self._tokens[host.id] = (account, token_data["token"], expires)
        return token_data["token"]

    @asynccontextmanager
    async def _api(self, host: Host) -> AsyncIterator[Api]:
        """An authenticated API connection to the host."""
        token = await self._get_token(host)
        async with self.ctx.transports.open_api(
            host,
            port=_port(host),
            headers={"Authorization": f"Bearer {token}"},
        ) as http:
            try:
                yield Api(http)
            except AuthError:
                self._tokens.pop(host.id, None)  # sign in again the next time
                raise

    # ------------------------------------------------------------------ reading
    async def _read_state(self, api: Api, host: Host) -> HostState:
        async def lists() -> list[dict[str, Any]]:
            try:
                return await api.access_lists()
            except ApiError as exc:
                if exc.status == 403:  # the account may not see them
                    return []
                raise

        proxy_hosts, certificates, access_lists = await asyncio.gather(
            api.proxy_hosts(), api.certificates(), lists()
        )
        state = HostState(
            address=host.connection.address,
            read_at=datetime.now(UTC),
            proxy_hosts=_parse_list(proxy_hosts, ProxyHost.read),
            certificates=_parse_list(certificates, Certificate.model_validate),
            access_lists=_parse_list(access_lists, AccessList.read),
        )
        self._states[host.id] = state
        self._errors.pop(host.id, None)
        try:
            await self.ctx.cache.set(f"state:{host.id}", state.model_dump(mode="json"))
        except ValueError as exc:
            self.ctx.logger.warning("npm.not_cached", host=host.id, error=str(exc))
        return state

    async def _read_after(
        self, api: Api, host: Host, limit: float | None = None
    ) -> HostState | None:
        """Read it again after a change. If that fails, the change was still made."""
        try:
            async with asyncio.timeout(limit):
                return await self._read_state(api, host)
        except Exception as exc:  # noqa: BLE001
            self._errors[host.id] = _text(exc)
            return None

    # ------------------------------------------------------------------ actions
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        if host is None or host.os_type != OS_TYPE:
            return ActionResult(
                ok=False, message="This host does not have the OS type Nginx Proxy Manager."
            )
        try:
            if action == "check":
                return await self._check(host)
            if action == "add":
                return await self._add(host, inputs)
            if action == "request_cert":
                return await self._request(host, inputs)
            if action in _EACH:
                return await self._each(host, action, inputs)
        except AuthError as exc:
            self._errors[host.id] = str(exc)
            return ActionResult(ok=False, message=_text(exc))
        except (ApiError, CertificateError, ConnectionError, TimeoutError) as exc:
            if action == "check":  # of others, the message is enough: the host can be read
                self._errors[host.id] = _text(exc)
            return ActionResult(ok=False, message=_text(exc))
        except Exception as exc:  # noqa: BLE001 - shown to the user
            msg = f"Something went wrong ({type(exc).__name__})."
            self._errors[host.id] = msg
            return ActionResult(ok=False, message=msg)
        raise ValueError(f"Unknown action: {action}")

    async def _check(self, host: Host) -> ActionResult:
        async with self._api(host) as api:
            state = await self._read_state(api, host)
        enabled = sum(1 for p in state.proxy_hosts if p.is_enabled)
        return ActionResult(
            message=f"{len(state.proxy_hosts)} proxy host(s), {enabled} enabled, "
            f"{len(state.certificates)} SSL certificate(s), "
            f"{len(state.access_lists)} access list(s)."
        )

    async def _add(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        try:
            site = check(inputs)
        except ValueError as exc:  # not a problem of the host
            return ActionResult(ok=False, message=str(exc))
        async with self._api(host) as api:
            state = await self._read_state(api, host)
            lists = await api.access_lists() if site.access else []
            try:
                spec = new_host(site, state, lists, datetime.now(UTC))
            except ValueError as exc:
                return ActionResult(ok=False, message=str(exc))
            made = await api.add_proxy_host(spec)
            await self._read_after(api, host)
        name = site.domains[0]
        if problem := nginx_problem(made):
            message = f"{name} was added, but nginx refuses it: {problem}"
            return ActionResult(ok=False, message=message)
        https = ", with HTTPS." if spec["certificate_id"] else ", with HTTP only."
        return ActionResult(message=f"{name} is there{https}")

    async def _each(self, host: Host, action: str, inputs: dict[str, Any]) -> ActionResult:
        """One action on each of the ids. One that fails does not stop the others."""
        what, verb = _EACH[action]
        try:
            ids = _parse_ids(str(inputs.get("ids", "")), what)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

        async with self._api(host) as api:
            do = {
                "enable": api.enable,
                "disable": api.disable,
                "renew": api.renew,
                "delete": lambda id: api.delete(PROXY_HOSTS, id),
                "delete_cert": lambda id: api.delete(CERTIFICATES, id, timeout=120),
                "delete_access": lambda id: api.delete(ACCESS_LISTS, id),
            }[action]
            wrong: dict[int, str] = {}
            for id in ids:
                try:
                    await do(id)
                except AuthError:
                    raise
                except (ApiError, ConnectionError) as exc:
                    wrong[id] = _text(exc)
            await self._read_after(api, host)

        if len(ids) == 1:
            said = wrong.get(ids[0]) or f"{what} {ids[0]}: {verb}."
            return ActionResult(ok=not wrong, message=said)
        return ActionResult(
            ok=not wrong,
            message=f"{len(ids) - len(wrong)} of {len(ids)} {what.lower()}s {verb}.",
            output="\n".join(f"{what} {i}: {e}" for i, e in wrong.items()),
        )

    async def _request(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        """A certificate of Let's Encrypt, and then put it on the proxy host that it is for."""
        dns: _Dns | None = None
        if link := inputs.get("dns"):
            dns = self._dns.pop(str(link), None)
            if dns is None or dns.host != host.id or dns.until < datetime.now(UTC):
                return ActionResult(
                    ok=False,
                    message="Majakka no longer has the credentials for the DNS provider, as it "
                    "does not store them. Request the certificate again.",
                )
        try:
            body = editing.certificate_request(
                str(inputs.get("domains", "")),
                str(inputs.get("key_type", "")),
                *((dns.provider, dns.credentials, dns.propagation) if dns else ()),
            )
        except editing.Wrong as exc:
            return ActionResult(ok=False, message=str(exc))
        names = ", ".join(body["domain_names"])[:300]
        async with self._api(host) as api:
            try:
                made = await api.create(CERTIFICATES, body, timeout=REQUEST_TIMEOUT)
            except ApiError as exc:
                # The results of a job are stored, and Certbot may repeat what it was given.
                said = _without(str(exc), dns.credentials) if dns else str(exc)
                return ActionResult(ok=False, message=said)
            if proxy := inputs.get("proxy_host"):
                secure = {
                    "certificate_id": made["id"],
                    "ssl_forced": inputs.get("redirect") is True,
                    "http2_support": True,
                }
                try:
                    await api.update(PROXY_HOSTS, int(proxy), secure)
                except (ApiError, ConnectionError) as exc:
                    await self._read_after(api, host)
                    return ActionResult(
                        ok=False,
                        message=f"The certificate for {names} is there, but the proxy host does "
                        f"not use it: {_text(exc)}",
                    )
            await self._read_after(api, host)
        return ActionResult(message=f"The certificate for {names} is there.")

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        hosts = self._hosts()
        if not hosts:
            return PanelContent(blocks=[Text(text=NO_HOSTS)])
        if panel_id == "log":
            return pages.logs(view, await self._log(view))
        seen = self._seen()
        several = len(hosts) > 1
        errors = [
            f"{h.name}: {e}" if several else e for h in hosts if (e := self._errors.get(h.id))
        ]
        if not seen:
            return pages.message(" ".join(errors) or pages.NO_DATA)
        if panel_id == "overview":
            return pages.proxy_ring(seen, pages.STATUS, view, errors)
        if panel_id == "ssl":
            return pages.proxy_ring(seen, pages.SSL, view)
        if panel_id == "cert_status":
            return pages.certificate_ring(seen)
        if panel_id == "proxy_hosts":
            return pages.proxy_hosts(seen, view)
        if panel_id == "certificates":
            return pages.certificates(seen, view)
        if panel_id == "access_lists":
            return pages.access_lists(seen)
        raise ValueError(f"Unknown panel: {panel_id}")

    async def _log(self, view: dict[str, str]) -> list[str] | str:
        """Read now: Majakka does not keep it. Or why that did not work."""
        now = pages.logs_view(view)
        try:
            seen = self._of(now)
            async with asyncio.timeout(SHOW_TIMEOUT), self._api(seen.host) as api:
                return await api.log(_id(now), now["channel"], int(now["lines"]), now["find"])
        except ApiError as exc:
            if exc.status == 404:
                return "This version of Nginx Proxy Manager does not show logs, or has none for it."
            return _text(exc)
        except (ConnectionError, TimeoutError, ValueError) as exc:
            return _text(exc)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        if action == "check":
            job = await self.ctx.start_job("check", self._hosts(), {})
            return ActionResult(message="Reading Nginx Proxy Manager…", job_id=job)
        if action == "logs":
            return ActionResult(message="", changed=False, view=pages.logs_view(params))
        if action not in ("enable", "disable", "delete"):
            raise ValueError(f"Unknown action: {action}")
        there = {pages.key_of(s, p): (s.host, p.id) for s, p in pages.proxies(self._seen())}
        keys = [k for k in params.get("selected", "").split("\n") if k]
        if not keys:
            return ActionResult(ok=False, message="Choose at least one proxy host.")
        if any(k not in there for k in keys):
            return ActionResult(
                ok=False, message="Some of these are no longer there. Reload the page."
            )
        ids: dict[str, tuple[Host, list[int]]] = {}
        for host, id in (there[k] for k in keys):
            ids.setdefault(host.id, (host, []))[1].append(id)
        jobs = [
            await self.ctx.start_job(action, [host], {"ids": ",".join(map(str, found))})
            for host, found in ids.values()
        ]
        return ActionResult(
            message=f"{_DOING[action]} {len(keys)} proxy host(s)…",
            job_id=jobs[0] if len(jobs) == 1 else None,
        )

    # ------------------------------------------------------------------ drawers
    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        """What is changed is read now, so that it is not what it was a while ago."""
        seen = self._of(view)
        if drawer_id == "add_proxy_host":
            return pages.proxy_host(seen, None)
        if drawer_id == "add_access_list":
            return pages.access_list(seen, None)
        if drawer_id == "upload_certificate":
            return pages.upload_certificate(seen)
        if drawer_id == "certificate":
            return pages.certificate(seen, _certificate(seen, _id(view)))
        try:
            async with asyncio.timeout(SHOW_TIMEOUT), self._api(seen.host) as api:
                if drawer_id == "proxy_host":
                    return pages.proxy_host(seen, await api.get(PROXY_HOSTS, _id(view)))
                if drawer_id == "access_list":
                    return pages.access_list(seen, await _access_list(api, _id(view)))
                if drawer_id == "add_certificate":
                    try:
                        providers = await api.dns_providers()
                    except ApiError as exc:
                        if exc.status not in (400, 404):  # an older version has no such list
                            raise
                        providers = {}
                    return pages.add_certificate(seen, providers)
        except (ApiError, ConnectionError, TimeoutError) as exc:
            raise ValueError(_text(exc)) from exc
        raise ValueError(f"Unknown drawer: {drawer_id}")

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        return await self._drawer(action, params, [])

    async def drawer_upload(
        self, drawer_id: str, action: str, params: dict[str, str], files: Sequence[UploadedFile]
    ) -> ActionResult:
        return await self._drawer(action, params, [f.data for f in files])

    async def _drawer(
        self, action: str, params: dict[str, str], files: Sequence[bytes]
    ) -> ActionResult:
        try:
            seen = self._of(params)
            if action == "save_host":
                return await self._save_host(seen, params)
            if action == "save_access":
                return await self._save_access(seen, params)
            if action == "upload_cert":
                return await self._upload(seen, params, files)
            if action == "request_cert":
                return await self._press_request(seen, params)
            if action == "download":
                return self._press_download(seen, _certificate(seen, _id(params)))
            if action in ("enable", "disable", "logs"):
                return await self._leave_host(seen, action, params)
            if action in _EACH:
                return await self._start(seen.host, action, _id(params))
        except editing.Wrong as exc:
            return ActionResult(ok=False, message="", errors=exc.fields)
        except (ApiError, ConnectionError, TimeoutError, ValueError) as exc:
            return ActionResult(ok=False, message=_text(exc))
        raise ValueError(f"Unknown action: {action}")

    async def _start(self, host: Host, action: str, id: int) -> ActionResult:
        job = await self.ctx.start_job(action, [host], {"ids": str(id)})
        what = _EACH[action][0].lower()
        return ActionResult(message=f"{_DOING[action]} the {what}…", job_id=job)

    # ---------------------------------------------------------- proxy hosts
    async def _changes(
        self, api: Api, seen: pages.Seen, params: dict[str, str]
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        """A proxy host as it is now, what the user changed, and whether they want a new
        certificate. Raises editing.Wrong, or ValueError if someone else changed it meanwhile."""
        item = await api.get(PROXY_HOSTS, _id(params))
        _same(item, params)
        rows = rows_of(params, pages.LOCATIONS)
        return item, *editing.proxy_host(params, rows, item, *_choices(seen))

    async def _leave_host(
        self, seen: pages.Seen, action: str, params: dict[str, str]
    ) -> ActionResult:
        """These buttons are beside Save, so what was entered must not be lost."""
        async with self._api(seen.host) as api:
            _, changed, request = await self._changes(api, seen, params)
        if changed or request:
            raise ValueError("Save your changes first.")
        if action != "logs":
            return await self._start(seen.host, action, _id(params))
        p = next((p for p in seen.state.proxy_hosts if p.id == _id(params)), None)
        if p is None:
            raise ValueError("This proxy host was added after the last read. Read the host again.")
        return ActionResult(message="", changed=False, href=pages.logs_href(seen, p))

    async def _save_host(self, seen: pages.Seen, params: dict[str, str]) -> ActionResult:
        host = seen.host
        async with self._api(host) as api:
            if params.get("item"):
                item, body, request = await self._changes(api, seen, params)
                id, name = int(item["id"]), _first(body, item)
                domains = body.get("domain_names") or item.get("domain_names") or []
                if not body and not request:
                    return ActionResult(message="Nothing was changed.", changed=False)
                if body:
                    await api.update(PROXY_HOSTS, id, body)
            else:
                rows = rows_of(params, pages.LOCATIONS)
                body, request = editing.proxy_host(params, rows, None, *_choices(seen))
                made = await api.create(PROXY_HOSTS, body)
                id, name = int(made["id"]), _first(body, body)
                domains = body["domain_names"]
            state = await self._read_after(api, host, AFTER_TIMEOUT)
        problem = next((p.problem for p in state.proxy_hosts if p.id == id), "") if state else ""
        if problem:
            return ActionResult(
                message=f"{name} was saved, but nginx refuses it: {problem}", persistent=True
            )
        if not request:
            return ActionResult(message=f"{name} was saved.")
        inputs = {
            "domains": ", ".join(domains),
            "key_type": "ecdsa",
            "proxy_host": id,
            "redirect": params.get("ssl_forced") == "true",
        }
        job = await self.ctx.start_job("request_cert", [host], inputs)
        return ActionResult(message=f"{name} was saved. Requesting its certificate…", job_id=job)

    # ---------------------------------------------------------- access lists
    async def _save_access(self, seen: pages.Seen, params: dict[str, str]) -> ActionResult:
        users, rules = rows_of(params, pages.USERS), rows_of(params, pages.RULES)
        async with self._api(seen.host) as api:
            if params.get("item"):
                item = await _access_list(api, _id(params))
                _same(item, params)
                body = editing.access_list(params, users, rules, item)
                if not body:
                    return ActionResult(message="Nothing was changed.", changed=False)
                await api.update(ACCESS_LISTS, int(item["id"]), body)
            else:
                body = editing.access_list(params, users, rules, None)
                await api.create(ACCESS_LISTS, body)
            await self._read_after(api, seen.host, AFTER_TIMEOUT)
        return ActionResult(message="The access list was saved.")

    # ---------------------------------------------------------- certificates
    async def _press_request(self, seen: pages.Seen, params: dict[str, str]) -> ActionResult:
        """Everything is checked here, where the user can still correct it. The credentials stay in
        memory, as the inputs of a job are stored."""
        provider = params.get("provider") or editing.HTTP
        credentials = "\n".join(r[0] or "" for r in rows_of(params, pages.CREDENTIALS))
        seconds = params.get("propagation", "").strip()
        if seconds and not (seconds.isascii() and seconds.isdecimal() and int(seconds) <= 400):
            raise editing.Wrong({"propagation": "Enter a number of seconds, up to 400."})
        body = editing.certificate_request(
            params.get("domains", ""), params.get("key_type", ""), provider, credentials
        )
        inputs: dict[str, Any] = {
            "domains": ", ".join(body["domain_names"]),
            "key_type": body["meta"]["key_type"],
        }
        if provider != editing.HTTP:
            now = datetime.now(UTC)
            self._dns = {k: d for k, d in self._dns.items() if d.until > now}
            link = secrets.token_urlsafe(24)
            self._dns[link] = _Dns(
                seen.host.id, provider, credentials, int(seconds or 0), now + WAITS
            )
            inputs["dns"] = link
        job = await self.ctx.start_job("request_cert", [seen.host], inputs)
        return ActionResult(message="Requesting the certificate…", job_id=job)

    async def _upload(
        self, seen: pages.Seen, params: dict[str, str], given: Sequence[bytes]
    ) -> ActionResult:
        """A new certificate, or other files for one that is there."""
        if not given:
            raise editing.Wrong({"files": "Choose the files."})
        try:
            files = await asyncio.to_thread(certs.read_upload, given)
        except ValueError as exc:
            raise editing.Wrong({"files": str(exc)}) from exc
        name = " ".join(params.get("name", "").split())
        old = _certificate(seen, _id(params)) if params.get("item") else None
        if old and old.is_letsencrypt:
            raise ValueError("Nginx Proxy Manager gets this one from Let's Encrypt.")
        if not old and not name:
            raise editing.Wrong({"name": "Enter a name."})
        async with self._api(seen.host) as api:
            await api.validate(files)
            if old:
                await api.upload(old.id, files)
            else:
                body = {"provider": "other", "nice_name": name}
                id = int((await api.create(CERTIFICATES, body))["id"])
                try:
                    await api.upload(id, files)
                except (ApiError, ConnectionError):
                    await api.delete(CERTIFICATES, id)  # it is empty
                    raise
            await self._read_after(api, seen.host, AFTER_TIMEOUT)
        return ActionResult(message=f"The certificate {old.name if old else name} was uploaded.")

    def _press_download(self, seen: pages.Seen, c: Certificate) -> ActionResult:
        if not c.is_letsencrypt:
            raise ValueError("Nginx Proxy Manager only gives certificates of Let's Encrypt.")
        now = datetime.now(UTC)
        self._downloads = {k: d for k, d in self._downloads.items() if d.until > now}
        link = secrets.token_urlsafe(32)
        self._downloads[link] = _Download(seen.host.id, c.id, c.name, now + LINK_WAITS)
        return ActionResult(message="", changed=False, href=f"/api/plugins/npm/downloads/{link}")

    async def _send_download(self, link: str) -> Response:
        found = self._downloads.pop(link, None)
        host = next((h for h in self._hosts() if found and h.id == found.host), None)
        if found is None or host is None or found.until < datetime.now(UTC):
            raise HTTPException(404, "This link was used already, or is too old.")
        try:
            async with self._api(host) as api:
                data = await api.download(found.certificate)
        except (ApiError, ConnectionError, TimeoutError) as exc:
            raise HTTPException(502, _text(exc)) from exc
        name = re.sub(r"[^A-Za-z0-9.-]+", "_", found.name).strip("._")[:100] or "certificate"
        return Response(
            data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{name}.zip"',
                "Cache-Control": "no-store",
            },
        )


PLUGIN = NpmPlugin

# The actions that do the same with each of some ids: what those are of, and what was done.
_EACH = {
    "enable": ("Proxy host", "enabled"),
    "disable": ("Proxy host", "disabled"),
    "delete": ("Proxy host", "deleted"),
    "renew": ("Certificate", "renewed"),
    "delete_cert": ("Certificate", "deleted"),
    "delete_access": ("Access list", "deleted"),
}
_DOING = {
    "enable": "Enabling",
    "disable": "Disabling",
    "delete": "Deleting",
    "renew": "Renewing",
    "delete_cert": "Deleting",
    "delete_access": "Deleting",
}


# ------------------------------------------------------------------ helpers
def _id(params: Mapping[str, str]) -> int:
    text = params.get("item", "")
    if not re.fullmatch(r"[1-9][0-9]{0,8}", text, re.ASCII):
        raise ValueError("This is not there. Reload the page.")
    return int(text)


def _certificate(seen: pages.Seen, id: int) -> Certificate:
    if (c := seen.certificate(id)) is None:
        raise ValueError("This certificate is not there any more. Read the host again.")
    return c


async def _access_list(api: Api, id: int) -> dict[str, Any]:
    """As it is now. Without its users and rules, a save could take them away: then not at all."""
    found = next((x for x in await api.access_lists(SHOW_TIMEOUT) if x.get("id") == id), None)
    if found is None:
        raise ValueError("This access list is not there any more. Read the host again.")
    if not isinstance(found.get("items"), list) or not isinstance(found.get("clients"), list):
        raise ValueError("Nginx Proxy Manager did not say what is in this access list.")
    return found


def _same(item: Mapping[str, Any], params: Mapping[str, str]) -> None:
    if str(item.get("modified_on") or "") != params.get("seen", ""):
        raise ValueError("This was changed meanwhile. Close this and open it again.")


def _choices(seen: pages.Seen) -> tuple[set[int], set[int]]:
    """The certificates and the access lists that there are."""
    return {c.id for c in seen.state.certificates}, {a.id for a in seen.state.access_lists}


def _first(body: Mapping[str, Any], item: Mapping[str, Any]) -> str:
    return str((body.get("domain_names") or item.get("domain_names") or ["The proxy host"])[0])


def _without(text: str, credentials: str) -> str:
    """Without any value in these credentials, which are lines such as name=value."""
    for line in credentials.splitlines():
        for secret in (line.strip(), line.partition("=")[2].strip()):
            if len(secret) > 3:
                text = text.replace(secret, "***")
    return text


def _port(host: Host) -> int:
    return int(host.settings.get("port", PORT))


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _parse_list[M: BaseModel](
    raw: list[dict[str, Any]], read: Callable[[dict[str, Any]], M]
) -> list[M]:
    result: list[M] = []
    for item in raw:
        try:
            result.append(read(item))
        except (KeyError, ValueError):
            pass
    return result


def _parse_ids(text: str, what: str = "Proxy host") -> list[int]:
    """Parse a comma-or-space-separated list of IDs. Raises ValueError."""
    parts = [p for p in re.split(r"[\s,]+", text) if p]
    if not parts:
        raise ValueError(f"Enter at least one {what.lower()} ID.")
    bad = [p for p in parts if not re.fullmatch(r"[1-9][0-9]{0,8}", p)]
    if bad:
        raise ValueError(f"Not a {what.lower()} ID: {bad[0][:40]}.")
    if len(parts) > MAX_IDS:
        raise ValueError(f"Choose no more than {MAX_IDS} at once.")
    return list(dict.fromkeys(map(int, parts)))


def _text(exc: Exception) -> str:
    if isinstance(exc, AuthError):
        return f"{exc} Check the email and password on the host settings."
    if isinstance(exc, CertificateError):
        return "The host has an untrusted certificate. Use a certificate from a trusted authority."
    if isinstance(exc, TimeoutError):
        return "The host did not answer in time."
    if isinstance(exc, ApiError | ConnectionError | OSError | ValueError):
        return str(exc)
    return f"Something went wrong ({type(exc).__name__})."
