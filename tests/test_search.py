"""The search over everything, and what it reads of the documentation website."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import READER_PASSWORD, csrf_from, drawer_get, login
from majakka.core import doc_site
from majakka.core.doc_site import DocSite, read_page
from test_impact import docker as docker

START = doc_site.START
PAGE = """<html><body><nav><a href="/docs/hosts">Hosts</a><a href="/roadmap">Roadmap</a></nav>
<main><h1>Documentation</h1><p>Start <b>here</b>.</p>
<h2 id="keys">Host keys</h2><ul><li>Trust</li><li>them</li></ul><script>var no</script>
<a href="https://example.com/guide">A guide</a> <a href="javascript:alert(1)">Bad</a>
<a href="/docs/a.png">Picture</a> <a href="docs/hosts#x">Hosts</a></main></body></html>"""


def test_reads_a_page_of_the_documentation() -> None:
    entries, more = read_page(START, PAGE)
    assert [(e.title, e.href, e.page) for e in entries] == [
        ("Documentation", START, ""),
        ("Host keys", f"{START}#keys", "Documentation"),
        ("A guide", "https://example.com/guide", "Documentation"),
    ]
    assert entries[0].text == "Start here."
    assert "Trust them" in entries[1].text and "var no" not in entries[1].text
    assert more == [f"{START}/hosts"]


def test_reads_the_documentation_once_and_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    up = True

    async def get(address: str) -> str:
        asked.append(address)
        if not up or address.endswith("/gone"):
            raise httpx.ConnectError("no")
        if address == START:
            return PAGE.replace("/roadmap", "/docs/gone")
        return f"<h1>Hosts</h1><a href='{START}/'>back</a>"

    async def run() -> None:
        nonlocal up
        site = DocSite(get)
        first, again = await asyncio.gather(site.entries(), site.entries())
        assert first == again and sorted(asked) == [START, f"{START}/gone", f"{START}/hosts"]
        assert {"Host keys", "Hosts"} <= {e.title for e in first} and not site.failed
        # Out of reach later: what was read stays.
        up, site._next = False, 0.0
        assert await site.entries() == first and site.failed
        count = len(asked)
        await site.entries()
        assert len(asked) == count  # not again for each letter

    asyncio.run(run())


def _find(client: TestClient, q: str, where: str = "results") -> list[tuple[str, str]]:
    r = client.get(f"/search/{where}", params={"q": q})
    assert r.status_code == 200
    link = r'<a href="([^"]+)"[^>]*>.*?<span>(?:<span class="external">)?([^<]*)'
    found = re.findall(link, r.text, re.DOTALL)
    return [(name, href) for href, name in found]


def test_every_page_has_the_search(client: TestClient) -> None:
    for path in ("/", "/hosts", "/plugins", "/logs", "/topology", "/settings/general"):
        assert client.get(path).text.count('id="search-open"') == 1, path
    assert 'id="search-text"' in drawer_get(client, "/search").text
    assert client.get("/search", follow_redirects=False).headers["location"].endswith("%2Fsearch")


def test_finds_what_there_is(client: TestClient, docker: None) -> None:
    host = client.get("/api/hosts").json()[0]
    assert any(h.startswith("?drawer=%2Fhosts%2F") for _, h in _find(client, host["name"]))
    assert ("web-app", "/hosts/t1/details?plugin=docker") in _find(client, "WEB-A")
    assert ("web-app", "/hosts/t1/details?plugin=docker") in _find(client, "container web app")
    assert ("Topology", "/topology") in _find(client, "topol")
    assert ("Syslog", "/settings/syslog") in _find(client, "syslog")
    assert ("Docker", "/plugins/docker/settings") in _find(client, "docker sett")
    assert _find(client, "d") == [] and _find(client, "zzz-nothing") == []
    assert "&lt;b&gt;" not in client.get("/search/results", params={"q": "<b>"}).text


def test_what_is_in_the_name_comes_first_and_the_rest_is_counted() -> None:
    from majakka.web.search_routes import Found, pick

    all_ = [Found("about", "/1", text="x " * 90 + "disk full"), Found("my disk", "/2")]
    all_ += [Found(f"disk {i}", f"/d{i}") for i in range(9)]
    group = pick("G", all_, ["disk"])
    assert len(group.results) == 8 and group.others == 3 and group.results[0].name == "disk 0"
    (one,) = pick("G", all_, ["disk", "full"]).results
    assert one.name == "about" and one.text.startswith("… ") and "disk full" in one.text


def test_a_reader_finds_no_settings_that_they_cannot_open(setup_client: TestClient) -> None:
    login(setup_client, "reader", READER_PASSWORD)
    assert _find(setup_client, "syslog") == []
    assert all("/settings" not in href for _, href in _find(setup_client, "docker"))
    assert ("Personalization", "/account/personalization") in _find(setup_client, "personal")


def test_the_documentation_is_a_result_too(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fetch(address: str) -> str:
        if address != START:
            raise httpx.ConnectError("no")
        return PAGE + "<h2><img src=x>&lt;i&gt; Keys</h2>"

    monkeypatch.setattr(doc_site, "fetch", fetch)
    assert ("Host keys", f"{START}#keys") in _find(client, "host keys", "docs")
    text = client.get("/search/docs", params={"q": "keys"}).text
    assert 'target="_blank" rel="noopener"' in text and "<i>" not in text and "<img" not in text
    docs: Any = client.app.state.runtime.docs  # type: ignore[attr-defined]
    docs._entries, docs._next = [], 0.0
    monkeypatch.setattr(doc_site, "START", f"{START}/none")
    assert "cannot be reached" in client.get("/search/docs", params={"q": "keys"}).text


def test_the_search_is_for_who_signed_in(client: TestClient) -> None:
    csrf_from(client, "/")
    client.cookies.clear()
    for path in ("/search", "/search/results?q=ab", "/search/docs?q=ab"):
        assert client.get(path, follow_redirects=False).status_code in (303, 401), path
