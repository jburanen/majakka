"""The search over everything, which opens as a drawer: pages, hosts, what runs on them, workflows,
and the documentation website. A user only finds what they may open. See static/search.js."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from majakka.core.auth.models import Principal, Role
from majakka.core.db import SidebarRecord
from majakka.core.impact import Known
from majakka.core.models import Host
from majakka.core.runtime import Runtime
from majakka.web.drawers import PARAM, fragment, over, wanted
from majakka.web.nav import ACCOUNT, HOME, nav_for, settings_for
from majakka.web.security import require_page

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
MIN_LENGTH = 2
MAX_LENGTH = 100
SHOWN = 8  # of each group
KEEP = 15.0  # seconds that the items on hosts are kept: a search asks after each letter
AROUND = 60  # characters of a text before what was found


@dataclass(frozen=True)
class Found:
    name: str
    href: str
    detail: str = ""
    icon: str = "list"  # a name in templates/_icons.html
    more: str = ""  # also searched, but not shown
    text: str = ""  # searched, and shown around what was found in it


@dataclass(frozen=True)
class Group:
    title: str
    results: list[Found]
    others: int = 0  # that fit too


def _rt(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def _score(one: Found, words: list[str]) -> int | None:
    """The lower, the better. None: it does not have all words."""
    name = one.name.casefold()
    rest = f"{one.detail} {one.more} {one.text}".casefold()
    score = 0
    for word in words:
        if name.startswith(word):
            continue
        if word in name:
            score += 1 if f" {word}" in name else 2
        elif word in rest:
            score += 5
        else:
            return None
    return score


def _around(one: Found, words: list[str]) -> str:
    """A piece of its text, from a little before the first of the words that is in it."""
    lower = one.text.casefold()
    at = min((i for w in words if (i := lower.find(w)) >= 0), default=0)
    start = one.text.rfind(" ", 0, at - AROUND) + 1 if at > AROUND else 0
    piece = one.text[start : start + 160].strip()
    return ("… " if start else "") + piece + (" …" if start + 160 < len(one.text) else "")


def pick(title: str, all_: Iterable[Found], words: list[str]) -> Group:
    fits = [(s, one) for one in all_ if (s := _score(one, words)) is not None]
    fits.sort(key=lambda x: (x[0], x[1].name.casefold()))
    results = [
        Found(o.name, o.href, o.detail, o.icon, text=_around(o, words)) for _, o in fits[:SHOWN]
    ]
    return Group(title, results, len(fits) - len(results))


async def _pages(rt: Runtime, principal: Principal) -> list[Found]:
    async with rt.db.session() as s:
        order = await s.get(SidebarRecord, principal.key)
    switch = rt.plugin_switch
    nav = nav_for(principal, switch.loaded(), order.entries if order else None, switch.hidden)
    found = [
        Found(d.name, d.href, "Dashboard", "dashboard", more="dashboard")
        for d in await rt.dashboard.dashboards(principal)
    ]
    for item in (i for s in nav for i in s.entries):
        if item.href == HOME:
            continue
        if (m := item.plugin) is None:
            found.append(Found(item.label, item.href, "Page", item.icon))
        elif not item.hidden:
            found.append(Found(m.long_name, item.href, "Plugin", "plugin", m.short_name))
            found += [
                Found(p.title, item.href, f"Panel of {m.long_name}", "panel", text=p.description)
                for p in m.panels
                if not p.per_host and not p.page
            ]
    return found


def _settings(rt: Runtime, principal: Principal) -> list[Found]:
    found = [
        Found(item.label, item.href, f"{where} › {group.label}", "settings")  # noqa: RUF001
        for path, where in (("", "Settings"), (ACCOUNT, "User settings"))
        for group in settings_for(principal, path)
        for item in group.entries
    ]
    if principal.can_administer():
        found += [
            Found(m.long_name, f"/plugins/{m.id}/settings", "Settings of the plugin", "settings")
            for m in rt.plugin_switch.loaded()
        ]
    return found


def _details(host: Host) -> str:
    """Its drawer, over the page where the user is."""
    return "?" + urlencode({PARAM: f"/hosts/{quote(host.id, safe='')}/details"})


def _hosts(rt: Runtime) -> list[Found]:
    found = []
    for h in rt.inventory.all():
        address = "" if h.connection.address == h.name else h.connection.address
        detail = ", ".join(filter(None, [address, rt.access.os(h), *h.tags]))
        found.append(Found(h.name, _details(h), detail, "server", "host"))
    return found


async def _items(request: Request, rt: Runtime, principal: Principal) -> list[Found]:
    """What runs on the hosts, as the plugins last read it."""
    now = time.monotonic()
    kept: tuple[float, list[tuple[Host, Known]]] | None
    kept = getattr(request.app.state, "search_items", None)
    if kept is None or now - kept[0] > KEEP:
        hosts = rt.inventory.all()
        per_host = await asyncio.gather(*map(rt.impact.items, hosts))
        kept = now, [(h, k) for h, items in zip(hosts, per_host, strict=True) for k in items]
        request.app.state.search_items = kept
    return [
        Found(
            k.item.name,
            k.item.href or _details(h),
            f"{k.item.kind} on {h.name}" + ("" if k.item.running else ", stopped"),
            "topology",
            " ".join((*k.item.names, *k.item.addresses)),
        )
        for h, k in kept[1]
        if k.host is None and principal.can_read(k.plugin_id)  # hosts are there already
    ]


async def _workflows(rt: Runtime) -> list[Found]:
    return [
        Found(w.name, f"/workflows/{w.id}", "Workflow", "workflow", text=w.description)
        for w in await rt.workflows.all()
    ]


def _words(q: str) -> list[str]:
    text = q.strip()[:MAX_LENGTH].casefold()
    return text.split() if len(text) >= MIN_LENGTH else []


@router.get("/search")
async def search(request: Request, _: Reader) -> Response:
    if not wanted(request):
        return over(HOME, request)
    return await fragment(request, "search.html", max_length=MAX_LENGTH)


@router.get("/search/results")
async def results(request: Request, principal: Reader, q: str = "") -> Response:
    rt, groups = _rt(request), []
    if words := _words(q):
        pages, items, workflows = await asyncio.gather(
            _pages(rt, principal), _items(request, rt, principal), _workflows(rt)
        )
        groups = [
            pick("Hosts", _hosts(rt), words),
            pick("On hosts", items, words),
            pick("Workflows", workflows, words),
            pick("Pages", pages, words),
            pick("Settings", _settings(rt, principal), words),
        ]
    return await fragment(request, "_search_results.html", groups=groups, outside=False)


@router.get("/search/docs")
async def docs(request: Request, _: Reader, q: str = "") -> Response:
    """Apart from the others, which do not have to wait for another site."""
    rt, groups, failed = _rt(request), [], False
    if words := _words(q):
        found = [
            Found(e.title, e.href, e.page, "book", text=e.text) for e in await rt.docs.entries()
        ]
        groups, failed = [pick("Documentation", found, words)], rt.docs.failed and not found
    return await fragment(
        request, "_search_results.html", groups=groups, outside=True, failed=failed
    )
