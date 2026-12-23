"""Nginx Proxy Manager: view and manage proxy hosts and SSL certificates over its API."""

from __future__ import annotations

import asyncio
import re
<<<<<<< HEAD
from collections.abc import AsyncIterator, Sequence
=======
from collections import Counter
from collections.abc import AsyncIterator
>>>>>>> 3fba130 (feat(core,npm): Refresh next to the page title, token only in memory (0.1.89))
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
<<<<<<< HEAD
    Buttons,
    Capability,
=======
>>>>>>> 3fba130 (feat(core,npm): Refresh next to the page title, token only in memory (0.1.89))
    Cell,
    CertificateError,
    FieldType,
    InputField,
    OSTypeSpec,
    PanelContent,
    PanelSpec,
    Pick,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    RefreshSpec,
    Stat,
    Stats,
    Suggest,
    Suggestion,
    Table,
    Text,
)

from .adding import FIELDS, check, new_host, nginx_problem
from .api import PORT, Api, ApiError, AuthError
from .state import Certificate, HostState, ProxyHost

OS_TYPE = "nginx_proxy_manager"
# How long before expiry to consider a certificate "expiring soon".
EXPIRY_SOON = timedelta(days=30)
# Refresh the bearer token this long before it actually expires.
TOKEN_MARGIN = timedelta(minutes=10)
# Most proxy host IDs that one action can touch at once.
MAX_IDS = 500
# Separator between proxy host ID and Majakka host name in table row keys.
_ON = " on "
NO_DATA = "No data yet. Use Refresh, next to the title of the page of Nginx Proxy Manager."

# Icon: two boxes (client · server) joined by a right arrow, representing a reverse proxy.
_ICON = '<path d="M2 8h7v8H2zM15 8h7v8h-7M9 12h6M13 10l2 2-2 2"/>'
# Logo for the OS type: same shape, in the NPM brand colour.
_LOGO = (
    '<path fill="#F4645F" d="M2 8h7v8H2z"/>'
    '<path fill="#F4645F" d="M15 8h7v8h-7z"/>'
    '<path fill="currentColor" d="M9 12h6M13 10l2 2-2 2"/>'
)


class NpmPlugin(Plugin):
    manifest = PluginManifest(
        id="npm",
        short_name="npm",
        long_name="Nginx Proxy Manager",
        icon=_ICON,
<<<<<<< HEAD
        version="0.2.0",
=======
        version="0.1.1",
>>>>>>> 3fba130 (feat(core,npm): Refresh next to the page title, token only in memory (0.1.89))
        author="Majakka contributors",
        capabilities=[Capability.PROXY],
        homepage="https://nginxproxymanager.com",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/npm",
        description="View and manage the proxy hosts and SSL certificates of Nginx Proxy Manager.",
        tier=PluginTier.CORE,
<<<<<<< HEAD
        api_version="9.7",
=======
        api_version="7.21",
>>>>>>> 3fba130 (feat(core,npm): Refresh next to the page title, token only in memory (0.1.89))
        uses_hosts=True,
        # Not along with the hosts: that is only for those with a service account.
        refresh=RefreshSpec(action="check", schedule="*/15 * * * *", button=True),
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
                description="Read all proxy hosts and SSL certificates from Nginx Proxy Manager.",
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
                inputs=[
                    InputField(
                        name="ids",
                        label="Proxy host IDs",
                        placeholder="1, 2, 3",
                        required=True,
                        help="Separated by commas.",
                        max_length=4000,
                        suggest=Suggest.PLUGIN,
                        several=True,
                    )
                ],
                timeout_seconds=120,
            ),
            ActionSpec(
                short_name="disable",
                name="Disable proxy hosts",
                description="Disable one or more proxy hosts by their ID.",
                uses_hosts=True,
                workflow=True,
                inputs=[
                    InputField(
                        name="ids",
                        label="Proxy host IDs",
                        placeholder="1, 2, 3",
                        required=True,
                        help="Separated by commas.",
                        max_length=4000,
                        suggest=Suggest.PLUGIN,
                        several=True,
                    )
                ],
                timeout_seconds=120,
            ),
        ],
        panels=[
            PanelSpec(
                id="overview",
                title="Nginx Proxy Manager",
                description="Total proxy hosts, how many are enabled, and SSL certificate status.",
                width=4,
                height=3,
                refresh_seconds=30,
                kind="glance",
            ),
            PanelSpec(
                id="proxy_hosts",
                title="Proxy hosts",
                description="All proxy hosts across the chosen Nginx Proxy Manager instances, "
                "with their status, forward targets and SSL certificates. Select rows to enable "
                "or disable them.",
                min_width=480,
                width=8,
                height=6,
                refresh_seconds=30,
                actions=["enable", "disable"],
                kind="table",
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
        self._reading: Counter[str] = Counter()  # host id → actions that run now

    # ------------------------------------------------------------------ lifecycle
    async def setup(self) -> None:
        for key in await self.ctx.cache.keys():
            kind, _, host_id = key.partition(":")
            if kind == "token":  # versions before 0.1.1 kept them here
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

    # ------------------------------------------------------------------ helpers
    def _hosts(self) -> list[Host]:
        return sorted(
            [h for h in self.ctx.hosts() if h.os_type == OS_TYPE],
            key=lambda h: h.name.lower(),
        )

    def _state(self, host: Host) -> HostState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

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
        proxy_hosts_raw, certs_raw = await asyncio.gather(
            api.proxy_hosts(),
            api.certificates(),
        )
        proxy_hosts = _parse_list(proxy_hosts_raw, ProxyHost)
        certs = _parse_list(certs_raw, Certificate)
        state = HostState(
            address=host.connection.address,
            read_at=datetime.now(UTC),
            proxy_hosts=proxy_hosts,
            certificates=certs,
        )
        self._states[host.id] = state
        self._errors.pop(host.id, None)
        try:
            await self.ctx.cache.set(f"state:{host.id}", state.model_dump(mode="json"))
        except ValueError as exc:
            self.ctx.logger.warning("npm.not_cached", host=host.id, error=str(exc))
        return state

    # ------------------------------------------------------------------ actions
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # all actions use hosts
        if host.os_type != OS_TYPE:
            return ActionResult(
                ok=False, message="This host does not have the OS type Nginx Proxy Manager."
            )
        self._reading[host.id] += 1
        try:
            if action == "check":
                return await self._check(host)
            if action == "add":
                return await self._add(host, inputs)
            if action in ("enable", "disable"):
                return await self._enable_disable(host, action, inputs)
        except AuthError as exc:
            self._errors[host.id] = str(exc)
            return ActionResult(ok=False, message=str(exc))
        except (ApiError, CertificateError, ConnectionError, TimeoutError) as exc:
            self._errors[host.id] = _text(exc)
            return ActionResult(ok=False, message=_text(exc))
        except Exception as exc:  # noqa: BLE001 - shown to the user
            msg = f"Something went wrong ({type(exc).__name__})."
            self._errors[host.id] = msg
            return ActionResult(ok=False, message=msg)
        finally:
            self._reading[host.id] -= 1
        raise ValueError(f"Unknown action: {action}")

    async def _check(self, host: Host) -> ActionResult:
        async with self._api(host) as api:
            state = await self._read_state(api, host)
        enabled = sum(1 for p in state.proxy_hosts if p.is_enabled)
        return ActionResult(
            message=f"{len(state.proxy_hosts)} proxy host(s), {enabled} enabled, "
            f"{len(state.certificates)} SSL certificate(s)."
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
            try:
                await self._read_state(api, host)
            except Exception as exc:  # noqa: BLE001 - it was added
                self._errors[host.id] = _text(exc)
        name = site.domains[0]
        if problem := nginx_problem(made):
            message = f"{name} was added, but nginx refuses it: {problem}"
            return ActionResult(ok=False, message=message)
        https = ", with HTTPS." if spec["certificate_id"] else ", with HTTP only."
        return ActionResult(message=f"{name} is there{https}")

    async def _enable_disable(
        self, host: Host, action: str, inputs: dict[str, Any]
    ) -> ActionResult:
        try:
            ids = _parse_ids(str(inputs.get("ids", "")))
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))

        async with self._api(host) as api:
            verb_fn = api.enable if action == "enable" else api.disable
            results: list[tuple[int, bool, str]] = []
            for proxy_id in ids:
                try:
                    await verb_fn(proxy_id)
                    results.append((proxy_id, True, ""))
                except ApiError as exc:
                    results.append((proxy_id, False, str(exc)))

            try:
                await self._read_state(api, host)
            except Exception as exc:  # noqa: BLE001 - what was done still counts
                self._errors[host.id] = _text(exc)

        done = sum(1 for _, ok, _ in results if ok)
        verb = "enabled" if action == "enable" else "disabled"

        if len(ids) == 1:
            _, ok, err = results[0]
            return ActionResult(ok=ok, message=err or f"Proxy host {ids[0]}: {verb}.")

        errors = [f"Proxy host {i}: {e}" for i, _, e in results if e]
        return ActionResult(
            ok=done == len(ids),
            message=f"{done} of {len(ids)} proxy host(s) {verb}.",
            output="\n".join(errors) if errors else "",
        )

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        hosts = self._hosts()
        if not hosts:
            return PanelContent(
                blocks=[
                    Text(text="No hosts to show. Add a host with the OS type Nginx Proxy Manager.")
                ]
            )
        if panel_id == "overview":
            content = self._overview(hosts)
        else:
            content = self._proxy_hosts_panel(hosts)
        if any(self._reading[h.id] for h in hosts):  # follow a refresh until it is done
            content.reload_seconds = 2
        return content

    def _overview(self, hosts: list[Host]) -> PanelContent:
        all_proxies: list[ProxyHost] = []
        all_certs: list[Certificate] = []
        for host in hosts:
            state = self._state(host)
            if state:
                all_proxies.extend(state.proxy_hosts)
                all_certs.extend(state.certificates)

        enabled = sum(1 for p in all_proxies if p.is_enabled)
        disabled = len(all_proxies) - enabled
        with_ssl = sum(1 for p in all_proxies if p.has_ssl)

        now = datetime.now(UTC)
        expired = sum(1 for c in all_certs if c.expires_on and _utc(c.expires_on) < now)
        expiring_soon = sum(
            1 for c in all_certs if c.expires_on and now <= _utc(c.expires_on) < now + EXPIRY_SOON
        )

        stats: list[Stat] = [
            Stat(label="Proxy hosts", value=len(all_proxies)),
            Stat(
                label="Enabled",
                value=enabled,
                status=HealthStatus.OK if enabled else None,
            ),
        ]
        if disabled:
            stats.append(Stat(label="Disabled", value=disabled))
        stats.append(Stat(label="With SSL", value=with_ssl))
        if expired:
            stats.append(Stat(label="Expired", value=expired, status=HealthStatus.CRITICAL))
        elif expiring_soon:
            stats.append(
                Stat(label="Expiring soon", value=expiring_soon, status=HealthStatus.WARNING)
            )

        blocks: list[Any] = []
        if not all_proxies:
            blocks.append(Text(text=NO_DATA))
        else:
            blocks.append(Stats(items=stats))

        # Show per-host errors if any
        for host in hosts:
            if err := self._errors.get(host.id):
                label = host.name if len(hosts) > 1 else ""
                prefix = f"{label}: " if label else ""
                blocks.append(Text(text=f"{prefix}{err}", status=HealthStatus.CRITICAL))

        return PanelContent(blocks=blocks)

    def _proxy_hosts_panel(self, hosts: list[Host]) -> PanelContent:
        rows: list[list[Any]] = []
        keys: list[str] = []
        disabled_keys: list[str] = []

        for host in hosts:
            state = self._state(host)
            if not state:
                continue
            certs_by_id = {c.id: c for c in state.certificates}
            for proxy in sorted(state.proxy_hosts, key=lambda p: p.primary_domain.lower()):
                key = f"{proxy.id}{_ON}{host.name}"
                status = HealthStatus.OK if proxy.is_enabled else HealthStatus.UNKNOWN
                cert = certs_by_id.get(proxy.certificate_id) if proxy.has_ssl else None
                ssl_label = cert.provider_label if cert else ("SSL" if proxy.has_ssl else "None")

                domains = ", ".join(proxy.domain_names[:2])
                if len(proxy.domain_names) > 2:
                    domains += f" +{len(proxy.domain_names) - 2}"

                rows.append(
                    [
                        Cell(
                            text="Enabled" if proxy.is_enabled else "Disabled",
                            status=status,
                            dot=True,
                        ),
                        domains or proxy.primary_domain,
                        proxy.forward_target,
                        ssl_label,
                        host.name,
                    ]
                )
                keys.append(key)
                if not proxy.is_enabled:
                    disabled_keys.append(key)

        if not rows:
            return PanelContent(blocks=[Text(text=NO_DATA)])

        picks = (
            [Pick(name="disabled", label="All disabled", keys=disabled_keys)]
            if disabled_keys
            else []
        )

        table = Table(
            columns=["", "Domain", "Forward", "SSL", "Host"],
            fixed=["SSL", "Host"],
            rows=rows,
            keys=keys,
            search=True,
            page_size=50,
            select=[
                Button(
                    action="enable",
                    label="Enable",
                    icon="power",
                    confirm="Enable the selected proxy hosts?",
                ),
                Button(
                    action="disable",
                    label="Disable",
                    icon="stop",
                    confirm="Disable the selected proxy hosts?",
                ),
            ],
            picks=picks,
        )
        return PanelContent(blocks=[table])

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        hosts = self._hosts()

        if action in ("enable", "disable"):
            try:
                chosen = _parse_selected(params.get("selected", ""), hosts)
            except ValueError as exc:
                return ActionResult(ok=False, message=str(exc))
            if not chosen:
                return ActionResult(ok=False, message="Choose at least one proxy host.")

            jobs = [
                await self.ctx.start_job(action, [host], {"ids": ",".join(map(str, ids))})
                for host, ids in chosen
            ]
            verb = "Enabling" if action == "enable" else "Disabling"
            total = sum(len(ids) for _, ids in chosen)
            if len(jobs) == 1:
                return ActionResult(
                    message=f"{verb} {total} proxy host(s) on {chosen[0][0].name}…",
                    job_id=jobs[0],
                )
            return ActionResult(message=f"{verb} {total} proxy host(s) across {len(jobs)} hosts…")

        raise NotImplementedError


PLUGIN = NpmPlugin


# ------------------------------------------------------------------ helpers
def _port(host: Host) -> int:
    return int(host.settings.get("port", PORT))


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _parse_list[M: BaseModel](raw: list[dict[str, Any]], model: type[M]) -> list[M]:
    result: list[M] = []
    for item in raw:
        try:
            result.append(model.model_validate(item))
        except ValueError:
            pass
    return result


def _parse_ids(text: str) -> list[int]:
    """Parse a comma-or-space-separated list of proxy host IDs. Raises ValueError."""
    parts = [p for p in re.split(r"[\s,]+", text) if p]
    if not parts:
        raise ValueError("Enter at least one proxy host ID.")
    bad = [p for p in parts if not re.fullmatch(r"[1-9][0-9]{0,8}", p)]
    if bad:
        raise ValueError(f"Not a proxy host ID: {bad[0][:40]}.")
    if len(parts) > MAX_IDS:
        raise ValueError(f"Choose no more than {MAX_IDS} at once.")
    return list(dict.fromkeys(map(int, parts)))


def _parse_selected(text: str, hosts: list[Host]) -> list[tuple[Host, list[int]]]:
    """Parse the ``selected`` parameter from panel_action into (host, [ids]) pairs."""
    names = {h.name: h for h in hosts}
    chosen: dict[str, list[int]] = {}
    for line in text.splitlines():
        if not line:
            continue
        id_str, _, name = line.partition(_ON)
        try:
            proxy_id = int(id_str)
        except ValueError:
            raise ValueError(f"Not a proxy host ID: {id_str[:40]}. Reload the page.") from None
        if name not in names:
            raise ValueError(f"No such host: {name[:100]}. Reload the page.")
        chosen.setdefault(name, []).append(proxy_id)
    return [(names[name], ids) for name, ids in chosen.items()]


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
