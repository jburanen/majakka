"""The Link widget: a link of the user's own in the title bar of a page of a plugin."""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi.testclient import TestClient

from conftest import csrf_from

LINK = "_core/link"


def _save(client: TestClient, page: str, *widgets: Any) -> str:
    data = {
        "csrf": csrf_from(client, "/"),
        "page": page,
        "layout": "[]",
        "widgets": json.dumps(widgets),
    }
    return client.post("/dashboard/layout", data=data).text


def _title_bar(page: str) -> str:
    return page.split('id="widgets"')[1].split("</div>\n</div>")[0]


def test_the_main_page_of_a_plugin_has_the_job_widgets_at_first(client: TestClient) -> None:
    bar = _title_bar(client.get("/plugins/docker").text)
    jobs = ["_core/active_jobs", "_core/failed_jobs", "_core/done_jobs"]
    assert re.findall(r'data-widget="([^"]+)"', bar) == jobs
    # Not on the dashboard, where Majakka's own are.
    assert "_core/hosts" in _title_bar(client.get("/").text)


def test_only_the_pages_of_plugins_offer_it(client: TestClient) -> None:
    apt = client.get("/plugins/apt").text
    assert f'data-add-widget="{LINK}"' in apt and 'id="link-widget"' in apt
    assert "* and/or" in apt.replace('<span class="req">*</span>', "*")
    for elsewhere in ("/", "/hosts", "/jobs"):
        page = client.get(elsewhere).text
        assert f'data-add-widget="{LINK}"' not in page and 'id="link-widget"' not in page
    # Nor can it be saved there.
    page = _save(client, "_dashboard", {"key": LINK, "url": "example.com", "text": "x"})
    assert "Link widgets are only on the pages of plugins." in page
    # And it is no number to ask for.
    assert client.get(f"/dashboard/widgets/{LINK}").status_code == 404


def test_link_widgets_show_what_the_user_gave_them(client: TestClient) -> None:
    console = {"key": LINK, "url": "console.example.lan", "text": "Console", "icon": "mdi-console"}
    only_icon = {"key": LINK, "url": "https://wiki.example.lan", "text": "", "icon": "si-github"}
    page = _save(client, "apt", console, "_core/hosts", only_icon)
    assert "Page saved." in page
    bar = _title_bar(client.get("/plugins/apt").text)
    assert re.findall(r'data-widget="([^"]+)"', bar) == [LINK, "_core/hosts", LINK]
    links = bar.split('class="widget widget-link"')[1:]
    assert 'href="https://console.example.lan" target="_blank"' in links[0]
    # It opens another site: majakka.css adds the icon for that, and nothing else does.
    assert "<span>Console</span></a>" in links[0]
    assert "<span>Console</span>" in links[0] and "link-icon mono" in links[0]
    # What it shows is there for the dialog, with the address as it is kept.
    kept = json.loads(re.search(r'data-link="([^"]+)"', links[0])[1].replace("&#34;", '"'))  # type: ignore[index]
    assert kept == {"url": "https://console.example.lan", "text": "Console", "icon": "mdi-console"}
    # Only an icon: the address is its name for screen readers.
    assert 'aria-label="wiki.example.lan"' in links[1] and "<span>" not in links[1]
    # Each user has their own, on each page.
    assert LINK not in _title_bar(client.get("/plugins/docker").text)


def test_bad_link_widgets_are_refused(client: TestClient) -> None:
    for widget, error in (
        ({"key": LINK, "url": "", "text": "x"}, "Link widget: "),
        ({"key": LINK, "url": "example.com"}, "Link widget: enter an icon, a title, or both."),
        ({"key": LINK, "url": "javascript:alert(1)", "text": "x"}, "must start with https"),
        ({"key": LINK, "url": "example.com", "icon": "nothing"}, "an icon is a name such as"),
    ):
        page = _save(client, "apt", widget)
        assert "could not be saved" in page and error in page, error
    # Only with what it shows: not by its key alone.
    assert f"These widgets are not available: {LINK}" in _save(client, "apt", LINK)


def test_a_link_widget_that_was_only_a_deleted_icon_keeps_its_address(
    client: TestClient,
) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    shape = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1">'
        '<rect width="1" height="1"/></svg>'
    )
    tag = client.portal.call(rt.my_icons.add, shape, "box", "admin")  # type: ignore[union-attr]
    _save(client, "apt", {"key": LINK, "url": "nas.example.lan", "text": "", "icon": tag})
    client.portal.call(rt.my_icons.remove, "box", "admin")  # type: ignore[union-attr]
    bar = _title_bar(client.get("/plugins/apt").text)
    assert "<span>nas.example.lan</span>" in bar and "link-icon" not in bar
