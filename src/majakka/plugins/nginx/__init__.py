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
from collections.abc import AsyncIterator, Sequence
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

from . import files, model, pages, state
from .conf import ConfError
from .container import Spot
from .model import Access
from .pages import Place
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
_LOCAL = (".local", ".lan", ".internal", ".localhost", ".localdomain", ".home.arpa", ".test")
_SECONDS = 25  # for what a button does: core waits 30
_UPLOAD_SECONDS = 280  # and 300 for an upload
_MAX_OUTPUT = 20_000
_NO_CONTAINER = "-"  # no container has this name
_CONTAINER = InputField(name="container", label="Container", max_length=200)


class ChangeError(Exception):
    """Something was not changed. With a message for the user."""


class NginxPlugin(Plugin):
    manifest = PluginManifest(
        id="nginx",
        short_name="nginx",
        long_name="Nginx",
        icon=_ICON,
        version="0.1.1",
        author="Majakka contributors",
        capabilities=[Capability.WEB_SERVER, Capability.PROXY, Capability.CERTIFICATES],
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/nginx",
        description="Manages nginx on Linux hosts, installed or in Docker: static sites with their "
        "files, reverse proxies, access lists by address and password, and certificates from "
        "Let's Encrypt.",
        tier=PluginTier.CORE,
        api_version="8.12",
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
                    _CONTAINER,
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
            ActionSpec(
                short_name="save",
                name="Save a site",
                description="Add or change a site.",
            ),
            ActionSpec(
                short_name="attach",
                name="Choose who gets in",
                description="Set the access list of a site that Majakka did not make.",
            ),
            ActionSpec(short_name="enable", name="Turn on a site"),
            ActionSpec(short_name="disable", name="Turn off a site"),
            ActionSpec(short_name="delete", name="Delete a site"),
            ActionSpec(short_name="upload", name="Upload files to a site"),
            ActionSpec(short_name="delete_files", name="Delete files of a site"),
            ActionSpec(short_name="rename", name="Rename a file of a site"),
            ActionSpec(short_name="make_folder", name="Make a folder in a site"),
            ActionSpec(
                short_name="new_list", name="Add an access list", description="Go to its page."
            ),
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
            PageSpec(id="files", title="Files of", about="site"),
            PageSpec(id="new_list", title="Add an access list"),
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
                id="access_lists",
                title="Access lists",
                description="Who gets into which sites, by address or password.",
                width=6,
                height=4,
                fit="height",
                refresh_seconds=60,
                actions=["new_list"],
                kind="table",
            ),
            PanelSpec(
                id="certificates",
                title="Certificates",
                description="The certificates that nginx or certbot has, and when they end.",
                width=6,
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
                actions=["save"],
                kind="form",
            ),
            PanelSpec(
                id="site",
                title="Settings",
                width=8,
                height=8,
                fit="height",
                page="site",
                actions=["save", "attach", "delete", "files"],
                kind="form",
            ),
            PanelSpec(
                id="https",
                title="Certificate",
                width=4,
                height=4,
                fit="height",
                page="site",
                actions=["certificate"],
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
                id="new_list",
                title="New access list",
                width=12,
                height=6,
                fit="height",
                page="new_list",
                actions=["create_list"],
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
                return await self._certificate(place, str(inputs.get("path", "")), dry_run)
            if action == "renew":
                return await self._renew(place, str(inputs.get("name", "")))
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

    def _no_certificate(self, now: State, site: SiteFile) -> str:
        """Why there cannot be one from Let's Encrypt, or an empty text."""
        spec, chosen = site.spec, self.ctx.settings()
        if spec is None or site.edited:
            return (
                "Majakka gets certificates for sites that it made, and that were not changed "
                "by hand since."
            )
        if not now.certbot:
            certs = now.on_host(state.LETSENCRYPT)
            if certs is None or certs.path != state.LETSENCRYPT:
                return (
                    f"First give the container the folder {state.LETSENCRYPT} of its host, at the "
                    "same path: certbot runs on the host, and puts the certificates there."
                )
            return "Install the package certbot on this host first."
        if not chosen.get("agreed") or not _EMAIL.fullmatch(str(chosen.get("email", ""))):
            return (
                "An administrator first has to enter an email address and agree to the terms "
                "of Let's Encrypt, in the settings of this plugin."
            )
        if not site.enabled or not now.running:
            return "Turn on the site and start nginx first: Let's Encrypt visits it."
        box = now.container
        if spec.port != 80 if now.outside(spec.port) == spec.port else now.outside(spec.port) != 80:
            return "Let's Encrypt only visits port 80, and this site has another HTTP port."
        if box and box.ports and box.outside(spec.port) is None:
            return f"Let's Encrypt visits port 80 of the host. Publish port {spec.port} there."
        for d in spec.domains:
            try:
                ipaddress.ip_address(d)
                public = False
            except ValueError:
                public = "." in d and "*" not in d and "_" not in d and not d.endswith(_LOCAL)
            if not public:
                return (
                    f"Let's Encrypt cannot check {d} this way: it needs a public name, without a *."
                )
        return ""

    async def _certificate(self, place: Place, path: str, dry_run: bool) -> ActionResult:
        async with self._connect(place.host) as t:
            now = await self._read_place(t, place)
            site = now.site(path)
            if site is None or site.spec is None:
                raise ChangeError("This site is no longer there.")
            if blocked := self._no_certificate(now, site):
                raise ChangeError(blocked)
            spec = site.spec
            command = state.certificate_command(
                now, spec.name, spec.domains, str(self.ctx.settings()["email"]), dry_run
            )
            result = await t.run(command, sudo=True, timeout=800)
            output = result.stdout.strip()[-_MAX_OUTPUT:]
            if not result.ok:
                text = "Let's Encrypt did not give a certificate. See the output."
                return ActionResult(ok=False, message=text, output=output)
            if dry_run:
                return ActionResult(message="The test worked.", output=output)
            now = await self._read_place(t, place)
            site = now.site(path)
            if site is None or site.spec != spec:
                raise ChangeError(
                    "The certificate is there, but the site changed meanwhile: "
                    "choose the certificate on its page."
                )
            if spec.certificate != spec.name:
                spec = spec.model_copy(update={"certificate": spec.name})
                text = model.render_site(spec, now.traits)
                await self._change(t, place, now, [state.Write(path, text, site.sum)])
        return ActionResult(message=f"{spec.name} has a certificate, and HTTPS.", output=output)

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
        if panel_id == "access_lists":
            return pages.access_lists(found)
        if panel_id == "certificates":
            return pages.certificates(found)
        place, now = next(((p, s) for p, s in found if p.id == view.get("host")), (None, None))
        if panel_id in ("new", "new_list"):
            if place is None and len(found) == 1:
                place, now = found[0]
            if panel_id == "new":
                return pages.new_site(found, place, now)
            return pages.new_list(found, place)
        if place is None or now is None:
            return pages.message("There is no nginx here, or it was not read yet.")
        if panel_id == "access":
            item = now.list_(view.get("list", ""))
            if item is None:
                return pages.message("This access list is no longer there.")
            return pages.access(place, now, item)
        site = now.site(view.get("path", ""))
        if site is None:
            return pages.message("This site is no longer there.")
        if panel_id == "site":
            return pages.site(place, now, site)
        if panel_id == "https":
            return pages.https(place, now, site, self._no_certificate(now, site))
        return await self._files(place, now, site, view)

    async def _files(
        self, place: Place, now: State, site: SiteFile, view: dict[str, str]
    ) -> PanelContent:
        """Read when the page shows them, and not kept."""
        if not site.roots:
            return pages.message("This site has no folder of its own whose files can be managed.")
        root = view.get("root") or site.roots[0]
        if root not in site.roots:
            return pages.message("This is not a folder of the site.")
        try:
            folder, spot = files.check_folder(view.get("folder", "")), _site_spot(now, root)
        except ValueError as exc:
            return pages.message(str(exc))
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
        if action in ("new", "new_list"):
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
        if action == "save":
            return await self._save(place, now, params)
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
            if blocked := self._no_certificate(now, site):
                raise ValueError(blocked)
            inputs = only | {"path": site.path, "dry_run": params.get("dry_run") == "true"}
            job = await self.ctx.start_job("certificate", [place.host], inputs)
            return ActionResult(message="Asking Let's Encrypt…", job_id=job)
        if action == "files":
            return ActionResult(message="Opened.", href=pages.files_href(place, site))
        if action in ("enable", "disable"):
            return await self._toggle(place, now, site, action == "enable")
        if action == "attach":
            return await self._attach(place, now, site, params.get("access", ""))
        if action == "delete":
            return await self._delete(place, now, site, params)
        if action == "upload":
            raise ValueError("Choose files to upload first.")
        return await self._edit_files(place, now, site, action, params)

    # ------------------------------------------------------------------ sites
    async def _save(self, place: Place, now: State, params: dict[str, str]) -> ActionResult:
        path = params.get("path", "")
        old = now.site(path)
        if path and (old is None or old.spec is None):
            raise ValueError("This site is no longer there. Reload the page.")
        name = old.spec.name if old and old.spec else params.get("name", "")
        certificates = [c.lineage for c in now.certificates if c.lineage]
        spec = model.check_site(
            params, name, certificates, [a.spec.name for a in now.access], now.www
        )
        if old is None and any(
            x.path.rsplit("/", 1)[1].startswith(f"{spec.name}.conf") for x in now.sites
        ):
            raise ValueError("There is a site with this name.")
        for other in now.sites:
            if other.enabled and other.path != path and (both := _shared(spec, other)):
                raise ValueError(f"The site {other.name} has {both} already.")
        if spec.root:
            _site_spot(now, spec.root)  # it says so if there can be no files
            _check_overlap(spec, path, now)
        if old and old.edited and params.get("confirmed") != "true":
            text = "This file was changed by hand since Majakka wrote it. Overwrite those changes?"
            return ActionResult(message="", ask=Question(text=text))
        text = model.render_site(spec, now.traits)
        changes: list[Change]
        if old:
            changes = [state.Write(path, text, old.sum)]
        elif now.layout == "sites":
            path = f"{state.SITES}/{spec.name}.conf"
            link = state.LinkTo(f"{state.ENABLED}/{spec.name}.conf", path)
            changes = [state.Write(path, text), link]
        else:
            path = f"{state.CONF_D}/{spec.name}.conf"
            changes = [state.Write(path, text)]
        async with self._connect(place.host) as t:
            more = await self._change(t, place, now, changes, folder=spec.root)
        box = now.container
        ports = [spec.port] + ([spec.https_port] if spec.certificate else [])
        if box and box.ports and (closed := [str(p) for p in ports if box.outside(p) is None]):
            more += f" The container does not publish port {' and '.join(closed)}."
        if old:
            return ActionResult(message=f"Saved {spec.name}.{more}")
        made = SiteFile(path=path, sum="", spec=spec)
        to = pages.files_href(place, made) if spec.root else pages.site_href(place, made)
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

    async def _attach(self, place: Place, now: State, site: SiteFile, name: str) -> ActionResult:
        now.spot(site.path)
        if site.spec or site.problem:
            raise ValueError("The access list of this site cannot be set here.")
        if name and now.list_(name) is None:
            raise ValueError("This access list is no longer there. Reload the page.")
        async with self._connect(place.host) as t:
            result = await t.run(state.read_file_command(now, site.path), sudo=True, timeout=10)
            try:
                data = base64.b64decode(result.stdout.strip(), validate=True)
                text = state.set_access(data.decode(), name, now.base)
            except (binascii.Error, UnicodeDecodeError, ConfError) as exc:
                raise ValueError("This file cannot be read as text, so it stays as it is.") from exc
            if text.encode() == data:
                return ActionResult(message="Nothing was changed.")
            if name and model.access_file(name, now.base) not in text:
                raise ValueError("This site only redirects, so there is nothing to protect.")
            change = state.Write(site.path, text, model.digest(data))
            more = await self._change(t, place, now, [change])
        said = f"{site.name} uses the list {name}." if name else f"{site.name} has no list."
        return ActionResult(message=said + more)

    async def _delete(
        self, place: Place, now: State, site: SiteFile, params: dict[str, str]
    ) -> ActionResult:
        if site.spec is None:
            raise ValueError("Majakka only deletes sites that it made. Turn it off instead.")
        root = site.spec.root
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
            message=f"Added {name}. Choose it on the page of a site.{more}",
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
        async with self._connect(place.host) as t:
            now = await self._read_place(t, place)  # a site that uses it would let nginx fail
            if used := now.uses(name):
                raise ValueError(f"{used[0].name} uses this list.")
            changes: list[Change] = [
                state.Remove(model.access_file(name, now.base), item.sum),
                state.Remove(model.users_file(name, now.base)),
            ]
            more = await self._change(t, place, now, changes)
        return ActionResult(message=f"Deleted {name}.{more}", href=pages.HOME)


PLUGIN = NginxPlugin


def _count(number: int) -> str:
    return "1 item" if number == 1 else f"{number} items"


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


def _check_overlap(spec: model.Site, path: str, now: State) -> None:
    """Another site that has the same files would show them to those whom the list keeps out."""
    mine = {spec.access} - {""}
    for other in now.sites:
        if other.path == path or not other.enabled or mine == set(other.access):
            continue
        for server in other.servers:
            root = server.root.rstrip("/")
            if root and (
                f"{spec.root}/".startswith(f"{root}/") or root.startswith(spec.root + "/")
            ):
                raise ValueError(
                    f"The site {other.name} has the files in {root} too, and lets others in than "
                    "this one. Use a folder apart from it, or the same access list for both."
                )


def _shared(spec: model.Site, other: SiteFile) -> str:
    """A domain that both have on the same port: nginx would ignore one of the two."""
    ports = {str(spec.port)} | ({str(spec.https_port)} if spec.certificate else set())
    for server in other.servers:
        if ports & {pages.port_of(x) for x in server.listens or ["80"]}:
            for name in spec.domains:
                if name in server.names:
                    return name
    return ""
