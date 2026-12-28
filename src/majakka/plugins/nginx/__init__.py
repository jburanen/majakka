"""nginx on Linux hosts and in containers there, over SSH: its sites and their files, access lists
and certificates.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. Everything is in
the configuration of nginx on the host. What was read is kept in the plugin's cache. See model.py
for what is written, and state.py for how: nginx tests every change before it is loaded.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import re
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from majakka.core.models import Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    FieldType,
    InputField,
    PageSpec,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    Question,
    RefreshSpec,
    UploadedFile,
    WidgetSpec,
    WidgetValue,
)

from . import (
    components,
    edit,
    entities,
    files,
    letsencrypt,
    model,
    pages,
    site_pages,
    state,
    wizard,
)
from .conf import ConfError, Directive, parse, servers
from .container import Spot
from .letsencrypt import Seen
from .model import Access
from .pages import Place
from .site_pages import Live
from .state import AccessFile, Change, Found, SiteFile, State

# The nginx logo: a hexagon with an N cut out of it, solid. From Simple Icons (CC0 1.0), a bit
# smaller, so that it is as large as the outlines of other icons.
_ICON = (
    '<path transform="translate(1.2 1.2) scale(.9)" fill="currentColor" stroke="none" '
    'd="M12 0L1.605 6v12L12 24l10.395-6V6L12 0zm6 16.59c0 .705-.646 1.29-1.529 1.29-.631 0'
    "-1.351-.255-1.801-.81l-6-7.141v6.66c0 .721-.57 1.29-1.274 1.29H7.32c-.721 0-1.29-.6"
    "-1.29-1.29V7.41c0-.705.63-1.29 1.5-1.29.646 0 1.38.255 1.83.81l5.97 7.141V7.41"
    'c0-.721.6-1.29 1.29-1.29h.075c.72 0 1.29.6 1.29 1.29v9.18H18z"/>'
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SECONDS = 25  # for what a button does: core waits 30
_UPLOAD_SECONDS = 280  # and 300 for an upload
_MAX_OUTPUT = 20_000
_DOMAINS = InputField(
    name="domains",
    label="Domains",
    required=True,
    placeholder="www.example.com, example.com",
    max_length=5000,
)
# What the pages of servers and of locations both have.
_ENTITY = ["save_components", "remove_block", "new_location"]
_DNS_AGAIN = 30  # seconds between two looks at the DNS records
_MAX_IN_STEPS = 900  # characters: what panels can pass on
_NO_CONTAINER = "-"  # no container has this name
_CONTAINER = InputField(name="container", label="Container", max_length=200)
_OF_SERVER = [
    InputField(name="path", label="Site", required=True),
    InputField(name="at", label="Server", required=True),
    _CONTAINER,
]


class ChangeError(Exception):
    """Something was not changed. With a message for the user."""


class NginxPlugin(Plugin):
    manifest = PluginManifest(
        id="nginx",
        short_name="nginx",
        long_name="Nginx",
        icon=_ICON,
        version="0.3.1",
        author="Majakka contributors",
        capabilities=[Capability.WEB_SERVER, Capability.PROXY, Capability.CERTIFICATES],
        homepage="https://nginx.org",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/nginx",
        description="Manages nginx on Linux hosts, installed or in Docker: static sites with their "
        "files, reverse proxies, access lists by address and password, and certificates from "
        "Let's Encrypt.",
        tier=PluginTier.CORE,
        api_version="9.0",
        uses_hosts=True,
        default_tag="nginx",
        sidebar=True,
        refresh=RefreshSpec(action="list"),
        settings=[
            InputField(
                name="email",
                label="Email address",
                placeholder="admin@example.com",
                max_length=200,
                group="Let's Encrypt",
            ),
            InputField(
                name="agreed",
                label="I agree to the Subscriber Agreement of Let's Encrypt",
                type=FieldType.BOOL,
                default=False,
                group="Let's Encrypt",
            ),
            InputField(
                name="max_upload",
                label="Largest upload (MB)",
                type=FieldType.NUMBER,
                min=1,
                max=200,
                default=100,
                group="Files",
            ),
        ],
        group_help={
            "Let's Encrypt": "For the account that certificates are made with. Let's Encrypt gets "
            "the address. Its agreement is on letsencrypt.org/repository.",
            "Files": "A reverse proxy before Majakka may have a lower limit of its own.",
        },
        actions=[
            ActionSpec(
                short_name="list",
                name="Read nginx",
                description="Read the sites, access lists and certificates of nginx.",
                uses_hosts=True,
                workflow=True,
                reads_only=True,
                timeout_seconds=120,
            ),
            ActionSpec(
                short_name="reload",
                name="Reload nginx",
                description="Load the configuration of nginx again, if nginx finds it valid.",
                uses_hosts=True,
                workflow=True,
                inputs=[
                    _CONTAINER.model_copy(
                        update={
                            "help": "Only this one, or - for that of the host itself. "
                            "Empty: every nginx there."
                        }
                    )
                ],
                timeout_seconds=120,
            ),
            ActionSpec(
                short_name="certificate",
                name="Get a certificate",
                description="Get a certificate from Let's Encrypt for a site, and turn on HTTPS.",
                uses_hosts=True,
                inputs=[
                    InputField(name="path", label="Site", required=True),
                    InputField(name="at", label="Server", required=True),
                    _CONTAINER,
                    InputField(name="dry_run", label="Only test", type=FieldType.BOOL),
                ],
                simulates_with="dry_run",
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="dns_start",
                name="Ask which DNS records Let's Encrypt wants",
                description="Start certbot, which then waits until the records are there.",
                uses_hosts=True,
                inputs=_OF_SERVER,
                timeout_seconds=180,
            ),
            ActionSpec(
                short_name="dns_finish",
                name="Get a certificate with DNS records",
                description="Let certbot go on, now that the records are there, and turn on HTTPS.",
                uses_hosts=True,
                inputs=_OF_SERVER,
                timeout_seconds=600,
            ),
            ActionSpec(
                short_name="check_dns",
                name="Check the DNS records for Let's Encrypt",
                description="See whether the domains lead to the host with nginx, and whether "
                "Let's Encrypt may give certificates for them. Waits until that is so, as new "
                "records take some time. The host asks a public resolver.",
                uses_hosts=True,
                workflow=True,
                reads_only=True,
                inputs=[
                    _DOMAINS,
                    InputField(
                        name="address",
                        label="Public IPv4 address",
                        max_length=15,
                        placeholder="192.0.2.10",
                        help="Where the domains have to lead. Empty: the address that the host has "
                        "on the internet.",
                    ),
                    InputField(
                        name="wait",
                        label="Wait up to (minutes)",
                        type=FieldType.NUMBER,
                        min=0,
                        max=60,
                        default=15,
                    ),
                ],
                timeout_seconds=4200,
            ),
            ActionSpec(
                short_name="get_certificate",
                name="Get a certificate from Let's Encrypt",
                description="For a site that is there and on, by its domains, and turn on HTTPS. "
                "Let's Encrypt visits it on port 80, so the DNS records have to be there first.",
                uses_hosts=True,
                workflow=True,
                inputs=[
                    _DOMAINS,
                    _CONTAINER.model_copy(
                        update={"help": "Empty: whichever nginx on the host has the site."}
                    ),
                    InputField(name="dry_run", label="Only test", type=FieldType.BOOL),
                ],
                simulates_with="dry_run",
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="renew",
                name="Renew a certificate",
                description="Renew a certificate from Let's Encrypt if it is due.",
                uses_hosts=True,
                inputs=[
                    InputField(name="name", label="Certificate", required=True),
                    _CONTAINER,
                ],
                timeout_seconds=900,
            ),
            ActionSpec(short_name="new", name="Add a site", description="Go to its page."),
            ActionSpec(short_name="files", name="Open files", description="Go to their page."),
            ActionSpec(short_name="next", name="Next step of adding a site"),
            ActionSpec(short_name="back", name="Previous step of adding a site"),
            ActionSpec(short_name="save", name="Add a site"),
            ActionSpec(
                short_name="certificate_page",
                name="Open the steps for a certificate",
                description="Go to their page.",
            ),
            ActionSpec(short_name="dns_stop", name="Stop waiting for DNS records"),
            ActionSpec(short_name="new_server", name="New server", description="Go to its page."),
            ActionSpec(
                short_name="new_location", name="New location", description="Go to its page."
            ),
            ActionSpec(short_name="add_server", name="Add a server to a site"),
            ActionSpec(short_name="add_location", name="Add a location"),
            ActionSpec(short_name="save_server", name="Change a server"),
            ActionSpec(short_name="save_location", name="Change a location"),
            ActionSpec(short_name="save_components", name="Choose components"),
            ActionSpec(short_name="save_setting", name="Set a setting"),
            ActionSpec(short_name="remove_setting", name="Remove a setting"),
            ActionSpec(short_name="remove_block", name="Delete a server or location"),
            ActionSpec(short_name="enable", name="Turn on a site"),
            ActionSpec(short_name="disable", name="Turn off a site"),
            ActionSpec(short_name="delete", name="Delete a site"),
            ActionSpec(short_name="upload", name="Upload files to a site"),
            ActionSpec(short_name="delete_files", name="Delete files of a site"),
            ActionSpec(short_name="rename", name="Rename a file of a site"),
            ActionSpec(short_name="make_folder", name="Make a folder in a site"),
            ActionSpec(
                short_name="new_component", name="New component", description="Go to its page."
            ),
            ActionSpec(short_name="save_component", name="Add or change a component"),
            ActionSpec(short_name="delete_component", name="Delete a component"),
            ActionSpec(short_name="create_list", name="Create an access list"),
            ActionSpec(short_name="add_sources", name="Add addresses to an access list"),
            ActionSpec(short_name="set_user", name="Set a user of an access list"),
            ActionSpec(short_name="remove_rules", name="Remove from an access list"),
            ActionSpec(short_name="set_match", name="Choose how an access list matches"),
            ActionSpec(short_name="delete_list", name="Delete an access list"),
        ],
        pages=[
            PageSpec(id="new", title="Add a site"),
            PageSpec(id="site", title="Site", about="site"),
            PageSpec(id="certificate", title="Certificate for", about="site"),
            PageSpec(id="files", title="Files of", about="site"),
            PageSpec(id="file", title="File", about="file"),
            PageSpec(id="server", title="Server", about="server"),
            PageSpec(id="location", title="Location", about="location"),
            PageSpec(id="new_server", title="Add a server"),
            PageSpec(id="new_location", title="Add a location"),
            PageSpec(id="new_component", title="Add a component"),
            PageSpec(id="component", title="Component", about="component"),
            PageSpec(id="access", title="Access list", about="list"),
        ],
        widgets=[
            WidgetSpec(id="sites", title="Sites", description="Sites that are on.", usual=True),
            WidgetSpec(
                id="expiring",
                title="Expiring",
                description="Certificates that end within three weeks.",
                usual=True,
            ),
        ],
        panels=[
            PanelSpec(
                id="sites",
                title="Sites",
                description="The sites of nginx on all hosts.",
                min_width=480,
                width=12,
                height=6,
                fit="height",
                refresh_seconds=60,
                actions=["list", "new", "enable", "disable"],
                kind="table",
            ),
            PanelSpec(
                id="components",
                title="Components",
                description="Access lists, redirects, body sizes and more, for any site to use.",
                width=12,
                height=4,
                fit="height",
                refresh_seconds=60,
                actions=["new_component"],
                kind="table",
            ),
            PanelSpec(
                id="certificates",
                title="Certificates",
                description="The certificates that nginx or certbot has, and when they end.",
                width=12,
                height=4,
                fit="height",
                refresh_seconds=60,
                actions=["renew"],
                kind="table",
            ),
            PanelSpec(
                id="hosts",
                title="Hosts",
                description="Whether nginx runs on each host, and accepts its configuration.",
                width=12,
                height=3,
                fit="height",
                refresh_seconds=60,
                actions=["list", "reload"],
                kind="table",
            ),
            PanelSpec(
                id="new",
                title="New site",
                width=12,
                height=8,
                fit="height",
                page="new",
                actions=["next", "back", "save"],
                kind="form",
            ),
            PanelSpec(
                id="structure",
                title="Servers and locations",
                width=12,
                height=8,
                fit="height",
                page="site",
                actions=["new_server", "new_location", "remove_block", "files", "delete"],
                kind="table",
            ),
            PanelSpec(
                id="contents",
                title="Configuration file",
                width=12,
                height=8,
                fit="height",
                page="site",
                actions=[],
                kind="text",
            ),
            PanelSpec(
                id="server",
                title="Settings",
                width=8,
                height=8,
                fit="height",
                page="server",
                actions=[
                    "save_server",
                    "save_components",
                    "save_setting",
                    "remove_setting",
                    "remove_block",
                    "new_location",
                ],
                kind="form",
            ),
            PanelSpec(
                id="https",
                title="Certificate",
                width=4,
                height=4,
                fit="height",
                page="server",
                actions=["certificate_page"],
                kind="text",
            ),
            PanelSpec(
                id="lets_encrypt",
                title="Certificate from Let's Encrypt",
                width=12,
                height=7,
                fit="height",
                refresh_seconds=10,
                page="certificate",
                actions=[
                    "certificate_page",
                    "check_dns",
                    "certificate",
                    "dns_start",
                    "dns_finish",
                    "dns_stop",
                    "files",
                ],
            ),
            PanelSpec(
                id="location",
                title="Settings",
                width=12,
                height=8,
                fit="height",
                page="location",
                actions=[
                    "save_location",
                    "save_components",
                    "save_setting",
                    "remove_setting",
                    "remove_block",
                    "new_location",
                ],
                kind="form",
            ),
            PanelSpec(
                id="server_settings",
                title="All settings",
                description="Each line of this part of the file, in its order.",
                width=12,
                height=6,
                fit="height",
                page="server",
                actions=["save_setting", "remove_setting"],
                kind="table",
            ),
            PanelSpec(
                id="location_settings",
                title="All settings",
                description="Each line of this part of the file, in its order.",
                width=12,
                height=6,
                fit="height",
                page="location",
                actions=["save_setting", "remove_setting"],
                kind="table",
            ),
            PanelSpec(
                id="new_server",
                title="New server",
                width=12,
                height=6,
                fit="height",
                page="new_server",
                actions=["add_server"],
                kind="form",
            ),
            PanelSpec(
                id="new_location",
                title="New location",
                width=12,
                height=6,
                fit="height",
                page="new_location",
                actions=["add_location"],
                kind="form",
            ),
            PanelSpec(
                id="file",
                title="Contents",
                width=12,
                height=8,
                fit="height",
                page="file",
                actions=[],
                kind="text",
            ),
            PanelSpec(
                id="files",
                title="Files",
                width=12,
                height=8,
                fit="height",
                page="files",
                actions=["upload", "delete_files", "rename", "make_folder"],
                kind="table",
            ),
            PanelSpec(
                id="new_component",
                title="New component",
                width=12,
                height=6,
                fit="height",
                page="new_component",
                actions=["save_component", "create_list"],
                kind="form",
            ),
            PanelSpec(
                id="component",
                title="Settings",
                width=12,
                height=8,
                fit="height",
                page="component",
                actions=["save_component", "delete_component"],
                kind="form",
            ),
            PanelSpec(
                id="access",
                title="Who gets in",
                width=12,
                height=8,
                fit="height",
                page="access",
                actions=["add_sources", "set_user", "remove_rules", "set_match", "delete_list"],
                kind="table",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, Found] = {}  # by host id; a copy of the cache
        self._errors: dict[str, str] = {}  # by host id: why it could not be read the last time
        # What the DNS lookup for a site said the last time, by nginx and file.
        self._dns: dict[tuple[str, str], tuple[datetime, Seen]] = {}
        self._locks: dict[str, asyncio.Lock] = {}  # by host id: one change at a time

    async def setup(self) -> None:
        for key in await self.ctx.cache.keys():
            entry = await self.ctx.cache.get(key)
            try:
                if entry:
                    self._states[key] = Found.model_validate(entry.value)
            except ValidationError:  # from another version of this plugin
                await self.ctx.cache.delete(key)

    # ------------------------------------------------------------------ hosts
    def _hosts(self) -> list[Host]:
        found = [h for h in self.ctx.hosts() if h.connection.transport == "ssh"]
        return sorted(found, key=lambda h: h.name.lower())

    def _read_of(self, host: Host) -> Found | None:
        found = self._states.get(host.id)
        return found if found and found.address == host.connection.address else None

    def _state(self, place: Place) -> State | None:
        found = self._read_of(place.host)
        return found.places.get(place.container) if found else None

    def _found(self) -> list[tuple[Place, State]]:
        """Every nginx that can be managed: of hosts, and in containers on them."""
        read = [(h, self._read_of(h)) for h in self._hosts()]
        return [
            (Place(h, name), s)
            for h, found in read
            if found
            for name, s in found.places.items()
            if not s.problem
        ]

    def _place(self, id_: str | None) -> Place | None:
        return next((p for p, _ in self._found() if p.id == id_), None)

    @asynccontextmanager
    async def _connect(self, host: Host) -> AsyncIterator[Any]:
        lock = self._locks.setdefault(host.id, asyncio.Lock())
        async with lock, await self.ctx.transports.open(host) as t:
            yield t

    async def _read(self, t: Any, host: Host) -> Found:
        try:
            result = await t.run(state.READ_COMMAND, sudo=True, timeout=100)
            try:
                found = state.parse_host(result.stdout, host.connection.address, datetime.now(UTC))
            except ValueError as exc:
                raise RuntimeError(result.stderr.strip()[-300:] or str(exc)) from exc
        except Exception as exc:
            self._errors[host.id] = f"Could not be read: {exc}"[:300]
            raise
        self._errors.pop(host.id, None)
        self._states[host.id] = found
        try:
            await self.ctx.cache.set(host.id, found.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("nginx.not_cached", host=host.id, error=str(exc))
        return found

    async def _read_place(self, t: Any, place: Place) -> State:
        now = (await self._read(t, place.host)).places.get(place.container)
        if now is None or now.problem:
            raise ChangeError(now.problem if now else "This nginx is no longer there.")
        return now

    async def _read_after(self, t: Any, host: Host) -> None:
        """After a change. The result of the change counts, also if this fails."""
        try:
            await self._read(t, host)
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("nginx.read_failed", host=host.id, error=repr(exc))

    async def _change(
        self, t: Any, place: Place, now: State, changes: list[Change], folder: str = ""
    ) -> str:
        """Do it, and return what to add to the message. Raises ChangeError if nothing changed."""
        script, given = state.change_command(now, changes, folder)
        result = await t.run(script, sudo=True, timeout=_SECONDS, stdin=given)
        out = result.stdout
        if "@@refused" in out:
            raise ChangeError(
                f"nginx did not accept this, so nothing was changed: {state.refusal(out)}"
            )
        await self._read_after(t, place.host)
        if "@@changed" in out:
            raise ChangeError(
                "The configuration on the host has changed meanwhile, so nothing was done. It was "
                "read again: reload the page."
            )
        if "@@unsafe" in out:
            raise ChangeError(
                "A link in a folder of this container leads out of it on the host, so nothing was "
                "done."
            )
        if "@@done" not in out:
            said = result.stderr.strip().splitlines()
            raise ChangeError(f"This did not work: {said[-1][:300] if said else 'no answer'}")
        if "@@notloaded" in out:
            return " But nginx could not load it: check its log."
        return " nginx is stopped: it counts once it runs." if "@@stopped" in out else ""

    # ------------------------------------------------------------------ jobs
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # all of these use hosts
        if host.connection.transport != "ssh":
            return ActionResult(ok=False, message="This plugin is for hosts that use SSH.")
        if action == "list":
            async with self._connect(host) as t:
                found = (await self._read(t, host)).places
            if not found:
                text = "There is no nginx on this host, and none in a container."
                return ActionResult(message=text)
            sites = sum(len(s.sites) for s in found.values())
            text = f"{sites} sites, {sum(len(s.access) for s in found.values())} access lists."
            said = []
            for name, now in found.items():
                where = Place(host, name).name
                if now.problem:
                    text += f" {where}: {now.problem}"
                elif not now.ok:
                    text += f" nginx refuses its configuration on {where}."
                    said.append(now.test)
            return ActionResult(message=text, output="\n".join(said))
        if action == "reload":
            return await self._reload(host, str(inputs.get("container") or ""))
        place = Place(host, str(inputs.get("container") or ""))
        try:
            if action == "certificate":
                dry_run = inputs.get("dry_run") is True
                at = str(inputs.get("at", ""))
                return await self._certificate(place, str(inputs.get("path", "")), at, dry_run)
            if action == "renew":
                return await self._renew(place, str(inputs.get("name", "")))
            if action == "check_dns":
                return await self._check_dns(host, inputs)
            if action == "get_certificate":
                return await self._get_certificate(host, inputs)
            if action in ("dns_start", "dns_finish"):
                run = self._dns_start if action == "dns_start" else self._dns_finish
                return await run(place, str(inputs.get("path", "")), str(inputs.get("at", "")))
        except (ChangeError, ValueError) as exc:
            return ActionResult(ok=False, message=str(exc))
        raise ValueError(f"Unknown action: {action}")

    async def _reload(self, host: Host, only: str) -> ActionResult:
        """All on the host, or only that of one container."""
        problems, output, done = [], [], 0
        async with self._connect(host) as t:
            for name, now in (await self._read(t, host)).places.items():
                if only and (name or _NO_CONTAINER) != only:
                    continue
                where = Place(host, name).name
                if now.problem:
                    problems += [f"{where}: {now.problem}"] if only else []
                    continue
                result = await t.run(state.reload_command(now), sudo=True, timeout=30)
                if "@@refused" in result.stdout:
                    reason = state.refusal(result.stdout)
                    problems.append(f"nginx refuses its configuration on {where}: {reason}")
                elif "@@done" not in result.stdout:
                    problems.append(f"nginx did not reload on {where}.")
                    output.append((result.stdout + result.stderr).strip()[-_MAX_OUTPUT:])
                else:
                    done += 1
            await self._read_after(t, host)
        if problems or not done:
            text = " ".join(problems) or "There is no such nginx on this host."
            return ActionResult(ok=False, message=text, output="\n".join(output))
        return ActionResult(message="nginx loaded its configuration again.")

    def _not_ready(self, now: State, how: str) -> str:
        """Why there cannot be one from Let's Encrypt on this host yet, or an empty text."""
        chosen = self.ctx.settings()
        if not now.certbot:
            certs = now.on_host(state.LETSENCRYPT)
            if certs is None or certs.path != state.LETSENCRYPT:
                return (
                    f"First give the container the folder {state.LETSENCRYPT} of its host, at the "
                    "same path: certbot runs on the host, and puts the certificates there."
                )
            return "Install the package certbot on this host first, and read nginx again."
        if not chosen.get("agreed") or not _EMAIL.fullmatch(str(chosen.get("email", ""))):
            return (
                "An administrator first has to enter an email address and agree to the terms "
                "of Let's Encrypt, in the settings of this plugin."
            )
        if how == "http" and not now.running:
            return "Start nginx first: Let's Encrypt visits it."
        return ""

    def _no_certificate(
        self, now: State, site: SiteFile, text: str, at: str, how: str = "http"
    ) -> str:
        """Why there cannot be one for this server, or an empty text."""
        if site.only_inside:
            return "This file is only in the container, so Majakka does not change it."
        if blocked := self._not_ready(now, how):
            return blocked
        if how == "http" and not site.enabled:
            return "Turn on the site first: Let's Encrypt visits it."
        names = _server_names(text, at)
        if not names:
            return "This server has no name of its own to get a certificate for."
        if said := next((x for d in names if (x := wizard.why_not_public(d, how))), ""):
            return said
        try:
            if how == "http":
                entities.plain_server(text, at, _port_80(now))
        except ValueError as exc:
            return str(exc)
        return ""

    async def _certificate(self, place: Place, path: str, at: str, dry_run: bool) -> ActionResult:
        async with self._connect(place.host) as t:
            live = await self._live(t, place, await self._read_place(t, place), path)
            at = _secure(live.text, at) or at
            if blocked := self._no_certificate(live.state, live.site, live.text, at):
                raise ChangeError(blocked)
            names = _server_names(live.text, at)
            # Let nginx answer for certbot first, if this server does not do that yet.
            plain = entities.plain_server(live.text, at, _port_80(live.state))
            text = entities.answer_certbot(live.text, plain, live.state.traits)
            if text != live.text:
                await self._write(t, live, text)
                live = await self._live(t, place, await self._read_place(t, place), path)
            name = _certificate_name(live, at)
            command = state.certificate_command(
                live.state, name, names, str(self.ctx.settings()["email"]), dry_run
            )
            result = await t.run(command, sudo=True, timeout=800)
            output = result.stdout.strip()[-_MAX_OUTPUT:]
            if not result.ok:
                said = "Let's Encrypt did not give a certificate. See the output."
                return ActionResult(ok=False, message=said, output=output)
            if dry_run:
                return ActionResult(message="The test worked.", output=output)
            await self._use_certificate(t, live, at, name)
        return ActionResult(message=f"{names[0]} has a certificate, and HTTPS.", output=output)

    async def _use_certificate(self, t: Any, live: Live, at: str, name: str) -> None:
        """Turn on HTTPS with what certbot just got."""
        place, path = live.place, live.site.path
        after = await self._live(t, place, await self._read_place(t, place), path)
        if after.sum != live.sum:
            raise ChangeError(
                "The certificate is there, but the site changed meanwhile: "
                "choose the certificate on the page of its server."
            )
        text = entities.turn_on_https(after.text, at, name, after.state.traits)
        if text != after.text:
            await self._write(t, after, text)

    async def _get_certificate(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        """For a workflow, which only knows the domains."""
        names = set(model.check_domains(str(inputs.get("domains") or "")))
        only = str(inputs.get("container") or "")
        async with self._connect(host) as t:
            found = (await self._read(t, host)).places
        for name, now in found.items():
            if now.problem or (only and (name or _NO_CONTAINER) != only):
                continue
            for site in now.sites:
                for n, server in enumerate(site.servers):
                    if site.enabled and names <= {x.lower() for x in server.names}:
                        dry_run = inputs.get("dry_run") is True
                        return await self._certificate(
                            Place(host, name), site.path, str(n), dry_run
                        )
        raise ChangeError(
            f"No site that is on has a server for {', '.join(sorted(names)[:5])} on this host."
        )

    # ------------------------------------------------------------------ DNS records
    async def _look_up(self, t: Any, domains: Sequence[str]) -> Seen:
        given = letsencrypt.questions(domains)
        result = await t.run(letsencrypt.LOOKUP_COMMAND, timeout=25, stdin=given)
        return letsencrypt.parse_lookup(result.stdout)

    async def _look_up_for(self, place: Place, path: str, domains: Sequence[str]) -> Seen:
        async with await self.ctx.transports.open(place.host) as t:
            seen = await self._look_up(t, domains)
        self._dns[(place.id, path)] = (datetime.now(UTC), seen)
        return seen

    async def _check_dns(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        """Not under the lock of the host: this can wait for long."""
        domains = model.check_domains(str(inputs.get("domains") or ""))
        address = str(inputs.get("address") or "").strip()
        if address:
            try:
                address = str(ipaddress.IPv4Address(address))
            except ValueError as exc:
                raise ValueError("Public IPv4 address: such as 192.0.2.10.") from exc
        wait = inputs.get("wait")
        until = time.monotonic() + 60 * (wait if isinstance(wait, int) else 0)
        while True:
            async with await self.ctx.transports.open(host) as t:
                seen = await self._look_up(t, domains)
            seen.ip4 = address or seen.ip4
            wrong = letsencrypt.problems(letsencrypt.needed(domains, "http", seen))
            if not wrong:
                return ActionResult(
                    message=f"The DNS records of {', '.join(domains[:5])} are right."
                )
            if time.monotonic() + _DNS_AGAIN > until:
                return ActionResult(
                    ok=False,
                    message=f"The DNS records are not right yet. {wrong[0]}",
                    output="\n".join(wrong),
                )
            await asyncio.sleep(_DNS_AGAIN)

    async def _dns_start(self, place: Place, path: str, at: str) -> ActionResult:
        async with self._connect(place.host) as t:
            live = await self._live(t, place, await self._read_place(t, place), path)
            at = _secure(live.text, at) or at
            if blocked := self._no_certificate(live.state, live.site, live.text, at, "dns"):
                raise ChangeError(blocked)
            command = letsencrypt.start_command(
                _certificate_name(live, at),
                _server_names(live.text, at),
                str(self.ctx.settings()["email"]),
                state.deploy_hook(live.state),
            )
            run = letsencrypt.parse_run((await t.run(command, sudo=True, timeout=150)).stdout)
        if run.waits:
            count = _count(len(run.wanted), "TXT record")
            text = f"Add {count} now. They are on the page of the certificate."
            return ActionResult(message=text, output="\n".join(map("  TXT  ".join, run.wanted)))
        if run.ended == 0:  # Let's Encrypt still knew the domains from the last time
            return await self._dns_finish(place, path, at)
        text = "certbot did not say which records it wants. See the output."
        return ActionResult(ok=False, message=text, output=run.log[-_MAX_OUTPUT:])

    async def _dns_finish(self, place: Place, path: str, at: str) -> ActionResult:
        async with self._connect(place.host) as t:
            live = await self._live(t, place, await self._read_place(t, place), path)
            at = _secure(live.text, at) or at
            name = _certificate_name(live, at)
            run = letsencrypt.parse_run(
                (await t.run(letsencrypt.look_command(name), sudo=True, timeout=20)).stdout
            )
            if run.ended is None and not run.waits:
                raise ChangeError("certbot no longer waits for the records. Start again.")
            if run.ended is None:
                said = await t.run(letsencrypt.go_command(name), sudo=True, timeout=330)
                run = letsencrypt.parse_run(said.stdout)
            output = run.log[-_MAX_OUTPUT:]
            if run.ended != 0:
                text = "Let's Encrypt did not give a certificate. See the output."
                return ActionResult(ok=False, message=text, output=output)
            await self._use_certificate(t, live, at, name)
            await t.run(letsencrypt.stop_command(name), sudo=True, timeout=20)
        first = _server_names(live.text, at)[0]
        return ActionResult(message=f"{first} has a certificate, and HTTPS.", output=output)

    async def _certificate_page(
        self, place: Place, now: State, path: str, view: dict[str, str]
    ) -> PanelContent:
        at, how = view.get("at", ""), "dns" if view.get("how") == "dns" else "http"
        async with await self.ctx.transports.open(place.host) as t:
            live = await self._live(t, place, now, path)
            at = _secure(live.text, at) or at
            names, run = _server_names(live.text, at), None
            if how == "dns" and names:
                command = letsencrypt.look_command(_certificate_name(live, at))
                out = (await t.run(command, sudo=True, timeout=10)).stdout
                run = letsencrypt.parse_run(out) if "@@end" in out else None
        file = edit.find(live.text, at).first("ssl_certificate")
        return wizard.certificate(
            place,
            path,
            at,
            how,
            4 if view.get("step") == "4" and how == "http" else 3,
            fresh=view.get("new") == "1",
            names=names,
            seen=self._dns.get((place.id, path)),
            run=run,
            have=next((c for c in now.certificates if file and c.path == file), None),
            blocked=self._no_certificate(now, live.site, live.text, at, how),
            files=bool(live.site.roots),
        )

    async def _press_dns(
        self, place: Place, now: State, site: SiteFile, action: str, params: dict[str, str]
    ) -> ActionResult:
        """The buttons of that page."""
        at = params.get("at", "")
        async with await self.ctx.transports.open(place.host) as t:
            live = await self._live(t, place, now, site.path)
            at = _secure(live.text, at) or at
            names, name = _server_names(live.text, at), _certificate_name(live, at)
            if action == "dns_stop":
                await t.run(letsencrypt.stop_command(name), sudo=True, timeout=20)
                return ActionResult(message="certbot no longer waits.")
            run = None
            if action == "dns_finish":
                out = (await t.run(letsencrypt.look_command(name), sudo=True, timeout=10)).stdout
                run = letsencrypt.parse_run(out)
        if action == "check_dns":
            await self._look_up_for(place, site.path, names)
            return ActionResult(message="Looked up the DNS records.")
        if run and params.get("confirmed") != "true":
            seen = await self._look_up_for(place, site.path, names)
            missing = [n for n, v in run.wanted if v not in (seen.get(n, "TXT") or [])]
            if missing:
                text = (
                    f"Majakka does not see all records of {missing[0]} yet. Go on anyway? If Let's "
                    "Encrypt does not see them either, you start again with new ones."
                )
                return ActionResult(message="", ask=Question(text=text))
        inputs = {"path": site.path, "at": at, "container": place.container}
        job = await self.ctx.start_job(action, [place.host], inputs)
        return ActionResult(message="Asking Let's Encrypt…", job_id=job)

    async def _renew(self, place: Place, name: str) -> ActionResult:
        now = self._state(place)
        if now is None or name not in [c.lineage for c in now.certificates if c.lineage]:
            raise ChangeError("This certificate is no longer there.")
        async with self._connect(place.host) as t:
            result = await t.run(state.renew_command(name), sudo=True, timeout=800)
            await self._read_after(t, place.host)
        output = result.stdout.strip()[-_MAX_OUTPUT:]
        if not result.ok:
            return ActionResult(ok=False, message="It was not renewed.", output=output)
        due = "not yet due" not in output and "not due" not in output
        return ActionResult(message="Renewed." if due else "It is not due yet.", output=output)

    # ------------------------------------------------------------------ pages
    async def widget_value(self, widget_id: str) -> WidgetValue:
        found = self._found()
        if widget_id == "sites":
            value = sum(x.enabled for _, s in found for x in s.sites)
        else:
            now = datetime.now(UTC)
            value = sum(pages.expires_soon(c, now) for _, s in found for c in s.certificates)
        return WidgetValue(value=value, href=pages.HOME)

    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        hosts, found = self._hosts(), self._found()
        if panel_id == "hosts":
            read = {h.id: x for h in hosts if (x := self._read_of(h))}
            return pages.hosts(hosts, read, self._errors)
        if panel_id == "sites":
            last = min((x.read_at for h in hosts if (x := self._read_of(h))), default=None)
            return pages.sites(hosts, found, last)
        if panel_id == "components":
            return pages.components(found, view.get("only", ""))
        if panel_id == "certificates":
            return pages.certificates(found)
        place, now = next(((p, s) for p, s in found if p.id == view.get("host")), (None, None))
        if panel_id in ("new", "new_component"):
            if place is None and len(found) == 1:
                place, now = found[0]
            if panel_id == "new":
                blocked = self._not_ready(now, "http") if now else ""
                return wizard.new_site(found, place, now, view, blocked)
            return pages.new_component(found, place, view.get("kind", ""))
        if place is None or now is None:
            return pages.message("There is no nginx here, or it was not read yet.")
        if panel_id == "access":
            item = now.list_(view.get("list", ""))
            if item is None:
                return pages.message("This access list is no longer there.")
            return pages.access(place, now, item)
        if panel_id == "component":
            part = now.component(view.get("kind", ""), view.get("component", ""))
            if part is None:
                return pages.message("This component is no longer there.")
            return pages.component(place, now, part)
        site = now.site(view.get("path", ""))
        if site is None:
            return pages.message("This site is no longer there.")
        if panel_id in ("files", "file"):
            return await self._files(place, now, site, view)
        if panel_id == "lets_encrypt":
            try:
                return await self._certificate_page(place, now, site.path, view)
            except (ConfError, ValueError) as exc:
                return pages.message(str(exc))
        async with await self.ctx.transports.open(place.host) as t:
            live = await self._live(t, place, now, site.path)
        return self._show(panel_id, live, view.get("at", ""))

    def _show(self, panel_id: str, live: Live, at: str) -> PanelContent:
        if panel_id == "contents":
            return site_pages.contents(live)
        try:
            if panel_id == "structure":
                return site_pages.structure(live)
            if panel_id == "server":
                return site_pages.server(live, at)
            if panel_id == "location":
                return site_pages.location(live, at)
            if panel_id in ("server_settings", "location_settings"):
                return site_pages.settings(live, at)
            if panel_id == "new_server":
                return site_pages.new_server(live)
            if panel_id == "new_location":
                return site_pages.new_location(live, at)
            how = "http" if (d := edit.find(live.text, at)) and _plain_only(d) else "dns"
            blocked = self._no_certificate(live.state, live.site, live.text, at, how)
            file = edit.find(live.text, at).first("ssl_certificate")
            return pages.https(live.place, live.state, live.site.path, at, file, blocked)
        except ConfError as exc:
            return site_pages.unreadable(live, exc)
        except ValueError as exc:
            return pages.message(str(exc))

    async def _live(self, t: Any, place: Place, now: State, path: str) -> Live:
        """The file as it is on the host now."""
        if (site := now.site(path)) is None:
            raise ValueError("This site is no longer there. Reload the page.")
        result = await t.run(state.read_file_command(now, path), sudo=True, timeout=10)
        try:
            data = base64.b64decode(result.stdout.strip(), validate=True)
            text = data.decode()
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise ValueError("This file cannot be read as text, so it stays as it is.") from exc
        if not data:
            raise ValueError("This file is empty, or no longer there. Read nginx again.")
        return Live(place, now, state.reread(now, site, text), text, model.digest(data))

    async def _files(
        self, place: Place, now: State, site: SiteFile, view: dict[str, str]
    ) -> PanelContent:
        """What is in a folder, or in one file. Read when the page shows it, and not kept."""
        if not site.roots:
            return pages.message("This site has no folder of its own whose files can be managed.")
        root = view.get("root") or site.roots[0]
        if root not in site.roots:
            return pages.message("This is not a folder of the site.")
        try:
            folder, spot = files.check_folder(view.get("folder", "")), _site_spot(now, root)
        except ValueError as exc:
            return pages.message(str(exc))
        if name := view.get("file", ""):
            try:
                if files.check_part(name).startswith("."):
                    raise ValueError("Hidden files can have secrets, so they are not shown.")
                async with await self.ctx.transports.open(place.host) as t:
                    command = files.read_command(spot, folder, name)
                    text = files.parse_text((await t.run(command, sudo=True, timeout=8)).stdout)
            except ValueError as exc:
                return pages.message(str(exc))
            return pages.file(place, site, root, folder, name, text)
        async with await self.ctx.transports.open(place.host) as t:
            result = await t.run(files.list_command(spot, folder), sudo=True, timeout=8)
        entries = files.parse_list(result.stdout)
        return pages.files(place, site, root, folder, entries, self._largest())

    def _largest(self) -> int:
        return int(self.ctx.settings().get("max_upload", 100))

    # ------------------------------------------------------------------ buttons
    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        try:
            return await self._press(action, params)
        except (ChangeError, ValueError) as exc:
            return ActionResult(ok=False, message=str(exc), persistent=isinstance(exc, ChangeError))

    async def _press(self, action: str, params: dict[str, str]) -> ActionResult:
        if action in ("new", "new_component"):
            return ActionResult(message="Opened.", href=f"{pages.HOME}/pages/{action}")
        if action == "list":
            if not (hosts := self._hosts()):
                raise ValueError("There are no hosts to read.")
            job = await self.ctx.start_job("list", hosts)
            return ActionResult(message="Reading nginx…", job_id=job)
        if (place := self._place(params.get("host"))) is None:
            raise ValueError("This nginx is not there now. Read it again, and reload the page.")
        only: dict[str, Any] = {"container": place.container}
        if action == "reload":
            job = await self.ctx.start_job(
                "reload", [place.host], {"container": place.container or _NO_CONTAINER}
            )
            return ActionResult(message=f"Reloading nginx on {place.name}…", job_id=job)
        if action == "renew":
            job = await self.ctx.start_job(
                "renew", [place.host], only | {"name": params.get("name", "")}
            )
            return ActionResult(message="Looking whether it is due…", job_id=job)
        if (now := self._state(place)) is None:
            raise ValueError("nginx was not read yet on this host.")
        if action in ("next", "back"):
            return self._step(now, action, params)
        if action == "save":
            return await self._save(place, now, params)
        if action == "save_component":
            return await self._save_component(place, now, params)
        if action == "delete_component":
            return await self._delete_component(place, now, params)
        if action == "create_list":
            return await self._create_list(place, now, params)
        if action in ("add_sources", "set_user", "remove_rules", "set_match", "delete_list"):
            if (item := now.list_(params.get("list", ""))) is None:
                raise ValueError("This access list is no longer there. Reload the page.")
            if action == "delete_list":
                return await self._delete_list(place, now, item)
            return await self._edit_list(place, now, item, action, params)
        if (site := now.site(params.get("path", ""))) is None:
            raise ValueError("This site is no longer there. Reload the page.")
        if action == "certificate":
            inputs = only | {
                "path": site.path,
                "at": params.get("at", ""),
                "dry_run": params.get("dry_run") == "true",
            }
            job = await self.ctx.start_job("certificate", [place.host], inputs)
            return ActionResult(message="Asking Let's Encrypt…", job_id=job)
        if action == "certificate_page":
            await self._first_look(place, now, site, params)
            query = {k: params[k] for k in ("at", "how", "step", "new") if params.get(k)}
            return ActionResult(message="Opened.", href=_certificate_href(place, site, query))
        if action in ("check_dns", "dns_start", "dns_finish", "dns_stop"):
            return await self._press_dns(place, now, site, action, params)
        if action == "files":
            return ActionResult(message="Opened.", href=pages.files_href(place, site))
        if action in ("enable", "disable"):
            return await self._toggle(place, now, site, action == "enable")
        if action in ("new_server", "new_location"):
            query = {"path": site.path} | ({"at": x} if (x := params.get("at", "")) else {})
            return ActionResult(message="Opened.", href=pages.href(action, place, **query))
        if action in _EDITS:
            return await self._edit(place, now, site.path, action, params)
        if action == "delete":
            return await self._delete(place, now, site, params)
        if action == "upload":
            raise ValueError("Choose files to upload first.")
        return await self._edit_files(place, now, site, action, params)

    # ------------------------------------------------------------------ sites
    async def _write(self, t: Any, live: Live, text: str) -> str:
        """The changed file of a site. Refuses what cannot go together with other sites, unless it
        was so already."""
        now, text = live.state, model.tidy(text)
        new = state.reread(now, live.site, text)
        before = state.conflicts(now, live.site)
        if wrong := [x for x in state.conflicts(now, new) if x not in before]:
            raise ValueError(wrong[0])
        folders = [r for r in new.roots if r not in live.site.roots]
        for r in folders:
            _site_spot(now, r)  # it says so if there can be no files
        change = state.Write(live.site.path, text, live.sum)
        folder = folders[0] if folders else ""
        more = await self._change(t, live.place, now, [change], folder=folder)
        return more + ("" if new.enabled else " It is off, so nginx did not test it.")

    async def _edit(
        self, place: Place, now: State, path: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        """Change one thing in the file of a site."""
        at = params.get("at", "")
        async with self._connect(place.host) as t:
            live = await self._live(t, place, now, path)
            now.spot(path)  # it says so if it is only in the container
            if live.sum != params.get("sum"):
                raise ChangeError(
                    "This file has changed since you opened the page, so nothing was done. "
                    "Reload the page."
                )
            try:
                text, to = _EDITS[action](live, at, params)
            except ConfError as exc:
                raise ValueError(f"This cannot be read: {exc}.") from exc
            if text == live.text:
                return ActionResult(message="Nothing was changed.")
            more = await self._write(t, live, text)
        href = None
        if to:
            href = live.href(to, _last(text, at, to), edit.find(text, _last(text, at, to)))
        elif action in ("save_server", "save_location"):  # its name is in the address of the page
            page, d = action.removeprefix("save_"), edit.find(text, at)
            old = edit.find(live.text, at)
            href = (
                live.href(page, at, d)
                if live.href(page, at, old) != live.href(page, at, d)
                else None
            )
        return ActionResult(message=f"{_DONE[action]}{more}", href=href)

    def _step(self, now: State, action: str, params: dict[str, str]) -> ActionResult:
        """To another of the steps before the site is made. Checks what was entered so far."""
        step = int(params["step"]) if params.get("step") in ("0", "1", "2") else 0
        if action == "next":
            lists = [a.spec.name for a in now.access]
            spec = model.check_site(params, params.get("name", ""), [], lists, now.www)
            _check_new(now, spec.name)
            if spec.root:
                _site_spot(now, spec.root)
            if len(params.get("domains", "")) > _MAX_IN_STEPS:
                raise ValueError(
                    "That is a lot of domains: start with some, and add the others on the page of "
                    "the server."
                )
        view = {k: v for k, v in params.items() if k != "confirmed"}
        view["step"] = str(max(0, min(2, step + (1 if action == "next" else -1))))
        number = int(view["step"])
        text = f"Step {number + 1} of {len(wizard.STEPS)}: {wizard.STEPS[number]}."
        return ActionResult(message=text, view=view)

    async def _first_look(
        self, place: Place, now: State, site: SiteFile, params: dict[str, str]
    ) -> None:
        """Look up the DNS records when the user comes to them. It goes on without them too."""
        if (place.id, site.path) in self._dns or params.get("step") == "4":
            return
        try:
            at = int(params.get("at", "0"))
            names = [n for n in site.servers[at].names if n not in ("", "_")]
            async with asyncio.timeout(8):
                await self._look_up_for(place, site.path, names)
        except (ValueError, IndexError, OSError, TimeoutError) as exc:
            self.ctx.logger.warning("nginx.dns_failed", host=place.host.id, error=repr(exc))

    async def _save(self, place: Place, now: State, params: dict[str, str]) -> ActionResult:
        """Add a site."""
        https = params.get("https", "")
        if https in ("http", "dns"):
            for d in model.check_domains(params.get("domains", "")):
                if said := wizard.why_not_public(d, https):
                    raise ValueError(said)
        elif https and not https.startswith(wizard.HAVE):
            raise ValueError("Choose a certificate.")
        else:
            params = params | {"certificate": https.removeprefix(wizard.HAVE)}
        certificates = [c.lineage for c in now.certificates if c.lineage]
        lists = [a.spec.name for a in now.access]
        spec = model.check_site(params, params.get("name", ""), certificates, lists, now.www)
        _check_new(now, spec.name)
        if spec.root:
            _site_spot(now, spec.root)  # it says so if there can be no files
        text = model.render_site(spec, now.traits)
        folder = state.SITES if now.layout == "sites" else state.CONF_D
        path = f"{folder}/{spec.name}.conf"
        changes: list[Change] = [state.Write(path, text)]
        link = f"{state.ENABLED}/{spec.name}.conf"
        if now.layout == "sites":
            changes.append(state.LinkTo(link, path))
        made = SiteFile(path=path, sum="", links=[link] if now.layout == "sites" else [])
        if wrong := state.conflicts(now, state.reread(now, made, text)):
            raise ValueError(wrong[0])
        async with self._connect(place.host) as t:
            more = await self._change(t, place, now, changes, folder=spec.root)
        box = now.container
        ports = [spec.port] + ([spec.https_port] if spec.certificate else [])
        if box and box.ports and (closed := [str(p) for p in ports if box.outside(p) is None]):
            more += f" The container does not publish port {' and '.join(closed)}."
        to = pages.files_href(place, made) if spec.root else pages.site_href(place, made)
        if https in ("http", "dns"):
            query = {"at": "0", "how": https, "step": "3", "new": "1"}
            made.servers = [state.Server(names=spec.domains)]
            await self._first_look(place, now, made, query)
            to = _certificate_href(place, made, query)
        return ActionResult(message=f"Added {spec.name}.{more}", href=to)

    async def _toggle(self, place: Place, now: State, site: SiteFile, on: bool) -> ActionResult:
        if not site.can_toggle or site.enabled == on:
            raise ValueError("This was done already, or cannot be. Reload the page.")
        changes: list[Change]
        if site.path.startswith(f"{state.SITES}/"):
            if on:
                link = f"{state.ENABLED}/{site.path.rsplit('/', 1)[1]}"
                changes = [state.LinkTo(link, site.path)]
            else:
                changes = [state.Remove(link) for link in site.links]
        elif on:
            changes = [state.Move(site.path, site.path.removesuffix(state.OFF))]
        else:
            changes = [state.Move(site.path, site.path + state.OFF)]
        async with self._connect(place.host) as t:
            more = await self._change(t, place, now, changes)
        return ActionResult(message=f"Turned {'on' if on else 'off'} {site.name}.{more}")

    async def _delete(
        self, place: Place, now: State, site: SiteFile, params: dict[str, str]
    ) -> ActionResult:
        if not site.can_toggle:
            raise ValueError("This file cannot be deleted here.")
        root = site.roots[0] if site.made and site.roots else ""
        # Not if another site has its files there, or in a folder of it, or around it.
        roots = [
            f"{s.root}/" for x in now.sites if x.path != site.path for s in x.servers if s.root
        ]
        alone = not now.is_mount(root) and not any(
            r.startswith(f"{root}/") or f"{root}/".startswith(r) for r in roots
        )
        if params.get("confirmed") != "true":
            options = []
            if root and alone:
                label = f"Delete its files too, in {root}"
                options = [InputField(name="with_files", label=label, type=FieldType.BOOL)]
            text = f"Delete the site {site.name} on {place.name}?"
            if not site.made:
                text += " Majakka did not make it, and keeps no copy. You can also turn it off."
            return ActionResult(message="", ask=Question(text=text, options=options))
        changes: list[Change] = [state.Remove(site.path, site.sum)]
        changes += [state.Remove(link) for link in site.links]
        async with self._connect(place.host) as t:
            more = await self._change(t, place, now, changes)
            if params.get("with_files") == "true" and root and alone:
                command = files.remove_root_command(_site_spot(now, model.check_root(root)))
                result = await t.run(command, sudo=True, timeout=_SECONDS)
                if problem := files.failure(result.stdout, "But not all files could be deleted"):
                    more += f" {problem}"
        return ActionResult(message=f"Deleted {site.name}.{more}", href=pages.HOME)

    # ------------------------------------------------------------------ files
    def _folder(self, now: State, site: SiteFile, params: dict[str, str]) -> tuple[str, Spot, str]:
        """Of a site, as nginx calls it and as the host does, and the folder in it."""
        root = params.get("root", "")
        if root not in site.roots:
            raise ValueError("This is not a folder of the site. Reload the page.")
        return root, _site_spot(now, root), files.check_folder(params.get("folder", ""))

    async def _edit_files(
        self, place: Place, now: State, site: SiteFile, action: str, params: dict[str, str]
    ) -> ActionResult:
        root, spot, folder = self._folder(now, site, params)
        chosen = [files.check_part(x) for x in params.get("selected", "").splitlines()]
        if action == "delete_files":
            if not chosen:
                raise ValueError("Select what to delete.")
            command = files.delete_command(spot, folder, chosen)
            done = f"Deleted {_count(len(chosen))}."
        elif action == "rename":
            if len(chosen) != 1:
                raise ValueError("Select one file or folder to rename.")
            new = files.check_part(params.get("new_name", "").strip())
            command = files.rename_command(spot, folder, chosen[0], new)
            done = f"Renamed {chosen[0]} to {new}."
        elif action == "make_folder":
            new = files.check_part(params.get("name", "").strip())
            command, done = files.folder_command(spot, folder, new), f"Created {new}."
        else:
            raise ValueError(f"Unknown action: {action}")
        async with self._connect(place.host) as t:
            result = await t.run(command, sudo=True, timeout=_SECONDS)
        if problem := files.failure(result.stdout, "This did not work"):
            raise ChangeError(problem)
        return ActionResult(message=done, view={"root": root, "folder": folder})

    async def panel_upload(
        self, panel_id: str, action: str, params: dict[str, str], files: Sequence[UploadedFile]
    ) -> ActionResult:
        try:
            return await self._upload(params, files)
        except (ChangeError, ValueError) as exc:
            return ActionResult(ok=False, message=str(exc), persistent=True)

    async def _upload(
        self, params: dict[str, str], uploaded: Sequence[UploadedFile]
    ) -> ActionResult:
        place = self._place(params.get("host"))
        now = self._state(place) if place else None
        site = now.site(params.get("path", "")) if now else None
        if place is None or now is None or site is None:
            raise ValueError("This site is no longer there. Reload the page.")
        root, spot, folder = self._folder(now, site, params)
        if sum(len(f.data) for f in uploaded) > self._largest() * 1_000_000:
            raise ValueError(f"At most {self._largest()} MB at a time.")
        unpack = params.get("unpack") == "true"
        archive, count = await asyncio.to_thread(
            files.pack, uploaded, unpack=unpack, top=not folder
        )
        command = files.upload_command(spot, folder, params.get("replace") == "true")
        async with self._connect(place.host) as t:
            result = await t.run(command, sudo=True, timeout=_UPLOAD_SECONDS, stdin=archive)
        if problem := files.failure(result.stdout, "The upload did not work"):
            raise ChangeError(problem)
        said = f"Uploaded {_count(count)} to {site.name}."
        return ActionResult(message=said, view={"root": root, "folder": folder})

    # ------------------------------------------------------------------ access lists
    async def _create_list(self, place: Place, now: State, params: dict[str, str]) -> ActionResult:
        name = model.check_name(params.get("name", ""))
        if now.list_(name):
            raise ValueError("There is an access list with this name.")
        spec = Access(
            name=name,
            satisfy=_satisfy(params),
            sources=_sources(params.get("sources", "")),
        )
        now.spot(model.access_file(name, now.base or model.BASE))
        changes: list[Change] = []
        user, password = params.get("username", "").strip(), params.get("password", "")
        if user or password:
            changes.append(
                state.SetUser(
                    model.users_file(name, now.base),
                    model.check_user(user),
                    model.check_password(password),
                )
            )
        text = model.render_access(spec, bool(changes), now.base)
        changes.append(state.Write(model.access_file(name, now.base), text))
        async with self._connect(place.host) as t:
            more = await self._change(t, place, now, changes)
        return ActionResult(
            message=f"Added {name}. Choose it on the page of a server or location.{more}",
            href=pages.list_href(place, name),
        )

    async def _edit_list(
        self, place: Place, now: State, item: AccessFile, action: str, params: dict[str, str]
    ) -> ActionResult:
        name, users = item.spec.name, set(item.users)
        spec = item.spec.model_copy(deep=True)
        changes: list[Change] = []
        if action == "add_sources":
            spec.sources = _sources(" ".join([*spec.sources, params.get("sources", "")]))
        elif action == "set_match":
            spec.satisfy = _satisfy(params)
        elif action == "set_user":
            user = model.check_user(params.get("username", ""))
            password = model.check_password(params.get("password", ""))
            users.add(user)
            if len(users) > model.MAX_USERS:
                raise ValueError(f"At most {model.MAX_USERS} users.")
            changes.append(state.SetUser(model.users_file(name, now.base), user, password))
        else:
            for key in params.get("selected", "").splitlines():
                kind, _, who = key.partition(" ")
                if kind == "address" and who in spec.sources:
                    spec.sources.remove(who)
                elif kind == "user" and who in users:
                    users.remove(who)
                    changes.append(state.RemoveUser(model.users_file(name, now.base), who))
                else:
                    raise ValueError("The list has changed. Reload the page.")
        if item.edited and params.get("confirmed") != "true":
            text = "This list was changed by hand since Majakka wrote it. Overwrite those changes?"
            return ActionResult(message="", ask=Question(text=text))
        text = model.render_access(spec, bool(users), now.base)
        # Last, so that a list never asks for the password of someone who is not there yet.
        changes.append(state.Write(model.access_file(name, now.base), text, item.sum))
        async with self._connect(place.host) as t:
            more = await self._change(t, place, now, changes)
        return ActionResult(message=f"Changed {name}.{more}")

    async def _delete_list(self, place: Place, now: State, item: AccessFile) -> ActionResult:
        name = item.spec.name
        users = state.Remove(model.users_file(name, now.base))
        return await self._delete_part(place, components.ACCESS, name, item.sum, [users])

    async def _delete_part(
        self, place: Place, kind: str, name: str, sum_: str, more: list[Change]
    ) -> ActionResult:
        async with self._connect(place.host) as t:
            now = await self._read_place(t, place)  # a site that uses it would let nginx fail
            if used := now.uses(name, kind):
                raise ValueError(f"{used[0].name} uses this.")
            file = state.Remove(model.component_file(kind, name, now.base), sum_)
            said = await self._change(t, place, now, [file, *more])
        return ActionResult(message=f"Deleted {name}.{said}", href=pages.HOME)

    # ------------------------------------------------------------------ other components
    async def _save_component(
        self, place: Place, now: State, params: dict[str, str]
    ) -> ActionResult:
        kind = components.KINDS.get(params.get("kind", ""))
        if kind is None or kind.check is None:
            raise ValueError("Choose the type of the component.")
        old = None
        if there := params.get("component", ""):
            if (old := now.component(kind.id, there)) is None:
                raise ValueError("This component is no longer there. Reload the page.")
        name = old.name if old else model.check_name(params.get("name", ""))
        if not old and name in now.names(kind.id):
            raise ValueError(f"There is a {kind.title.lower()} with this name.")
        try:
            spec = kind.check(params)
        except ValidationError as exc:
            raise ValueError("Choose one of the choices.") from exc
        lines = "\n".join(kind.lines(spec))
        path = model.component_file(kind.id, name, now.base or model.BASE)
        now.spot(path)
        if old and old.edited and params.get("confirmed") != "true":
            text = "This was changed by hand since Majakka wrote it. Overwrite those changes?"
            return ActionResult(message="", ask=Question(text=text))
        text = model.component_text(spec, f"{lines}\n")
        async with self._connect(place.host) as t:
            change = state.Write(path, text, old.sum if old else "")
            more = await self._change(t, place, now, [change])
        if old:
            count = len(now.uses(name, kind.id))
            where = f" It counts for {_count(count, 'site')} now." if count else ""
            return ActionResult(message=f"Saved {name}.{where}{more}")
        return ActionResult(
            message=f"Added {name}. Choose it on the page of a server or location.{more}",
            href=pages.component_href(place, kind.id, name),
        )

    async def _delete_component(
        self, place: Place, now: State, params: dict[str, str]
    ) -> ActionResult:
        item = now.component(params.get("kind", ""), params.get("component", ""))
        if item is None:
            raise ValueError("This component is no longer there. Reload the page.")
        return await self._delete_part(place, item.kind, item.name, item.sum, [])


PLUGIN = NginxPlugin


def _count(number: int, what: str = "item") -> str:
    return f"1 {what}" if number == 1 else f"{number} {what}s"


# Each takes the file, where in it, and what the user entered. It returns the new text, and what
# to open if something was added.
def _add_server(live: Live, at: str, given: dict[str, str]) -> tuple[str, str]:
    text = edit.add_server(live.text, ["listen 80;"])
    return entities.save_server(text, _last(text, "", "server"), given, live.state), "server"


def _add_location(live: Live, at: str, given: dict[str, str]) -> tuple[str, str]:
    text = edit.add_location(live.text, at, entities.location_args(given))
    return entities.save_location(text, _last(text, at, "location"), given), "location"


def _last(text: str, at: str, what: str) -> str:
    if what == "server":
        return str(len(servers(parse(text))) - 1)
    return f"{at}.{len(edit.locations(edit.find(text, at))) - 1}"


def _remove_block(live: Live, at: str, given: dict[str, str]) -> tuple[str, str]:
    if "." not in at and len(servers(parse(live.text))) < 2:
        raise ValueError("This is the only server of the site. Delete the site instead.")
    return edit.remove_block(live.text, at), ""


_EDITS: dict[str, Callable[[Live, str, dict[str, str]], tuple[str, str]]] = {
    "add_server": _add_server,
    "add_location": _add_location,
    "save_server": lambda x, at, g: (entities.save_server(x.text, at, g, x.state), ""),
    "save_location": lambda x, at, g: (entities.save_location(x.text, at, g), ""),
    "save_components": lambda x, at, g: (entities.save_components(x.text, at, g, x.state), ""),
    "save_setting": lambda x, at, g: (
        entities.save_setting(x.text, at, g.get("setting", ""), g.get("value", "")),
        "",
    ),
    "remove_setting": lambda x, at, g: (
        entities.remove_setting(x.text, at, g.get("number", "")),
        "",
    ),
    "remove_block": _remove_block,
}
_DONE = {
    "add_server": "Added the server.",
    "add_location": "Added the location.",
    "save_server": "Saved the server.",
    "save_location": "Saved the location.",
    "save_components": "Saved the components.",
    "save_setting": "Saved the setting.",
    "remove_setting": "Removed the setting.",
    "remove_block": "Deleted.",
}


def _check_new(now: State, name: str) -> None:
    taken = {x.path.rsplit("/", 1)[1].removesuffix(state.OFF) for x in now.sites}
    if f"{name}.conf" in taken:
        raise ValueError("There is a site with this name.")


def _certificate_href(place: Place, site: SiteFile, query: dict[str, str]) -> str:
    return pages.href("certificate", place, site=site.name, path=site.path, **query)


def _secure(text: str, at: str) -> str:
    """The server for HTTPS with the same names: this one, or the one that visitors are sent on to.
    Empty if there is none yet."""
    if entities.is_tls(edit.find(text, at)):
        return at
    names = set(_server_names(text, at))
    for n, d in enumerate(servers(parse(text))):
        if names and entities.is_tls(d) and names == set(_server_names(text, str(n))):
            return str(n)
    return ""


def _plain_only(d: Directive) -> bool:
    """Whether Let's Encrypt can visit it for all of its names."""
    return not any("*" in n for x in d.all("server_name") for n in x.args)


def _server_names(text: str, at: str) -> list[str]:
    found = [n for d in edit.find(text, at).all("server_name") for n in d.args]
    return [n for n in dict.fromkeys(found) if n not in ("", "_")]


def _port_80(now: State) -> str:
    """The port of this nginx that visitors reach on port 80."""
    ports = now.container.ports if now.container else {}
    return str(next((p for p in ports if now.outside(p) == 80), 80))


def _certificate_name(live: Live, at: str) -> str:
    """For certbot: the one that the server has, or a new one."""
    now = entities.certificate(edit.find(live.text, at))
    if now not in ("", entities.OWN):
        return now
    taken = {c.lineage for c in live.state.certificates}
    first = _server_names(live.text, at)[0].removeprefix("*.")
    return next(n for n in (live.site.name.lower(), first, f"{first}-majakka") if _free(n, taken))


def _free(name: str, taken: set[str]) -> bool:
    return model.NAME.fullmatch(name) is not None and name not in taken


def _satisfy(params: dict[str, str]) -> Any:
    if params.get("satisfy") not in pages.SATISFY:
        raise ValueError("Choose how the list matches.")
    return params["satisfy"]


def _sources(value: str) -> list[str]:
    found = model.check_sources(value)
    if len(found) > model.MAX_SOURCES:
        raise ValueError(f"At most {model.MAX_SOURCES} addresses.")
    return found


def _site_spot(now: State, root: str) -> Spot:
    """The folder of a site on the host. Raises ValueError if it cannot be one."""
    spot = now.spot(root)
    if now.container:
        model.check_source(spot.path)
    return spot
