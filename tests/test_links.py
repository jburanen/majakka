"""The Links panel of the dashboard."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from conftest import READER_PASSWORD, csrf_from, drawer_get, login
from majakka.core.links import link_icon, web_address

PANEL = {"panel": "_core/links", "width": 3, "height": 3}


def _layout(c: TestClient, *panels: dict[str, Any], **data: Any) -> Response:
    form = {"csrf": csrf_from(c, "/"), "layout": json.dumps([PANEL | p for p in panels])}
    return c.post("/dashboard/layout", data=form | data)


def _ids(c: TestClient) -> list[str]:
    return re.findall(r'data-id="([0-9a-f]+)"', c.get("/").text)


def _save(
    c: TestClient,
    panel: str,
    *links: tuple[str, str, str],
    title: str = "",
    icon: str = "",
    icons: list[str] | None = None,
) -> Response:
    """``icon``: of the first link. ``icons``: of each of them."""
    text, url, note = ([link[i] for link in links] for i in range(3))
    data = {"csrf": csrf_from(c, "/"), "title": title, "text": text, "url": url, "note": note}
    data["icon"] = icons or [icon, *[""] * (len(links) - 1)]
    return c.post(f"/dashboard/links/{panel}", data=data)


def test_links_panel(client: TestClient) -> None:
    c = client
    page = c.get("/").text
    assert 'data-add="_core/links" data-multiple' in page and not _ids(c)  # only if you add it
    # The pencil while customizing saves the dashboard and goes to the page of that panel.
    answer = _layout(c, {}, {}, edit="1")
    one, two = _ids(c)
    assert one != two and str(answer.url).endswith(f"/?drawer=%2Fdashboard%2Flinks%2F{two}")

    wiki, nas = ("Wiki <b>", "https://wiki.example.com/a?b=1&c", "How to"), ("NAS", "nas:8080", "")
    page = _save(c, one, wiki, ("", "", ""), nas, title="Tools").text
    assert "Saved Tools." in page and "<h2>Tools</h2>" in page
    new_tab = 'target="_blank" rel="noopener noreferrer"'
    assert f'<a href="https://wiki.example.com/a?b=1&amp;c" {new_tab}>Wiki &lt;b&gt;</a>' in page
    assert "<small>How to</small>" in page and f'<a href="https://nas:8080" {new_tab}>NAS' in page
    assert page.count('class="link-row"') == 0 and page.count("No links yet") == 2  # two, template

    # They survive moving, resizing and saving the dashboard, which does not send them.
    form = {"csrf": csrf_from(c, "/"), "panel": "_core/links", "place": 0, "width": 6, "height": 2}
    assert c.post("/dashboard/size", data=form).status_code == 204
    _layout(c, {"id": two}, {"id": one, "title": "Tools", "links": [{"url": "x", "text": "y"}]})
    assert _ids(c) == [two, one]
    form = drawer_get(c, f"/dashboard/links/{one}").text
    assert form.count('class="link-row"') == 3  # and the template
    # The same one twice: the second is a new panel.
    _layout(c, {"id": one}, {"id": one})
    assert _ids(c)[0] == one != _ids(c)[1]
    assert c.get("/").text.count("Wiki &lt;b&gt;") == 1


def test_everyone_has_their_own(client: TestClient) -> None:
    _layout(client, {})
    panel = _ids(client)[0]
    login(client, "reader", READER_PASSWORD)
    assert client.get(f"/dashboard/links/{panel}").status_code == 404
    assert "not on your dashboard" in _save(client, panel, ("a", "example.com", "")).text
    _layout(client, {})  # read-only is enough for your own
    assert "Saved Links." in _save(client, _ids(client)[0], ("a", "example.com", "")).text


@pytest.mark.parametrize(
    ("link", "error"),
    [
        (("Bad", "javascript:alert(1)", ""), "must start with https"),
        (("Bad", "https://me:pw@example.com", ""), "leave the username and password out"),
        (("Bad", "https://a b", ""), "cannot have spaces"),
        (("Bad", "https://", ""), "enter an address"),
        (("", "https://example.com", ""), "https://example.com: enter an icon, a title, or both"),
        (("Bad", "", "note"), "Bad: enter a link"),
    ],
)
def test_bad_links(client: TestClient, link: tuple[str, str, str], error: str) -> None:
    _layout(client, {})
    page = _save(client, _ids(client)[0], link, ("Good", "example.com", ""), title="T")
    assert page.status_code == 400 and error in page.text
    assert 'value="Good"' in page.text and 'value="T"' in page.text  # nothing typed is lost


def test_web_address() -> None:
    assert web_address(" example.com/x ") == "https://example.com/x"
    assert web_address("http://192.0.2.1:81") == "http://192.0.2.1:81"
    assert web_address("//example.com") == "https://example.com"
    assert web_address("https://[2001:db8::1]:8006/") == "https://[2001:db8::1]:8006/"
    for bad in ("data:text/html,x", "ftp://example.com", "https://[bad"):
        with pytest.raises(ValueError):
            web_address(bad)


def test_icons(client: TestClient) -> None:
    _layout(client, {})
    panel, links = _ids(client)[0], [("A", "example.com", ""), ("B", "example.com", "")]
    page = _save(client, panel, *links, icon=" SH-Proxmox.svg ").text
    cdn = "https://cdn.jsdelivr.net/gh/selfhst/icons@main"
    assert f'<img class="link-icon" src="{cdn}/svg/proxmox.svg"' in page
    assert '<span class="link-icon"></span>' in page  # so that the texts are below each other
    assert 'value="sh-proxmox.svg"' in drawer_get(client, f"/dashboard/links/{panel}").text
    page = _save(client, panel, *links, icon="mdi-router").text
    assert "url('https://cdn.jsdelivr.net/npm/@mdi/svg@latest/svg/router.svg')" in page
    assert "link-icon" not in _save(client, panel, *links).text
    bad = _save(client, panel, *links, icon="router")
    assert bad.status_code == 400 and "A: an icon is a name such as" in bad.text
    page = drawer_get(client, f"/dashboard/links/{panel}").text  # the suggestions need these
    assert "&#34;mdi&#34;: {" in page and "/@mdi/svg@latest/meta.json" in page


def test_the_panel_has_its_own_subtitle_and_icon(client: TestClient) -> None:
    _layout(client, {})
    panel = _ids(client)[0]
    data = {"csrf": csrf_from(client, "/"), "title": "Lab", "subtitle": " Our  tools ",
            "panel_icon": "MDI-Router"}  # fmt: skip
    page = client.post(f"/dashboard/links/{panel}", data=data).text
    assert "<h2>Lab</h2><small>Our tools</small>" in page
    mdi = "url('https://cdn.jsdelivr.net/npm/@mdi/svg@latest/svg/router.svg')"
    assert f'<span class="link-icon mono" style="--icon: {mdi}">' in page
    form = drawer_get(client, f"/dashboard/links/{panel}").text
    assert 'value="Our tools"' in form and 'name="panel_icon" data-icon value="mdi-router"' in form
    _layout(client, {"id": panel, "title": "Lab"})  # saving the dashboard keeps them
    assert "<small>Our tools</small>" in client.get("/").text
    bad = client.post(f"/dashboard/links/{panel}", data=data | {"panel_icon": "router"})
    assert bad.status_code == 400 and "Panel icon: an icon is a name such as" in bad.text
    assert 'value="router"' in bad.text  # nothing typed is lost


def test_icon_names() -> None:
    png = link_icon("sh-home-assistant")
    assert png and png.url.endswith("/png/home-assistant.png") and not png.mono
    assert link_icon("sh-a.webp") and link_icon("mdi-a-b") and link_icon("si-a")
    for bad in (
        "",
        "sh-",
        "sh-a.gif",
        "si-a.svg",
        "mdi-../x",
        "mdi-a'b",
        "fa-x",
        "https://a/b.png",
    ):
        assert link_icon(bad) is None


def test_links_with_only_an_icon(client: TestClient) -> None:
    _layout(client, {})
    panel = _ids(client)[0]
    links = [
        ("", "git.example.com", "Our code"),
        ("", "nas.example.com", ""),
        ("Wiki", "wiki.example.com", ""),
        ("", "pve.example.com", ""),
    ]
    icons = ["si-github", "mdi-nas", "mdi-book", "sh-proxmox.svg"]
    page = _save(client, panel, *links, icons=icons).text
    assert "Saved Links." in page
    body = page.split('<ul class="links">', 1)[1].split("</ul>", 1)[0]
    items = re.findall(r"<li( class=\"icon-links\")?>(.*?)</li>", body, re.S)
    # The first two share a row, as words; the one after the text is a row of its own.
    assert [bool(own) for own, _ in items] == [True, False, True]
    first = re.findall(r'<a href="([^"]+)"[^>]* title="([^"]*)" aria-label="([^"]*)">', items[0][1])
    assert first == [
        ("https://git.example.com", "Our code", "git.example.com"),
        ("https://nas.example.com", "nas.example.com", "nas.example.com"),
    ]
    # The icon of a link with a text goes there too, but is no second stop for the keyboard.
    assert '<a class="link-image" href="https://wiki.example.com" target="_blank"' in items[1][1]
    assert 'tabindex="-1" aria-hidden="true"' in items[1][1]
    assert 'value=""' in drawer_get(client, f"/dashboard/links/{panel}").text  # kept without a text


def test_a_link_that_was_only_a_deleted_icon_keeps_its_address(client: TestClient) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    _layout(client, {})
    panel = _ids(client)[0]
    shape = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1">'
        '<rect width="1" height="1"/></svg>'
    )
    tag = client.portal.call(rt.my_icons.add, shape, "box", "admin")  # type: ignore[union-attr]
    links = [("", "nas.example.com", ""), ("Wiki", "wiki.example.com", "")]
    assert "Saved Links." in _save(client, panel, *links, icons=[tag, tag]).text
    client.portal.call(rt.dashboard.forget_icon, tag)  # type: ignore[union-attr]
    body = client.get("/").text.split('<ul class="links">', 1)[1].split("</ul>", 1)[0]
    assert ">nas.example.com</a>" in body and ">Wiki</a>" in body and "icon-links" not in body
