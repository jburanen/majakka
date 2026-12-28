"""Nginx UI: its sites, who gets in to each, and the rules and users that decide it.

A core plugin: it ships with Majakka, and uses nothing but the public plugin API. It asks the API of
Nginx UI (nginxui.com) at the address in its settings, see api.py: Nginx UI is no host in Majakka,
and is often a container. It reaches the nodes of a cluster through it too. Nginx UI tests each
change with nginx and undoes one that nginx refuses. The rules are those of its plugin Access Gate,
see rules.py, so both can be used side by side.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from majakka.core.models import Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    Buttons,
    Capability,
    CertificateSource,
    Change,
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
    Text,
    pem,
)

from . import pages, passwords, rules
from .api import Address, Api, ApiError, File, parse_url
from .conf import ConfError
from .rules import Rule
from .state import MAIN, Found, Server, Site, State

# A window with the N of nginx.
_ICON = (  # the N of Nginx UI's logo, a little bolder so it can be read when small
    '<rect x="2.5" y="2.5" width="19" height="19" rx="5" stroke-width="1.6"/>'
    '<path transform="translate(4.22 3.09) scale(.05)" fill="currentColor" stroke-width="7" '
    'd="M89.14 60.38L222.46 252.11h.99V60.38h27.06v235.62h-27.72L88.81 102.29h-.99v193.71'
    'h-27.06V60.38h28.38Z"/>'
)
_KEY = "nginx_ui"
_ON_SITES = ("protect", "unprotect", "enable", "maintenance", "disable")
_AT_ONCE = 6  # requests at the same time
SHOW_TIME = 9  # seconds to read what a page shows
NO_ADDRESS = "Enter the address of Nginx UI and an access token in the settings of this plugin."
PLAIN = (
    "The address starts with http://, so anyone on the way could read the access token. Use "
    "https://, or allow it in the settings of this plugin."
)


_SITES = InputField(
    name="sites",
    label="Sites",
    help="Their names, separated by commas. For the site of one node: node/name.",
    placeholder="www.example.com",
    required=True,
    max_length=20_000,
)
_PART = InputField(
    name="part",
    label="Part",
    help="Only this server or location: 0 is the first server, and 0.1 its second location. "
    "Empty: all servers.",
    max_length=20,
)


class NginxUiPlugin(Plugin):
    manifest = PluginManifest(
        id="nginx_ui",
        short_name="nginx-ui",
        long_name="Nginx UI",
        icon=_ICON,
        version="0.1.1",
        description="The sites of Nginx UI and its nodes, and who gets in to each: networks that "
        "need no password, and users for everyone else.",
        author="Majakka contributors",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/nginx_ui",
        tier=PluginTier.CORE,
        api_version="8.13",
        capabilities=[Capability.PROXY, Capability.WEB_SERVER],
        refresh=RefreshSpec(action="list"),
        sidebar=True,
        settings=[
            InputField(
                name="url",
                label="Address",
                placeholder="https://nginx-ui.example.lan",
                max_length=300,
                help="Of Nginx UI, as Majakka reaches it. For a container, that is its published "
                "port on the Docker host, or its name in a network that Majakka is in too.",
            ),
            InputField(
                name="token",
                label="Access token",
                type=FieldType.SECRET,
                max_length=500,
                help="Make one in Nginx UI as an administrator. The scope api:read is enough to "
                "see sites and rules. To change them, and to see users, it needs api:write.",
            ),
            InputField(
                name="certificate",
                label="Trusted certificate",
                lines=6,
                max_length=20_000,
                fetch_certificate=True,
                help="Only if the system does not trust the certificate of Nginx UI, such as one "
                "that it made itself.",
            ),
            InputField(
                name="plain",
                label="Allow an address with http://",
                type=FieldType.BOOL,
                default=False,
                help="Only in a network that you trust: others in it could read the access token.",
            ),
        ],
        actions=[
            ActionSpec(
                short_name="list",
                name="Read sites and rules",
                description="Read the sites of Nginx UI and its nodes, and who gets in to each.",
                workflow=True,
                reads_only=True,
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="protect",
                name="Protect sites with a rule",
                description="Only let in who the rule lets in: its networks, its users, or both.",
                workflow=True,
                inputs=[
                    _SITES,
                    InputField(name="rule", label="Rule", required=True, max_length=100),
                    _PART,
                ],
                timeout_seconds=1800,
            ),
            ActionSpec(
                short_name="unprotect",
                name="Take rules away from sites",
                description="Take the rules away. Without another limit, the sites are then "
                "open to everyone who can reach them.",
                workflow=True,
                inputs=[_SITES, _PART],
                timeout_seconds=1800,
            ),
            ActionSpec(
                short_name="enable",
                name="Enable sites",
                workflow=True,
                inputs=[_SITES],
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="maintenance",
                name="Put sites in maintenance",
                description="Visitors see the maintenance page of Nginx UI, until the sites are "
                "enabled again.",
                workflow=True,
                inputs=[_SITES],
                timeout_seconds=900,
            ),
            ActionSpec(
                short_name="disable",
                name="Disable sites",
                workflow=True,
                inputs=[_SITES],
                timeout_seconds=900,
            ),
            ActionSpec(short_name="new_rule", name="Open the page to add a rule"),
            ActionSpec(short_name="add_rule", name="Add a rule"),
            ActionSpec(short_name="save_rule", name="Change a rule"),
            ActionSpec(
                short_name="rename",
                name="Rename a rule",
                description="Also in the sites that use it.",
                inputs=[
                    InputField(name="rule", label="Rule", required=True, max_length=100),
                    InputField(name="name", label="New name", required=True, max_length=60),
                ],
                timeout_seconds=1800,
            ),
            ActionSpec(short_name="delete_rule", name="Delete a rule"),
            ActionSpec(short_name="set_user", name="Set a user"),
            ActionSpec(short_name="remove_users", name="Remove users"),
        ],
        pages=[
            PageSpec(id="site", title="Site", about="site"),
            PageSpec(id="rule", title="Rule", about="rule"),
            PageSpec(id="add_rule", title="Add a rule"),
        ],
        panels=[
            PanelSpec(
                id="overview",
                title="Nginx UI",
                description="How many sites there are, and how many are open to everyone.",
                min_width=360,
                width=6,
                height=2.5,
                fit="height",
                refresh_seconds=60,
                actions=["list"],
                kind="glance",
            ),
            PanelSpec(
                id="access",
                title="Sites by Access",
                description="A ring of all sites, by what decides who gets in: public, or a rule, "
                "an access list or a password file. Click a part to see only those sites.",
                min_width=260,
                width=3,
                height=2.5,
                refresh_seconds=60,
                shares=pages.FILTERS,
                kind="ring",
            ),
            PanelSpec(
                id="types",
                title="Sites by Type",
                description="A ring of all sites, by what visitors get: another server (reverse "
                "proxy), files on the server of nginx, or a redirect. Click a part to see only "
                "those sites.",
                min_width=260,
                width=3,
                height=2.5,
                refresh_seconds=60,
                shares=pages.FILTERS,
                kind="ring",
            ),
            PanelSpec(
                id="sites",
                title="Sites",
                description="Each site and who gets in. Protect sites with a rule, or turn them "
                "on or off.",
                min_width=480,
                width=12,
                height=7,
                fit="height",
                refresh_seconds=60,
                actions=["list", *_ON_SITES],
                shares=pages.FILTERS,
                kind="table",
            ),
            PanelSpec(
                id="rules",
                title="Rules",
                description="Which networks get in, who has to sign in, or both.",
                min_width=480,
                width=12,
                height=4,
                fit="height",
                refresh_seconds=60,
                actions=["new_rule", "delete_rule"],
                kind="table",
            ),
            PanelSpec(
                id="site",
                title="Servers and locations",
                page="site",
                width=12,
                height=6,
                fit="height",
                refresh_seconds=30,
                actions=["protect", "unprotect"],
                kind="table",
            ),
            PanelSpec(
                id="rule",
                title="Who gets in",
                page="rule",
                width=6,
                height=7,
                fit="height",
                actions=["save_rule", "rename"],
                kind="form",
            ),
            PanelSpec(
                id="users",
                title="Users",
                page="rule",
                width=6,
                height=7,
                fit="height",
                actions=["set_user", "remove_users"],
                kind="table",
            ),
            PanelSpec(
                id="add_rule",
                title="Rule",
                page="add_rule",
                width=12,
                height=7,
                fit="height",
                actions=["add_rule"],
                kind="form",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._last: State | None = None
        self._error = ""  # why the last read failed
        self._lock = asyncio.Lock()  # one change at a time

    # ------------------------------------------------------------------ lifecycle
    async def setup(self) -> None:
        if entry := await self.ctx.cache.get(_KEY):
            try:
                self._last = State.model_validate(entry.value)
            except ValidationError:  # from another version of the plugin
                await self.ctx.cache.delete(_KEY)

    def _setting(self, name: str) -> str:
        return str(self.ctx.settings().get(name) or "").strip()

    def _state(self) -> State | None:
        state = self._last
        return state if state and state.url == self._setting("url") else None

    def _ready(self) -> bool:
        return bool(self._setting("url") and self.ctx.secret("token"))

    def can_refresh(self) -> bool:
        return self._ready()

    async def certificate_source(self, field: str, values: dict[str, Any]) -> CertificateSource:
        try:
            at = parse_url(str(values.get("url") or ""))
        except ApiError as exc:
            raise ValueError(str(exc)) from exc
        if not at.tls:
            raise ValueError("An address with http:// has no certificate.")
        return CertificateSource(at.host, at.port)

    # ------------------------------------------------------------------ asking
    def _address(self) -> Address:
        if not self._ready():
            raise ApiError(NO_ADDRESS)
        at = parse_url(self._setting("url"))
        if not at.tls and self.ctx.settings().get("plain") is not True:
            raise ApiError(PLAIN)
        return at

    @asynccontextmanager
    async def _open(self, node: int = 0) -> AsyncIterator[Api]:
        at, token = self._address(), self.ctx.secret("token")
        assert token is not None
        headers = {"Authorization": f"Bearer {token.reveal()}"}
        if node:
            headers["X-Node-ID"] = str(node)
        certificate = pem(self._setting("certificate")) if at.tls else None
        async with self.ctx.transports.open_server_api(
            at.host, port=at.port, headers=headers, certificate=certificate or None, tls=at.tls
        ) as http:
            yield Api(http, at.prefix)

    def _node(self, name: str) -> int:
        """Raises ValueError."""
        state = self._state()
        found = next((s for s in state.servers if s.name == name), None) if state else None
        if found is None:
            raise ValueError(f"There is no server {name[:80]}. Read the sites again.")
        return found.id

    async def _servers(self, api_: Api) -> list[Server]:
        found, names = [Server(id=0, name=MAIN)], {MAIN}
        try:
            nodes = await api_.rows("/nodes", {"page_size": "200"})
        except ApiError as exc:
            if exc.status != 404:
                raise
            nodes = []
        for n in nodes:
            if n.get("enabled") is False or not str(n.get("id") or "").isdecimal():
                continue
            name = " ".join(str(n.get("name") or f"node {n['id']}").replace("/", "-").split())[:80]
            if name in names:
                name = f"{name} ({n['id']})"
            names.add(name)
            found.append(Server(id=int(n["id"]), name=name))
        return found

    async def _read(self) -> State:
        url = self._setting("url")
        async with self._open() as api_:
            state = State(url=url, read_at=datetime.now(UTC), servers=await self._servers(api_))
        await asyncio.gather(*(self._read_server(state, s) for s in state.servers))
        state.sites.sort(key=lambda s: (s.name.lower(), s.server))
        state.rules.sort(key=lambda r: (r.file, [s.name for s in state.servers].index(r.server)))
        self._last, self._error = state, ""
        try:
            await self.ctx.cache.set(_KEY, state.model_dump(mode="json"))
        except ValueError as exc:  # too large: it stays in memory
            self.ctx.logger.warning("nginx_ui.not_cached", error=str(exc))
        return state

    async def _read_server(self, state: State, server: Server) -> None:
        try:
            async with self._open(server.id) as api_:
                await self._read_all(api_, state, server.name)
        except ApiError as exc:
            if not server.id:
                raise
            server.problem = str(exc)  # a node that is off does not hide the others

    async def _read_all(self, api_: Api, state: State, server: str) -> None:
        found = await self._read_rules(api_, server)
        files = [r.file for r in found]
        signs_in = {r.file for r in found if r.rule and r.rule.kind == "password"}
        try:
            for x in await api_.rows("/access_lists"):
                state.lists[f"{server}/{x.get('slug')}"] = str(x.get("name") or x.get("slug"))
        except ApiError:  # older versions have none
            pass
        few = asyncio.Semaphore(_AT_ONCE)
        asked: dict[str, Awaitable[str | None]] = {}

        async def asks(path: str) -> str | None:
            try:
                async with few:
                    file = await api_.read(path)
            except ApiError:
                return None
            return rules.password_file(file.content) if file else None

        async def one(row: dict[str, Any]) -> Site:
            site = Site(server=server, name=str(row.get("name") or ""))
            site.status = str(row.get("status") or "")
            site.made_by = str(row.get("managed_by") or "")
            try:
                async with few:
                    whole = await api_.site(site.name)
                site.parts = rules.parts(whole["config"], files)
                site.serves = rules.serves(whole["config"])
            except (ApiError, ConfError) as exc:
                site.problem = f"It cannot be read: {exc}"
                return site
            files_ = [p.password_file for p in site.parts if p.password]
            site.passwords += [f for f in site.rules() if f in signs_in]
            for path in dict.fromkeys(i for p in site.parts for i in p.includes):
                if path not in asked:
                    asked[path] = asyncio.ensure_future(asks(path))
                if (users := await asked[path]) is not None:
                    site.passwords.append(path)
                    files_.append(users)
            site.files = list(dict.fromkeys(files_))
            return site

        rows = [r for r in await api_.rows("/sites") if r.get("name")]
        sites = await asyncio.gather(*map(one, rows))

        async def access(slug: str) -> None:
            try:
                async with few:
                    file = await api_.read(f"{rules.LISTS}/{slug}.conf")
            except ApiError:
                file = None
            rule = rules.read_rule(file.content) if file else None
            state.access[f"{server}/{slug}"] = rule if rule and rule.kind == "networks" else None

        await asyncio.gather(*map(access, sorted({x for s in sites for x in s.lists()})))
        state.sites += sites
        state.rules += found

    async def _read_rules(self, api_: Api, server: str) -> list[Found]:
        try:
            listed = await api_.rows("/configs", {"dir": rules.FOLDER})
        except ApiError as exc:
            if exc.status in (404, 500) and not await api_.there(rules.FOLDER):
                return []
            raise
        out = []
        for row in listed:
            name = str(row.get("name") or "")
            if row.get("is_dir") or not name.endswith(".conf"):
                continue
            file = await api_.read(f"{rules.FOLDER}/{name}")
            if not file:
                continue
            rule = rules.read_rule(file.content)
            if rule or rules.is_any(file.content):
                out.append(Found(server=server, file=name, rule=rule))
        return out

    # ------------------------------------------------------------------ jobs
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        try:
            async with self._lock:
                if action == "list":
                    state = await self._read()
                    public = sum(s.public for s in state.sites)
                    text = f"{len(state.sites)} sites, {public} of which are public."
                    return ActionResult(message=text, output=_problems(state))
                if action in _ON_SITES:
                    return await self._change_sites(action, inputs)
                if action == "rename":
                    return await self._rename(str(inputs["rule"]), str(inputs["name"]))
        except Exception as exc:  # noqa: BLE001 - shown in the job, and on the page
            if action == "list":
                self._error = _text(exc)
            return ActionResult(ok=False, message=_text(exc))
        raise ValueError(f"Unknown action: {action}")

    async def _change_sites(self, action: str, inputs: dict[str, Any]) -> ActionResult:
        state = self._state() or await self._read()
        sites = _find(state, str(inputs.get("sites") or ""))
        part = str(inputs.get("part") or "").strip()
        if part and len(sites) != 1:
            raise ValueError("Choose one site to change a part of it.")
        rule = _rule_file(state, str(inputs.get("rule") or "")) if action == "protect" else ""
        lines, done, failed = [], 0, 0
        for site in sites:
            try:
                async with self._open(self._node(site.server)) as api_:
                    if action in ("enable", "disable"):
                        await api_.turn(site.name, action == "enable")
                        said = f"{action}d"
                    elif action == "maintenance":
                        await api_.maintain(site.name)
                        said = "in maintenance"
                    else:
                        said = await self._edit(api_, state, site, action, rule, part)
                done += 1
            except (ApiError, ConfError, ValueError) as exc:
                said, failed = str(exc), failed + 1
            lines.append(f"{_label(state, site)}: {said}")
        await self._read()
        first = lines[0] if len(lines) == 1 else f"{done} of {len(sites)} sites done."
        return ActionResult(ok=not failed, message=first, output="\n".join(lines))

    async def _edit(
        self, api_: Api, state: State, site: Site, action: str, rule: str, part: str
    ) -> str:
        if site.made_by:
            raise ValueError(f"{site.made_by} makes this site, so it is left alone")
        now = await api_.site(site.name)
        if now.get("managed_by"):
            raise ValueError(f"{now['managed_by']} makes this site, so it is left alone")
        files = state.files()
        text: str = now["config"]
        notes: list[str] = []
        replaced: list[str] = []  # access lists
        if action == "protect":
            found = state.on(rule, site.server)
            here = found.rule if found else None
            if here is None:
                raise ValueError(f"the rule {pages.title(rule)} is not on {site.server}")
            had = rules.parts(text, files)
            new, notes = rules.protect(text, rule, files, part, here.kind)
            for was, now_ in zip(had, rules.parts(new, files), strict=True):
                if gone := [x for x in was.lists if x not in now_.lists]:
                    replaced += [x for x in gone if x not in replaced]
        else:
            new = rules.unprotect(text, files, part)
        if new == text:
            if notes:
                raise ValueError("; ".join(notes))
            return "nothing to change"
        await api_.save_site(site.name, now, new)
        said = f"protected by {pages.title(rule)}" if action == "protect" else "rule taken away"
        for slug in replaced:
            name = state.lists.get(f"{site.server}/{slug}", slug)
            differs = _difference(state, site.server, slug, rule)
            said += f"; it replaces the access list {name}" + (f". {differs}" if differs else "")
        return "; ".join([said, *notes])

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        if not self._ready():
            return PanelContent(blocks=[Text(text=NO_ADDRESS)])
        state = self._state()
        if state is None:
            blocks: list[Any] = [Text(text=self._error or "The sites were not read yet.")]
            if panel_id == "overview":
                read = Button(action="list", label="Read sites and rules", primary=True)
                blocks.append(Buttons(items=[read]))
            return PanelContent(blocks=blocks)
        read = Button(action="list", label="Read again", icon="refresh", last=state.read_at)
        if panel_id == "overview":
            return pages.overview(state, self._error, read)
        if panel_id in pages.FILTERS:
            return pages.ring(state, panel_id, view)
        if panel_id == "sites":
            return pages.sites(state, view, read)
        if panel_id == "rules":
            return pages.rules(state)
        if panel_id == "add_rule":
            return pages.rule_form(state, "")
        if panel_id == "site":
            site = state.site(view.get("site", ""))
            if site is None:
                return PanelContent(blocks=[Text(text="Nginx UI has no such site.")])
            return pages.site(state, site)
        file = f"{view.get('rule', '')}.conf"
        rule = next((r.rule for r in state.of(file) if r.rule), None)
        if panel_id == "rule":
            return pages.rule_form(state, file)
        if rule is None:
            return PanelContent(blocks=[Text(text="There is no such rule.")])
        if rule.kind == "networks":
            text = "This rule has no users: it only looks at the network that visitors come from."
            return PanelContent(blocks=[Text(text=text)])
        return await self._show_users(state, file, rule)

    async def _show_users(self, state: State, file: str, rule: Rule) -> PanelContent:
        """Read now: Majakka does not keep hashes of passwords."""
        found: dict[str, dict[str, str] | None] = {}
        try:
            async with asyncio.timeout(SHOW_TIME):
                for r in state.of(file):
                    async with self._open(self._node(r.server)) as api_:
                        text = await api_.read(rule.file)
                        found[r.server] = passwords.users(text.content) if text else None
        except (ApiError, TimeoutError, ValueError) as exc:
            return PanelContent(blocks=[Text(text=f"The users cannot be read. {_text(exc)}")])
        return pages.users(state, file, rule.file, found)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        try:
            if action == "list":
                self._address()
                job = await self.ctx.start_job("list")
                return ActionResult(message="Reading the sites…", job_id=job)
            if action == "new_rule":
                return ActionResult(message="Enter the rule.", href=pages.ADD)
            state = self._state()
            if state is None:
                raise ValueError("The sites were not read yet.")
            if action in _ON_SITES:
                return await self._press_sites(state, panel_id, action, params)
            if action == "rename":
                old, new = _new_name(state, params.get("rule", ""), params.get("name", ""))
                if params.get("confirmed") != "true":
                    return ActionResult(message="", ask=_ask_rename(state, old, new))
                job = await self.ctx.start_job("rename", inputs={"rule": old, "name": new})
                return ActionResult(
                    message=f"Renaming {pages.title(old)}…", job_id=job, href=pages.HOME
                )
            async with self._lock:
                if action in ("add_rule", "save_rule"):
                    return await self._save_rule(state, params)
                if action == "delete_rule":
                    return await self._delete_rule(state, params.get("rule", ""))
                if action in ("set_user", "remove_users"):
                    return await self._save_users(state, action, params)
        except (ApiError, ConfError, OSError, TimeoutError, ValueError) as exc:
            return ActionResult(ok=False, message=_text(exc), persistent=True)
        raise ValueError(f"Unknown action: {action}")

    async def _press_sites(
        self, state: State, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        chosen = [x for x in params.get("selected", "").split("\n") if x]
        on_page = panel_id == "site"
        keys = [params.get("site", "")] if on_page else chosen
        parts_ = chosen if on_page else [""]
        sites = [s for k in keys if (s := state.site(k))]
        if not sites or not parts_ or len(sites) != len(keys):
            raise ValueError("Choose something that is still there, or read the sites again.")
        rule = _rule_file(state, params.get("rule", "")) if action == "protect" else ""
        if len(parts_) > 1:
            raise ValueError("Choose one server or location at a time.")
        if params.get("confirmed") != "true" and action != "enable":
            return ActionResult(message="", ask=_question(state, action, sites, rule, parts_[0]))
        inputs = {"sites": ", ".join(s.key for s in sites)}
        if action == "protect":
            inputs["rule"] = rule
        if parts_[0]:
            inputs["part"] = parts_[0]
        job = await self.ctx.start_job(action, inputs=inputs)
        what = _label(state, sites[0]) if len(sites) == 1 else f"{len(sites)} sites"
        return ActionResult(message=f"Changing {what}…", job_id=job)

    # ------------------------------------------------------------------ rules and users
    async def _each(self, servers: list[str], work: Callable[[Api, str], Awaitable[None]]) -> None:
        """One after the other. Raises ApiError with what was done, if one of them fails."""
        done: list[str] = []
        for name in servers:
            try:
                async with self._open(self._node(name)) as api_:
                    await work(api_, name)
            except (ApiError, ValueError) as exc:
                so_far = f" It was saved on {', '.join(done)}." if done else ""
                where = f"{name}: " if len(servers) > 1 else ""
                raise ApiError(f"{where}{exc}{so_far}") from exc
            done.append(name)

    async def _save_rule(self, state: State, params: dict[str, str]) -> ActionResult:
        file = params.get("rule", "")
        there = {r.server for r in state.of(file)} if file else set()
        if file and not there:
            raise ValueError("This rule is gone. Read the sites again.")
        name = file or rules.check_name(params.get("name", "").strip()) + ".conf"
        now = next((r.rule for r in state.of(file) if r.rule), None)
        if file and now is None:
            raise ValueError("This rule has other settings too: change it in Nginx UI.")
        rule = _entered(now.kind if now else params.get("kind", "any"), params)
        servers = [
            s.name
            for s in state.servers
            if not state.several or params.get(pages.on_name(s.id)) == "true"
        ]
        if not servers:
            raise ValueError("Choose at least one server.")
        if left := [s for s in there if s not in servers]:
            raise ValueError(
                f"The rule is on {', '.join(left)}. To take it from one server only, delete the "
                "snippet in Nginx UI."
            )

        async def save(api_: Api, _: str) -> None:
            if rule.file:
                await api_.inside(rule.file)  # or its users could not be changed
            path = f"{rules.FOLDER}/{name}"
            old = await api_.read(path)
            if old and not file:
                raise ValueError(f"there is a snippet {name} already.")
            new = rules.change_rule(old.content, rule) if old else rules.new_rule(rule)
            if old is None or new != old.content:
                await api_.write(path, new, old)

        await self._each(servers, save)
        await self.ctx.record("save_rule" if file else "add_rule", by_user=True, rule=name)
        await self._read()
        note = f" Note: {pages.DOCKER}" if rule.docker else ""
        return ActionResult(
            message=f"Rule {pages.title(name)} saved.{note}",
            href=pages.rule_href(name),
            persistent=bool(note),
        )

    async def _rename(self, rule: str, name: str) -> ActionResult:
        """First the new file on every server, then the sites, and the old file last: whatever
        fails, each site always has the one or the other. Trying again goes on from there."""
        state = await self._read()
        old, new = _new_name(state, rule, name)
        servers = [r.server for r in state.of(old)]
        path, to = f"{rules.FOLDER}/{old}", f"{rules.FOLDER}/{new}"
        files: dict[str, File] = {}

        async def add(api_: Api, server: str) -> None:
            file, there = await api_.read(path), await api_.read(to)
            if file is None:
                raise ValueError("this rule is gone.")
            if there and there.content != file.content:
                raise ValueError(f"there is a snippet {new} already.")
            files[server] = file
            if not there:
                await api_.write(to, file.content, None)

        async def change(api_: Api, server: str) -> None:
            for site in sites:
                if site.server != server:
                    continue
                try:
                    now = await api_.site(site.name)
                    text = rules.rename(now["config"], old, new)
                    if text != now["config"]:
                        await api_.save_site(site.name, now, text)
                except (ApiError, ConfError) as exc:
                    raise ApiError(f"{_label(state, site)}: {exc}") from exc

        async def drop(api_: Api, server: str) -> None:
            if files[server].sync_node_ids:  # Nginx UI goes on copying it to where it did
                await api_.write(to, files[server].content, files[server])
            # Refused if anything else still includes it.
            await api_.ask("DELETE", f"/snippets/{old}")

        sites = state.users_of(old)
        try:
            await self._each(servers, add)
            await self._each(servers, change)
            try:
                await self._each(servers, drop)
            except ApiError as exc:
                raise ApiError(
                    f"The sites use {pages.title(new)} now, but {old} is still there. {exc}"
                ) from exc
        finally:
            await self._read()
        many = f" {len(sites)} sites follow." if len(sites) != 1 else " 1 site follows."
        return ActionResult(message=f"{pages.title(old)} is now {pages.title(new)}.{many}")

    async def _delete_rule(self, state: State, file: str) -> ActionResult:
        if not state.of(file):
            raise ValueError("This rule is gone. Read the sites again.")

        async def delete(api_: Api, _: str) -> None:
            # Nginx UI looks for files that include it, and refuses if there are any.
            await api_.ask("DELETE", f"/snippets/{file}")

        if state.users_of(file):
            raise ValueError("Sites use this rule. Take it away from them first.")
        await self._each([r.server for r in state.of(file)], delete)
        await self.ctx.record("delete_rule", by_user=True, rule=file)
        await self._read()
        return ActionResult(message=f"Rule {pages.title(file)} deleted.", href=pages.HOME)

    async def _save_users(self, state: State, action: str, params: dict[str, str]) -> ActionResult:
        file = params.get("rule", "")
        rule = next((r.rule for r in state.of(file) if r.rule), None)
        if rule is None:
            raise ValueError("This rule is gone. Read the sites again.")
        if rule.kind == "networks":
            raise ValueError("This rule has no users.")
        path = rules.check_file(rule.file)
        hash_ = ""
        if action == "set_user":
            names = [passwords.check_user(params.get("user", "").strip())]
            password = passwords.check_password(params.get("password", ""))
            hash_ = await asyncio.to_thread(passwords.sha512_crypt, password)
        else:
            names = [x for x in params.get("selected", "").split("\n") if x]
            if not names:
                raise ValueError("Choose at least one user.")

        async def save(api_: Api, _: str) -> None:
            old = await api_.read(path)
            text = old.content if old else ""
            new = (
                passwords.put(text, names[0], hash_) if hash_ else passwords.drop(text, set(names))
            )
            if new != text:
                await api_.write(path, new, old)

        await self._each([r.server for r in state.of(file)], save)
        await self.ctx.record(action, by_user=True, file=path, users=", ".join(names)[:500])
        said = f"Password of {names[0]} saved." if hash_ else f"Removed {', '.join(names)[:200]}."
        return ActionResult(message=said, view={"rule": pages.title(file)})


PLUGIN = NginxUiPlugin


# ------------------------------------------------------------------ helpers
def _label(state: State, site: Site) -> str:
    return site.key if state.several else site.name


def _find(state: State, text: str) -> list[Site]:
    """A name alone is that site on every server."""
    found: dict[str, Site] = {}
    for name in filter(None, (x.strip() for x in text.replace("\n", ",").split(","))):
        some = [s for s in state.sites if s.key == name] or [
            s for s in state.sites if s.name == name
        ]
        if not some:
            raise ValueError(f"Nginx UI has no site {name[:100]}.")
        found |= {s.key: s for s in some}
    if not found:
        raise ValueError("Choose at least one site.")
    return list(found.values())


def _entered(kind: str, params: dict[str, str]) -> Rule:
    """The rule in the form. Raises ValueError."""
    try:
        rule = Rule.model_validate({"kind": kind})
    except ValidationError as exc:
        raise ValueError("Choose who gets in.") from exc

    def given(name: str) -> str:
        return params.get(pages.field_name(name, kind), "")

    if kind != "password":
        rule.networks = rules.networks(given("networks"))
    if kind != "networks":
        rule.realm = " ".join(given("realm").split())[:100]
        if not rule.realm or not rule.realm.isprintable() or "$" in rule.realm:
            raise ValueError("Enter a title for the sign-in, without $.")
        if rule.realm == "off":
            raise ValueError("The title of the sign-in cannot be off: that turns it off.")
        rule.file = rules.check_file(given("file"))
    return rule


def _new_name(state: State, rule: str, name: str) -> tuple[str, str]:
    """The old and the new file. Raises ValueError if the rule cannot have this name."""
    old = _rule_file(state, rule)
    new = rules.check_name(name.strip().removesuffix(".conf")) + ".conf"
    if new.lower() == old.lower():
        raise ValueError("Enter another name, that differs in more than capitals.")
    if any(r.rule != o.rule for r in state.of(new) if (o := state.on(old, r.server))):
        raise ValueError(f"There is a rule {pages.title(new)} already.")
    if made := next((s for s in state.users_of(old) if s.made_by), None):
        raise ValueError(f"{made.made_by} makes {_label(state, made)}, so it cannot follow.")
    return old, new


def _ask_rename(state: State, old: str, new: str) -> Question:
    before, after = pages.title(old), pages.title(new)
    return Question(
        text=f"Rename {before} to {after}?",
        columns=("Site", "Rule"),
        changes=[
            Change(name=_label(state, s), before=before, after=after) for s in state.users_of(old)
        ][:200],
        note="Workflows that name this rule do not follow: change them after this.",
    )


def _rule_file(state: State, name: str) -> str:
    file = name.strip().removesuffix(".conf") + ".conf"
    if not any(r.rule for r in state.of(file)):
        raise ValueError("Choose a rule that is there.")
    return file


def _difference(state: State, server: str, slug: str, rule: str) -> str:
    """How an access list and the rule that takes its place differ. Empty if they do not."""
    name, title = state.lists.get(f"{server}/{slug}", slug), pages.title(rule)
    old, found = state.access.get(f"{server}/{slug}"), state.on(rule, server)
    if old is None or found is None or found.rule is None:
        return (
            f"Warning: {name} could not be compared with {title}. It has more than networks that "
            "get in, or was not read yet."
        )

    def some(nets: list[str]) -> str:
        return ", ".join(nets[:10]) + (f" and {len(nets) - 10} more" if len(nets) > 10 else "")

    said = []
    if lost := rules.only_in(old, found.rule):
        said.append(f"{some(lost)} no longer gets in")
    if new := rules.only_in(found.rule, old):
        said.append(f"{some(new)} now gets in too")
    return f"Warning: {name} and {title} differ: {'; '.join(said)}." if said else ""


def _question(state: State, action: str, sites: list[Site], rule: str, part: str) -> Question:
    if action == "disable":
        names = ", ".join(_label(state, s) for s in sites)[:500]
        return Question(text=f"Disable {names}? Visitors no longer reach it.")
    if action == "maintenance":
        names = ", ".join(_label(state, s) for s in sites)[:500]
        text = f"Put {names} in maintenance? Visitors see the maintenance page of Nginx UI until "
        return Question(text=text + "you enable it again.")
    changes, note = [], ""
    warnings: list[str] = []
    for site in sites:
        for p in site.parts:
            if part:
                if p.at != part:
                    continue
            elif "." in p.at and (action == "protect" or not p.rule):
                continue
            before = pages.title(p.rule) if p.rule else "No rule"
            after = pages.title(rule) if rule else "No rule"
            if action == "protect" and p.redirect and not part:
                after = "Left alone: it only sends visitors on"
            elif action == "protect" and (p.own or p.password):
                after = "Left alone: it has access rules of its own"
            elif action == "protect" and p.lists:
                shown = [state.lists.get(f"{site.server}/{x}", x) for x in p.lists]
                before = f"Access list {', '.join(shown)}"
                found = state.on(rule, site.server)
                if found and found.rule and found.rule.kind == "networks":
                    for x in p.lists:
                        said = _difference(state, site.server, x, rule)
                        if said and state.several:
                            said = f"{site.server}: {said}"
                        if said and said not in warnings:
                            warnings.append(said)
                else:
                    after = "Left alone: only a rule of only networks replaces an access list"
            if before != after:
                name = p.name if "." not in p.at else f"location {p.name}"
                changes.append(
                    Change(name=name, detail=_label(state, site), before=before, after=after)
                )
    if action == "unprotect":
        note = "Without another limit, everyone who can reach them gets in."
    elif any(
        p.own or p.password or p.lists or ((p.no_password or p.everyone) and not p.acme)
        for s in sites
        for p in s.parts
        if "." in p.at
    ):
        note = (
            "Locations with access rules of their own keep those, and may stay open: see the page "
        )
        note += "of the site."
    text = (
        f"Protect with {pages.title(rule)}?" if action == "protect" else "Take the rule away here?"
    )
    if not changes:
        text += " There is nothing to change."
    text = " ".join([text, *warnings[:5]])
    if len(warnings) > 5:
        text += f" {len(warnings) - 5} more access lists differ."
    return Question(text=text, columns=("Server", "Rule"), changes=changes[:200], note=note)


def _problems(state: State) -> str:
    lines = [f"{s.name}: {s.problem}" for s in state.servers if s.problem]
    lines += [f"{_label(state, s)}: {s.problem}" for s in state.sites if s.problem]
    return "\n".join(lines)


def _text(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "Nginx UI did not answer in time."
    if isinstance(exc, ApiError | ConnectionError | OSError | ValueError):
        return str(exc)
    return f"Something went wrong ({type(exc).__name__})."
