"""The Host details drawer, and the one status of a host on the Hosts page."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import READER_PASSWORD, csrf_from, drawer_get, login
from majakka.core.access import AccessState, AccessStatus
from majakka.core.host_status import overall
from majakka.core.models import Connection, Host
from majakka.core.ping import PingState, PingStatus
from majakka.core.plugins import (
    ActionResult,
    Button,
    DataPoint,
    DrawerContent,
    DrawerGroup,
    DrawerSpec,
    Fields,
    InputField,
    PanelSpec,
    host_href,
)
from test_dashboard import DemoPlugin
from test_dashboard import demo as demo
from test_impact import docker as docker

OK = AccessStatus(state=AccessState.WORKING, message="It works.")
REFUSED = AccessStatus(state=AccessState.REFUSED, message="It was refused")
UNKNOWN = AccessStatus(state=AccessState.UNKNOWN, message="Not tried yet.")
UP = PingStatus(state=PingState.UP, latency_ms=1, checked_at=datetime.now(UTC))
DOWN = PingStatus(state=PingState.DOWN, message="No reply")


def _host(**connection: Any) -> Host:
    return Host(id="a", name="a", connection=Connection(address="192.0.2.1", **connection))


# ------------------------------------------------------------------ status
@pytest.mark.parametrize(
    ("given", "level", "why"),
    [
        ({}, "ok", "Nothing needs attention."),
        ({"ping": DOWN}, "critical", "Ping: No reply."),
        ({"ping": None}, "ok", "Nothing needs attention."),  # it is off
        ({"login": REFUSED}, "critical", "Login: It was refused."),
        ({"sudo": REFUSED}, "warning", "Login: It was refused."),
        ({"host_key": REFUSED}, "critical", "Host key: It was refused."),
        ({"host_key": UNKNOWN}, "warning", "Host key: Not tried yet."),
        ({"data": {"security.critical": 1}}, "critical", "1 security update is Critical."),
        ({"data": {"security.high": 2}}, "warning", "2 security updates are High."),
        ({"data": {"updates": 9, "security.medium": 3, "reboot": 0}}, "ok", ""),
        ({"data": {"reboot": 1}}, "warning", "A reboot is pending."),
        (
            {"data": {"security.high": 1, "reboot": 1}, "ping": DOWN},
            "critical",
            "Ping: No reply. 1 security update is High. A reboot is pending.",
        ),
    ],
)
def test_the_worst_decides(given: dict[str, Any], level: str, why: str) -> None:
    usual: dict[str, Any] = {"ping": UP, "login": OK, "sudo": OK, "host_key": OK, "data": {}}
    found = overall(_host(), **(usual | given))
    assert found.level.value == level and why in found.text


def test_what_does_not_apply_does_not_count() -> None:
    nothing: dict[str, Any] = {"ping": None, "login": UNKNOWN, "sudo": UNKNOWN, "data": {}}
    found = overall(_host(verify_host_key=False), host_key=REFUSED, **nothing)
    assert found.level.value == "unknown" and found.text == "Nothing is known yet."
    windows = overall(_host(transport="winrm"), host_key=UNKNOWN, **nothing)
    assert windows.level.value == "unknown"


def _enrich(client: TestClient, plugin: str, **values: int) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    data = {DataPoint(k.replace("_", ".")): v for k, v in values.items()}
    ctx = rt.plugins.plugins[plugin].instance.ctx
    client.portal.call(ctx.enrich, rt.inventory.get("t1"), data)  # type: ignore[union-attr]


def test_the_hosts_page_has_the_status_first(client: TestClient) -> None:
    _enrich(client, "apt", reboot=1, security_critical=0)
    page = client.get("/hosts").text
    titles = re.findall(r'data-column="([^"]+)"', page)
    assert titles[0] == "Status" and "Reboot" in titles
    usual = re.findall(r'data-column="([^"]+)" data-place="\d+" data-usual', page)
    assert not {"Ping", "Login", "Host key"} & set(usual) and {"Status", "Uptime"} <= set(usual)
    assert "A reboot is pending, says Apt Packages." in page
    row = page[page.index('data-phone="status"') :]
    assert "A reboot is pending." in row.split("</td>")[0]
    _enrich(client, "apt", reboot=1, security_critical=2)
    row = client.get("/hosts").text.split('data-phone="status"')[1].split("</td>")[0]
    assert 'class="dot critical"' in row and "2 security updates are Critical." in row


# ------------------------------------------------------------------ drawer
def test_it_opens_over_the_page_it_was_asked_from(client: TestClient, demo: DemoPlugin) -> None:
    def goes_to(url: str) -> tuple[str, list[str]]:
        at = client.get(url, follow_redirects=False).headers["location"]
        return urlsplit(at).path, parse_qs(urlsplit(at).query).get("drawer", [])

    assert goes_to("/hosts/t1/details") == ("/hosts", ["/hosts/t1/details"])
    href = host_href("demo", "t1")
    assert goes_to(href) == ("/plugins/demo", [href])
    named = client.get("/hosts/named/t1.example.lan", follow_redirects=False)
    assert named.headers["location"] == "/hosts/t1/details"
    assert drawer_get(client, "/hosts/named/t1.example.lan").status_code == 200
    for missing in (
        "/hosts/nope/details",
        "/hosts/named/nope",
        "/hosts/t1/details?plugin=nope",
        "/hosts/t1/details?plugin=docker",  # it does not use the host
    ):
        assert drawer_get(client, missing).status_code == 404


def test_it_has_only_the_plugin_it_is_opened_from(
    client: TestClient, docker: None, demo: DemoPlugin
) -> None:
    def groups(url: str) -> list[str]:
        page = drawer_get(client, url).text
        # Nothing of Majakka's own settings, nor a way there.
        assert "/hosts/t1/edit" not in page and 'name="address"' not in page
        return re.findall(r"<summary>(?:<svg.*?</svg>)?([^<]+)</summary>", page, re.DOTALL)

    facts = ["Host", "Contained in", "Contains"]
    assert groups("/hosts/t1/details") == facts
    # These have no settings for a host. What they show about one is on their page for it.
    assert groups(host_href("apt", "t1")) == groups(host_href("demo", "t1")) == facts
    own = ["Orphaned volumes and images", "Cron jobs for Docker"]
    assert groups(host_href("docker", "t1"))[:6] == [*facts, *own, "Docker"]
    page = drawer_get(client, host_href("docker", "t1")).text
    assert re.findall(r'data-panel="([^"]+)"', page) == [
        "docker/orphans",
        "docker/cron",
        "docker/host_settings",
    ]
    assert '<details class="group own"><summary>Orphaned volumes and images</summary>' in page
    assert '<details class="group own" open><summary>Cron jobs for Docker</summary>' in page
    for plugin, panel in (("apt", "apt/host"), ("demo", "demo/one")):
        page = client.get(f"/plugins/{plugin}/hosts/t1").text
        assert f'data-panel="{panel}"' in page
        assert f'href="/hosts/t1/details?plugin={plugin}"' in page
    # All that Docker has about a host is in the drawer.
    to = client.get("/plugins/docker/hosts/t1", follow_redirects=False).headers["location"]
    assert to == host_href("docker", "t1")


def test_contains_and_contained_in(client: TestClient, docker: None) -> None:
    page = drawer_get(client, "/hosts/t1/details").text
    contains = page.split("<summary>Contains</summary>")[1].split("</details>")[0]
    assert '<tbody><tr data-depth="0">' in contains
    assert "No plugin knows of a host that this one runs on." in page


SETTINGS = DrawerSpec(id="mine", title="Mine", actions=["keep"], host_settings=True)


@pytest.fixture
def kept(demo: DemoPlugin, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The demo plugin has settings for a host. What it returns can be changed."""
    group = DrawerGroup(title="Folders", parts=[Fields(fields=[InputField(name="at", label="At")])])
    keep = Button(action="keep", label="Save", params={"host": "t1"})
    found: dict[str, Any] = {"content": DrawerContent(columns=[[group]], save=keep), "sent": []}

    async def view(drawer_id: str, view: dict[str, str]) -> DrawerContent:
        found["view"] = view
        if isinstance(found["content"], Exception):
            raise found["content"]
        return found["content"]  # type: ignore[no-any-return]

    async def act(drawer_id: str, action: str, params: dict[str, str]) -> ActionResult:
        found["sent"].append(params)
        return ActionResult(message="Saved.")

    monkeypatch.setattr(demo.manifest, "drawers", [SETTINGS])
    monkeypatch.setattr(demo, "drawer_view", view, raising=False)
    monkeypatch.setattr(demo, "drawer_action", act, raising=False)
    return found


def test_the_settings_of_plugins_are_in_it(client: TestClient, kept: dict[str, Any]) -> None:
    page = drawer_get(client, host_href("demo", "t1")).text
    assert kept["view"] == {"host": "t1"}
    assert "<summary>Folders</summary>" in page and "Save</button>" in page
    post = "/drawers/demo/mine/actions/keep"
    assert 'data-post="/drawers/demo/mine/actions/"' in page and 'data-action="keep"' in page
    assert "Folders" not in drawer_get(client, "/hosts/t1/details").text
    sent = {"csrf": csrf_from(client, "/hosts"), "params": '{"host": "t1", "at": "x"}'}
    assert client.post(post, data=sent).json()["ok"]
    assert kept["sent"] == [{"host": "t1", "at": "x"}]
    # They have no drawer of their own.
    alone = drawer_get(client, "/drawers/demo/mine?host=t1")
    assert alone.status_code == 200 and "<summary>Contains</summary>" in alone.text


def test_settings_that_fail_leave_the_rest(client: TestClient, kept: dict[str, Any]) -> None:
    usual = kept["content"]
    kept["content"] = ValueError("This host was not read yet.")
    page = drawer_get(client, host_href("demo", "t1")).text
    assert "This host was not read yet." in page and "Save</button>" not in page
    assert "<summary>Contains</summary>" in page
    kept["content"] = RuntimeError("no route")
    assert "The settings could not be loaded" in drawer_get(client, host_href("demo", "t1")).text
    # It can have all that other drawers have.
    remove = Button(action="keep", label="Remove")
    kept["content"] = usual.model_copy(update={"delete": remove})
    assert "Remove</button>" in drawer_get(client, host_href("demo", "t1")).text


def test_readers_see_it_without_settings(setup_client: TestClient, kept: dict[str, Any]) -> None:
    login(setup_client, "reader", READER_PASSWORD)
    assert 'href="/hosts/t1/details"' in setup_client.get("/hosts").text
    page = drawer_get(setup_client, host_href("demo", "t1"))
    assert page.status_code == 200 and "<summary>Contains</summary>" in page.text
    assert "Folders" not in page.text and "Save</button>" not in page.text


def test_what_a_manifest_can_say(demo: DemoPlugin) -> None:
    given = demo.manifest.model_dump()
    given["actions"].append({"short_name": "keep", "name": "Keep"})
    with pytest.raises(ValidationError, match="one drawer with host_settings"):
        type(demo.manifest)(**given | {"drawers": [SETTINGS, {**SETTINGS.model_dump(), "id": "b"}]})
    with pytest.raises(ValidationError, match="have no button"):
        DrawerSpec(id="a", title="A", host_settings=True, button="Open")
    with pytest.raises(ValidationError, match="for a panel with per_host"):
        PanelSpec(id="a", title="A", in_details=True)
    with pytest.raises(ValidationError, match="for a panel with in_details"):
        PanelSpec(id="a", title="A", per_host=True, details_group="open")


def test_every_group_of_the_host_settings_folds(client: TestClient) -> None:
    page = drawer_get(client, "/hosts/new").text
    assert "<legend>" not in page
    for group in ("Host", "Metadata", "Maintenance window", "Plugins that may use this host"):
        assert f'<details class="group" open>\n      <summary>{group}</summary>' in page
