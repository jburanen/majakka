"""The apt plugin: its page, jobs and cache, with a host that answers as apt does."""

from __future__ import annotations

import asyncio
import html
import json
import re
import shlex
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from conftest import csrf_from, drawer_get
from majakka.core.access import Known
from majakka.core.models import HealthStatus, Host, PatchOptions, PendingUpdate
from majakka.core.os_logos import logo_for
from majakka.core.plugins import DataPoint, Link, Links, Plugin, Table
from majakka.core.transport.base import CommandResult
from majakka.core.transport.https import ApiResponse
from majakka.plugins import apt
from majakka.plugins.apt import AptPlugin, cves, pages
from majakka.plugins.apt.pages import labels
from majakka.plugins.apt.state import package_names, parse, parse_policy, parse_search, size
from majakka.web import templates
from majakka.web.tables import table_page

STATE = """@@arch
amd64
@@packages
curl\tamd64\t8.5.0-1\tinstalled\t500\tcommand line tool for <b>URLs</b>
libc6\tamd64\t2.39-1\tinstalled\t13000\tGNU C Library
libc6\ti386\t2.39-1\tinstalled\t13000\tGNU C Library
libcurl4\tamd64\t8.5.0-1\tinstalled\t900\tclient library
openssl\tamd64\t3.0.13-1\tinstalled\t2000\tSecure Sockets Layer toolkit
old-conf\tall\t1.0\tconfig-files\t10\tremoved before
@@auto
libc6
libc6:i386
libcurl4
@@updates
Listing...
curl/stable-updates 8.5.0-2 amd64 [upgradable from: 8.5.0-1]
openssl/stable-updates,stable-security 3.0.13-2 amd64 [upgradable from: 3.0.13-1]
@@unneeded
Remv libcurl4 [8.5.0-1]
@@reboot
@@end
"""
AT = " on t1.example.lan"  # after a package that was selected
DONE = "1 upgraded, 0 newly installed, 0 to remove and 1 not upgraded."


class FakeHost:
    """Answers commands by what is in them, and keeps those that ran as root."""

    def __init__(self) -> None:
        self.changes: list[str] = []
        self.answers: dict[str, CommandResult] = {}
        self.state = STATE

    async def __aenter__(self) -> FakeHost:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        if sudo:
            self.changes.append(re.sub(r"^.*--force-confold ", "", command))
        for part, answer in self.answers.items():
            if part in command:
                return answer
        if "@@packages" in command:
            return CommandResult(0, self.state, "")
        if "pkgnames" in command:
            return CommandResult(0, "curl\nhtop\n", "")
        return CommandResult(0, DONE, "")


@pytest.fixture
def host(setup_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> FakeHost:
    fake = FakeHost()

    async def open_(_: Any) -> FakeHost:
        return fake

    monkeypatch.setattr(_plugin(setup_client).ctx.transports, "open", open_)
    return fake


def _plugin(client: TestClient) -> AptPlugin:
    plugin = client.app.state.runtime.plugins.get("apt")  # type: ignore[attr-defined]
    assert isinstance(plugin, AptPlugin)
    return plugin


def _press(client: TestClient, panel: str, action: str, **params: str) -> Response:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    return client.post(f"/dashboard/panels/apt/{panel}/actions/{action}", data=data)


def _job(client: TestClient, panel: str, action: str, **params: str) -> dict[str, Any]:
    """Press a button, wait for the job it starts, and return what it did on t1."""
    body = _press(client, panel, action, **params).json()
    assert body["ok"], body
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]

    async def settle() -> None:
        for task in list(engine._tasks):
            await task

    client.portal.call(settle)  # type: ignore[union-attr]
    job = client.get(f"/api/jobs/{body['toast']['job']}").json()
    assert (job["kind"], job["requested_by"]) == ("plugin.run", "admin")
    assert client.get(f"/jobs/{job['id']}").status_code == 200
    (step,) = job["results"]["steps"]
    return step["hosts"]["t1"]  # type: ignore[no-any-return]


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/apt/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _read(client: TestClient) -> Host:
    """As the regular refresh does."""
    plugin = _plugin(client)
    (t1,) = plugin.ctx.hosts()
    assert client.portal.call(plugin.run_action, "list", t1, {}).ok  # type: ignore[union-attr]
    return t1


def _is(client: TestClient, os: str) -> None:
    """What Majakka itself found out about t1."""
    (t1,) = _plugin(client).ctx.hosts()
    access = client.app.state.runtime.access  # type: ignore[attr-defined]
    access._known["t1"] = Known(connection=t1.connection, os=os)


def _keys(html: str) -> list[str]:
    return re.findall(r'data-key="([^"]+)"', html)


def _names(html: str) -> list[str]:
    """The packages in the table of a host."""
    return re.findall(r'title="Remove (\S+)"', html)


def _ring(html: str) -> dict[str, int]:
    match = re.search(r'data-chart="([^"]+)"', html)
    assert match
    chart = json.loads(unescape(match[1]))
    return dict(zip(chart["keys"], chart["series"][0]["values"], strict=True))


def test_overview(client: TestClient, host: FakeHost) -> None:
    for panel in ("types", "sizes", "hosts", "systems", "pending"):
        assert "read yet" in _panel(client, panel)
    assert "Check t1.example.lan for updates" in _panel(client, "pending")  # also the first time
    grid = client.get("/plugins/apt").text.split('id="dashboard"')[1]
    sizes = re.findall(r'data-width="(\S+)" data-height="(\S+)"', grid)
    assert sizes[:6] == [("2.5", "2.5")] * 3 + [("3", "2.5"), ("10.5", "2.5"), ("10.5", "6.5")]
    host.state = STATE.replace("8.5.0-2 amd64", "9.0.1-1 amd64").replace(
        "@@end", "@@pro\noff\n@@end"
    )
    _job(client, "pending", "check", host="")
    _is(client, "Ubuntu 24.04")
    assert _ring(_panel(client, "types")) == {
        **{"critical": 0, "high": 0, "medium": 0, "low": 0},
        "unknown": 1,  # openssl, which is labeled. No CVE is known here
    }
    assert _ring(_panel(client, "sizes")) == {"major": 1, "minor": 0, "patch": 1, "other": 0}

    row = '<a href="/plugins/apt/hosts/t1">t1.example.lan</a></span></span></td>'
    page = _panel(client, "pending")
    assert 'data-filter="severity"' not in page and 'data-column="Installed"' in page
    assert 'title="Check t1.example.lan for updates. Last: 20' in page
    assert f"{logo_for('Ubuntu')}</svg><span>{row}" in page
    assert 'title="Ubuntu Pro is not enabled"' in page
    pending = "Security updates are pending: of unknown severity"
    assert f'class="dot color-grey" role="img" title="{pending}"' in page
    assert row in _panel(client, "pending", severity="unknown")
    assert row in _panel(client, "pending", severity="unknown", size="patch")
    # Each filter fits an update, but none fits both.
    page = _panel(client, "pending", severity="unknown", size="major")
    assert row not in page and "No host has such updates." in page
    assert row in _panel(client, "pending", severity="nonsense")


def test_updates_by_host_and_os(
    client: TestClient, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    t1, plugin = _read(client), _plugin(client)
    state = plugin._states["t1"]
    assert _ring(_panel(client, "hosts")) == {"t1": 2}
    assert _ring(_panel(client, "systems")) == {"unknown": 2}
    # As soon as Majakka knows the OS, without reading the packages again.
    _is(client, "Debian 12")
    assert _ring(_panel(client, "systems")) == {"Debian 12": 2}
    (t1,) = plugin.ctx.hosts()

    # More hosts than a ring has parts: t2 to t10, with one update each, or none.
    hosts = [t1]
    for i in range(2, 11):
        new = {"id": f"t{i}", "name": f"h{i:02}.example.lan"}
        # Every version of Ubuntu is a part.
        facts = {"os": "Ubuntu 24.04" if i < 4 else "Ubuntu 26.04"} if i < 5 else {}
        hosts.append(t1.model_copy(update={**new, "facts": facts}))
        more = {"updates": state.updates[: i < 10]}
        plugin._states[f"t{i}"] = state.model_copy(update=more)
    monkeypatch.setattr(plugin.ctx, "hosts", lambda: hosts)
    one_each = {f"t{i}": 1 for i in range(2, 10)}
    assert _ring(_panel(client, "hosts")) == {"t1": 2, **one_each, "t10": 0}
    systems = {"unknown": 5, "Ubuntu 24.04": 2, "Ubuntu 26.04": 1, "Debian 12": 2}
    assert _ring(_panel(client, "systems")) == systems
    assert "Not known" in _panel(client, "systems")

    def shown(**view: str) -> list[str]:
        return re.findall(r'href="/plugins/apt/hosts/([^"]+)"', _panel(client, "pending", **view))

    others = "!\nt1\nt2\nt3\nt4\nt5"  # those next to these
    assert shown(on="t3") == ["t3"] and shown(on=others) == [
        "t6",
        "t7",
        "t8",
        "t9",
    ]  # not t10
    assert shown(os="Ubuntu 24.04") == ["t2", "t3"]
    assert shown(os="Ubuntu 26.04", on="t1") == [] and len(shown(on="nonsense")) == 10
    assert shown(os="Debian 12", severity="unknown") == ["t1"]

    # By Package follows the rings too, and shows only the updates that fit.
    def packages(**view: str) -> list[str]:
        return _keys(_panel(client, "updates", **view))

    first = state.updates[0].package
    assert len(packages()) == len(packages(on="nonsense")) == 10
    assert packages(on="t1") == ["openssl on t1.example.lan", "curl on t1.example.lan"]
    assert packages(on="t1", severity="unknown") == ["openssl on t1.example.lan"]
    assert packages(on="t1", severity="low") == []
    assert packages(on=others) == [f"{first} on h0{i}.example.lan" for i in range(6, 10)]
    assert packages(os="Debian 12", size="major") == []
    assert "No such updates." in _panel(client, "updates", os="Debian 12", size="major")
    page = client.get("/plugins/apt").text.split('id="dashboard"')[1]
    assert page.count('data-shares="severity size on os"') == 4  # the rings
    assert page.count('data-shares="severity size on os cves"') == 2  # and the tables


def test_overview_of_some_hosts(client: TestClient, host: FakeHost) -> None:
    for panel in ("types", "sizes", "hosts", "systems", "pending"):
        assert "has a tag of: critical" in _panel(client, panel, tags="critical")
        assert "has a tag of" not in _panel(client, panel, tags="critical, APT")


def test_ubuntu_pro_is_blank_elsewhere(client: TestClient, host: FakeHost) -> None:
    _job(client, "pending", "check", host="")
    host.state = STATE.replace("@@end", "@@pro\non\n@@end")
    _job(client, "pending", "check", host="")
    for other in ("", "Debian 12"):
        _is(client, other)
        assert "Ubuntu Pro is" not in _panel(client, "pending")
    _is(client, "Ubuntu 24.04")
    assert 'class="dot ok" role="img" title="Ubuntu Pro is enabled"' in _panel(client, "pending")


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("1.2.3-1", "2.0-1", "major"),
        ("1:1.2.3-1", "1:1.3.0-1", "minor"),
        ("1.2", "1.2.1", "patch"),
        ("3.0.13-0ubuntu3.4", "3.0.13-0ubuntu3.5", "patch"),
        ("12.4+deb12u8", "12.4+deb12u9", "patch"),
        ("1:9.6p1-3ubuntu13", "1:9.7p1-3ubuntu13", "minor"),
        ("2024a-0ubuntu1", "2025b-0ubuntu1", "other"),
        ("2024a-0ubuntu1", "2024a-0ubuntu2", "patch"),
        ("20230311", "20240203", "other"),
        ("1.0-1", "1:0.9-1", "other"),
        ("git1-1", "git2-1", "other"),
        (None, "1.0", "other"),
    ],
)
def test_size_of_an_update(old: str | None, new: str, expected: str) -> None:
    assert size(PendingUpdate(package="x", current_version=old, available_version=new)) == expected


# ------------------------------------------------------------------ reading a host
def test_check_fills_every_panel(client: TestClient, host: FakeHost) -> None:
    for panel in ("pending", "updates", "host"):
        shown = "Not read yet: t1.example.lan" in _panel(client, panel, host="t1")
        assert shown is (panel == "host")
    result = _job(client, "pending", "check", host="")
    assert result["message"] == "2 update(s) available, 1 for security."
    assert host.changes == ["update -qq"]
    assert "Not read yet" not in _panel(client, "pending")
    page = _panel(client, "updates")  # security first
    assert _keys(page) == ["openssl on t1.example.lan", "curl on t1.example.lan"]
    assert 'data-filter="host"' not in page and 'data-action="check"' not in page
    buttons = re.findall(r"<button[^>]*data-action[^>]*>([\w ()]+)</button>", page)
    assert buttons == [
        "Remove unneeded packages (1)",
        "Upgrade selected",
        "Simulate",
    ]
    pick = 'class="row-pick warning" data-pick="security"'
    keys = 'data-keys="[&#34;openssl on t1.example.lan&#34;]"'
    assert f'{pick} {keys} aria-pressed="false">Select all security updates</button>' in page
    page_of_pick = _panel(client, "updates", **{"pick.0": "security"})
    assert _keys(page_of_pick) == ["openssl on t1.example.lan"]
    assert f'{pick} {keys} aria-pressed="true"' in page_of_pick
    assert len(_keys(_panel(client, "updates", **{"pick.0": "nope"}))) == 2
    assert re.findall(r'title="(Upgrade [^"]+)"', page) == [
        "Upgrade openssl to 3.0.13-2",
        "Upgrade curl to 8.5.0-2",
    ]
    assert '<a href="/plugins/apt/hosts/t1">t1.example.lan</a>' in page
    page = _panel(client, "host", host="t1")
    # Not the one that was removed. The one of another architecture has it in its name.
    assert _names(page) == ["openssl", "curl", "libc6", "libc6:i386", "libcurl4"]
    tools = page.split('class="table-tools"')[1].split("table-wrap")[0]
    order = [tools.index(x) for x in ('type="search"', 'data-action="check"', 'data-filter="kind"')]
    assert order == sorted(order) and "data-title-tool" not in page and "data-key" not in page
    assert re.search(r'<table [^>]*class="hide-3"', page)  # Type, until someone turns it on
    assert "&lt;b&gt;URLs" in page and "<b>URLs" not in page
    assert 'title="Upgrade openssl to 3.0.13-2"' in page and page.count('data-action="apply"') == 2
    assert "</svg>3.0.13-2</span></td>" in page  # the new version, below the installed one
    entries = client.get("/api/activity").json()["entries"]
    assert [(e["action"], e["actor"]) for e in entries if e["job_id"]] == [
        ("apt.check", "admin"),
        ("job.start", "admin"),
    ]


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        ({"kind": "manual"}, ["openssl", "curl"]),
        ({"kind": "updates"}, ["openssl", "curl"]),
        ({"kind": "auto"}, ["libc6", "libc6:i386", "libcurl4"]),
        ({"kind": "unneeded"}, ["libcurl4"]),
        ({"kind": "nonsense"}, ["openssl", "curl", "libc6", "libc6:i386", "libcurl4"]),
        ({"search.0": "CURL tool"}, ["curl"]),
        ({"search.0": "nothing-like-it"}, []),
    ],
)
def test_filter_and_search_the_packages_of_a_host(
    client: TestClient, host: FakeHost, view: dict[str, str], expected: list[str]
) -> None:
    _read(client)
    assert host.changes == []  # needs no root
    assert _names(_panel(client, "host", host="t1", **view)) == expected


def test_packages_are_still_known_after_a_restart(client: TestClient, host: FakeHost) -> None:
    _job(client, "pending", "check", host="t1")
    old = _plugin(client)
    fresh = AptPlugin(old.ctx)
    client.portal.call(fresh.setup)  # type: ignore[union-attr]
    (t1,) = old.ctx.hosts()
    state = fresh._state(t1)
    assert state is not None and state == old._state(t1)
    moved = t1.model_copy(deep=True)
    moved.connection.address = "192.0.2.99"
    assert fresh._state(moved) is None  # may be another machine


def test_a_host_without_apt(client: TestClient, host: FakeHost) -> None:
    host.answers["@@packages"] = CommandResult(3, "", "This host does not have apt.")
    result = _job(client, "host", "check", host="t1")
    assert not result["ok"] and "does not have apt" in result["message"]


# ------------------------------------------------------------------ updates
@pytest.mark.parametrize(
    ("params", "command"),
    [
        ({"mode": "full"}, "dist-upgrade"),
        ({"mode": "upgrade"}, "upgrade --with-new-pkgs"),
        ({"mode": "security"}, "install --only-upgrade --no-remove -- openssl"),
        (
            {"mode": "upgrade", "selected": f"openssl{AT}\ncurl{AT}\ngone{AT}"},
            "install --only-upgrade --no-remove -- curl openssl",
        ),
        (
            {"mode": "upgrade", "selected": f"curl{AT}", "dry_run": "true"},
            "--simulate install --only-upgrade --no-remove -- curl",
        ),
    ],
)
def test_updates(client: TestClient, host: FakeHost, params: dict[str, str], command: str) -> None:
    result = _job(client, "updates", "apply", host="t1", **params)
    assert host.changes == [command]
    assert result["ok"] and DONE in result["message"]
    assert ("Only simulated" in result["message"]) is ("dry_run" in params)


@pytest.mark.parametrize("panel", ["host", "updates"])
def test_one_upgrade_from_the_row_of_a_package(
    client: TestClient, host: FakeHost, panel: str
) -> None:
    result = _job(client, panel, "apply", host="t1", mode="upgrade", packages="curl")
    assert result["ok"] and host.changes == ["install --only-upgrade --no-remove -- curl"]


def test_each_host_gets_only_the_updates_chosen_for_it(
    client: TestClient, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    t1, plugin = _read(client), _plugin(client)
    # One with a name of its own, and two that share theirs.
    more = {"t2": "t2.example.lan", "t3": "twin", "t4": "twin"}
    hosts = [t1, *(t1.model_copy(update={"id": i, "name": n}) for i, n in more.items())]
    for h in hosts:
        plugin._states[h.id] = plugin._states["t1"]
    started: list[tuple[list[str], str]] = []

    async def start(action: str, chosen: list[Host], inputs: dict[str, Any]) -> str:
        assert (action, inputs["mode"]) == ("apply", "upgrade")
        started.append(([h.id for h in chosen], inputs["packages"]))
        return "j-1"

    monkeypatch.setattr(plugin.ctx, "hosts", lambda: hosts)
    monkeypatch.setattr(plugin.ctx, "start_job", start)
    assert list(labels(hosts)) == ["t1.example.lan", "t2.example.lan", "t3", "t4"]
    page = _panel(client, "updates")  # a row for each host
    names = ("t1.example.lan", "t2.example.lan", "t3", "t4")
    assert _keys(page) == [f"{p} on {n}" for p in ("openssl", "curl") for n in names]

    chosen = ["curl on t1.example.lan", "openssl on t2.example.lan", "curl on t3"]
    body = _press(client, "updates", "apply", host="", mode="upgrade", selected="\n".join(chosen))
    assert body.json()["ok"] and "started 2 jobs on 3 hosts" in body.json()["toast"]["message"]
    assert started == [(["t1", "t3"], "curl"), (["t2"], "openssl")]
    for bad in ("curl on nowhere", "curl", "curl;reboot on t3", "curl on t3\ncurl on x"):
        assert not _press(client, "updates", "apply", host="", selected=bad).json()["ok"]
    # A host that is not shown.
    assert not _press(client, "updates", "apply", host="t2", selected="curl on t3").json()["ok"]
    assert len(started) == 2


def test_page_of_a_host(client: TestClient, host: FakeHost) -> None:
    main = client.get("/plugins/apt").text
    assert 'data-panel="apt/host"' not in main and 'data-panel="apt/installed"' not in main
    assert 'data-panel="apt/numbers"' not in main and 'data-panel="apt/install"' not in main
    assert "<h2>By Package</h2>" in main
    offered = re.findall(r'data-add="apt/([^"]+)"', client.get("/").text)
    assert offered == ["types", "sizes", "hosts", "systems", "pending"]
    page = client.get("/plugins/apt/hosts/t1").text
    shown = page.split('id="dashboard"')[1]
    panels = ["apt/host_types", "apt/host_fixable", "apt/host"]
    assert re.findall(r'data-panel="([^"]+)"', shown) == panels
    assert (
        '<a href="/plugins/apt">Apt Packages</a>' in page
        and 'Host <span class="name">t1.example.lan</span>' in page
    )


def test_security_only_and_what_was_applied(client: TestClient, host: FakeHost) -> None:
    plugin = _plugin(client)
    (t1,) = plugin.ctx.hosts()
    states = [STATE, STATE.replace("3.0.13-1\tinst", "3.0.13-2\tinst")]
    real = host.run

    async def run(command: str, **kwargs: Any) -> CommandResult:
        if "@@packages" in command:
            host.state = states.pop(0)
        return await real(command, **kwargs)

    host.run = run  # type: ignore[method-assign]
    options = PatchOptions(security_only=True)
    result = client.portal.call(plugin.apply, t1, options)  # type: ignore[union-attr]
    assert result.success and [u.package for u in result.applied] == ["openssl"]


def test_nothing_selected_does_not_mean_everything(client: TestClient, host: FakeHost) -> None:
    for selected in ("", "\n"):
        body = _press(client, "updates", "apply", host="t1", selected=selected).json()
        assert not body["ok"] and "at least one" in body["toast"]["message"]
    assert host.changes == []


# ------------------------------------------------------------------ installing
def _sim(*packages: str) -> CommandResult:
    """A simulation of apt: "htop 3.3", or "libc6 2.1>2.2" for an upgrade."""
    lines = []
    for p in packages:
        name, _, version = p.partition(" ")
        old, _, new = version.rpartition(">")
        lines.append(f"Inst {name} {f'[{old}] ' if old else ''}({new} Debian:12/stable [amd64])")
    return CommandResult(0, "\n".join(lines) + "\n" + DONE, "")


def _repository(plan: CommandResult, **versions: str) -> FakeHost:
    """A host that has these packages, and what it says to installing some of them."""
    fake = FakeHost()
    found = "".join(f"{n} - about {n}\n" for n in versions)
    policy = "".join(
        f"{n}:\n  Installed: (none)\n  Candidate: {v}\n  Version table:\n     {v} 500\n"
        for n, v in versions.items()
    )
    fake.answers = {
        "apt-cache search": CommandResult(0, found, ""),
        "apt-cache policy": CommandResult(0, policy, ""),
        "--simulate install": plan,
    }
    return fake


Started = list[tuple[list[str], str]]


@pytest.fixture
def lab(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], Started]:
    """Hosts by name, for the test to fill, and the installations that were started."""
    plugin = _plugin(client)
    (t1,) = plugin.ctx.hosts()
    fakes: dict[str, Any] = {}
    started: Started = []

    async def open_(host: Host) -> FakeHost:
        fake = fakes[host.name]
        if isinstance(fake, Exception):
            raise fake
        assert isinstance(fake, FakeHost)
        return fake

    async def start(action: str, chosen: list[Host], inputs: dict[str, Any]) -> str:
        assert action == "install"
        started.append(([h.name for h in chosen], inputs["packages"]))
        return f"j-{len(started)}"

    def hosts() -> list[Host]:
        return [t1.model_copy(update={"id": f"id-{n}", "name": n}) for n in fakes]

    monkeypatch.setattr(plugin.ctx, "hosts", hosts)
    monkeypatch.setattr(plugin.ctx, "start_job", start)
    monkeypatch.setattr(plugin.ctx.transports, "open", open_)
    return fakes, started


def _settle(client: TestClient) -> None:
    tasks = _plugin(client)._installer._tasks

    async def wait() -> None:
        for task in list(tasks):
            await task

    client.portal.call(wait)  # type: ignore[union-attr]


class Wizard:
    """The page for installing, as someone uses it."""

    def __init__(self, client: TestClient, hosts: list[str], query: str) -> None:
        self.client = client
        body = _press(client, "pending", "search", selected="\n".join(hosts), query=query).json()
        assert body["ok"], body
        self.address = body["href"]
        assert self.address.startswith("/plugins/apt/pages/install?id=")
        self.id = self.address.split("=")[1]
        _settle(client)

    @property
    def page(self) -> str:
        return unescape(_panel(self.client, "install", id=self.id))

    @property
    def groups(self) -> dict[str, str]:
        """The number of each group, by the names of its hosts."""
        found = _plugin(self.client)._installer.get(self.id)
        assert found
        return {", ".join(h.name for h in g.hosts): str(g.id) for g in found.groups}

    def press(self, action: str, hosts: str, **params: str) -> dict[str, Any]:
        params |= {"id": self.id, "group": self.groups[hosts]}
        body = _press(self.client, "install", action, **params).json()
        _settle(self.client)
        return body  # type: ignore[no-any-return]


def test_install_on_hosts_that_differ(
    client: TestClient, lab: tuple[dict[str, Any], Started]
) -> None:
    fakes, started = lab
    same = _sim("htop 3.3", "libnl 1.0", "libc6 2.1>2.2")
    fakes["a"] = _repository(same, htop="3.3", atop="2.0")
    fakes["b"] = _repository(_sim("htop 3.0"), htop="3.0")  # an older OS, without atop
    # Like a, although another version of libc6 is there now.
    fakes["c"] = _repository(_sim("htop 3.3", "libnl 1.0", "libc6 2.0>2.2"), htop="3.3", atop="2.0")
    fakes["d"] = _repository(same)  # has neither
    fakes["e"] = OSError("No route to host")
    fakes["f"] = _repository(same, htop="3.3", atop="2.0")  # not selected

    w = Wizard(client, ["a", "b", "c", "d", "e"], "htop, atop")
    assert "Install packages</h1>" in client.get(w.address).text
    assert list(w.groups) == ["a, b, c", "d", "e"]
    page = w.page
    assert "Nothing found for htop, atop" in page and "No route to host" in page
    assert _keys(page) == ["htop", "atop"] and "data-reload" not in page
    assert "<td>All hosts</td><td>3.3 (a, c), 3.0 (b)</td>" in page
    assert "<td>a, c</td><td>2.0</td>" in page
    assert not w.press("plan", "a, b, c", selected="")["ok"]
    assert not w.press("plan", "a, b, c", selected="nginx")["ok"]

    assert w.press("plan", "a, b, c", selected="htop\natop")["ok"]
    assert list(w.groups) == ["a, c", "b", "d", "e"]  # as few as there are outcomes
    page = w.page
    assert "Installs htop, with 2 other packages for its dependencies." in page
    assert "Not available here: atop." in page
    assert "<td>2.1 (a), 2.0 (c)</td><td>2.2</td><td>dependency</td>" in page
    assert "Install on 2 hosts" in page and "Install on 1 host<" in page
    assert started == [] and not any(f.changes for f in fakes.values() if isinstance(f, FakeHost))

    # Every group goes its own way.
    old = w.groups["a, c"]
    assert w.press("install", "a, c")["href"] is None
    again = _press(client, "install", "install", id=w.id, group=old).json()
    assert not again["ok"] and "changed meanwhile" in again["toast"]["message"]
    assert 'href="/jobs/j-1"' in w.page
    assert w.press("cancel", "d")["href"] is None and "d" not in w.groups
    fakes["e"] = _repository(_sim("jq 1.7"), jq="1.7")
    assert w.press("search", "e", **{f"query{w.groups['e']}": "jq"})["ok"]
    assert _keys(w.page) == ["jq"]
    assert w.press("plan", "e", selected="jq")["ok"]
    assert w.press("install", "b")["href"] is None
    assert w.press("install", "e")["href"] == "/jobs"  # nothing is left to decide
    assert started == [(["a", "c"], "htop, atop"), (["b"], "htop"), (["e"], "jq")]


def test_nothing_to_install_or_refused(
    client: TestClient, lab: tuple[dict[str, Any], Started]
) -> None:
    fakes, started = lab
    fakes["a"] = _repository(CommandResult(0, DONE, ""), curl="8")
    unmet = "The following packages have unmet dependencies:\n curl : Depends: libx (= 1)\n"
    fakes["b"] = _repository(CommandResult(100, unmet, "E: Broken packages\n"), curl="8")
    w = Wizard(client, ["a", "b"], "curl")
    assert w.press("plan", "a, b", selected="curl")["ok"]
    page = w.page
    assert "Already installed in the newest version: curl." in page
    assert "curl : Depends: libx (= 1)" in page and "E: Broken packages" in page
    assert 'data-action="install"' not in page and list(w.groups) == ["a", "b"]
    assert not w.press("install", "a")["ok"] and not w.press("install", "b")["ok"]
    assert w.press("cancel", "a")["href"] is None
    assert w.press("cancel", "b")["href"] == "/plugins/apt" and started == []


def test_what_can_be_searched_for(client: TestClient, lab: tuple[dict[str, Any], Started]) -> None:
    fakes, _ = lab
    fakes["a"] = _repository(_sim("htop 3.3"), htop="3.3")
    for selected, query in (("", "htop"), ("nope", "htop"), ("a", " , "), ("a", "x" * 201)):
        assert not _press(client, "pending", "search", selected=selected, query=query).json()["ok"]
    commands: list[str] = []
    real = fakes["a"].run

    async def run(command: str, **kwargs: Any) -> CommandResult:
        commands.append(command)
        return await real(command, **kwargs)  # type: ignore[no-any-return]

    fakes["a"].run = run
    Wizard(client, ["a"], "web server, $(reboot)")
    assert commands[0].endswith("apt-cache search -- web server")
    assert commands[1].endswith("apt-cache search -- '$(reboot)'")
    assert "This installation is gone" in _panel(client, "install", id="nope")
    assert "This installation is gone" in _panel(client, "install")
    assert not _press(client, "install", "cancel", id="nope", group="1").json()["ok"]


def test_install_as_a_job(client: TestClient, host: FakeHost) -> None:
    host.answers = _repository(_sim("htop 3.3"), htop="3.3").answers
    page = _panel(client, "pending")
    assert _keys(page) == ["t1.example.lan"] and 'data-field="query"' in page
    w = Wizard(client, ["t1.example.lan"], "htop")
    assert w.press("plan", "t1.example.lan", selected="htop")["ok"]
    assert host.changes == []
    body = w.press("install", "t1.example.lan")
    assert body["href"] == f"/jobs/{body['toast']['job']}"
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]

    async def settle() -> None:
        for task in list(engine._tasks):
            await task

    client.portal.call(settle)  # type: ignore[union-attr]
    assert host.changes == ["install --no-remove -- htop"]
    entry = client.get("/api/activity", params={"area": "apt"}).json()["entries"][0]
    assert (entry["action"], entry["detail"]["packages"]) == ("apt.install", "htop")


def test_unknown_names_are_not_taken_for_patterns(client: TestClient, host: FakeHost) -> None:
    plugin = _plugin(client)
    (t1,) = plugin.ctx.hosts()
    inputs = {"packages": "curl, python3."}
    result = client.portal.call(plugin.run_action, "install", t1, inputs)  # type: ignore[union-attr]
    assert not result.ok and "Unknown packages: python3." in result.message
    assert host.changes == []


@pytest.mark.parametrize("name", ["curl;reboot", "--yes", "curl-", "$(id)", "Curl", "a b;c", "*"])
def test_bad_names_never_reach_the_host(client: TestClient, host: FakeHost, name: str) -> None:
    for panel, action in (("host", "remove"), ("updates", "apply")):
        body = _press(client, panel, action, host="t1", packages=name).json()
        assert not body["ok"] and "Not valid" in body["toast"]["message"]
    assert host.changes == []


# ------------------------------------------------------------------ removing
PLAN = CommandResult(0, "Remv openssl [3]\nRemv curl [8]\n" + DONE, "")


def test_remove_stops_if_others_need_it(client: TestClient, host: FakeHost) -> None:
    host.answers["--simulate remove"] = PLAN
    body = _press(client, "host", "remove", host="t1", packages="openssl").json()
    assert not body["ok"] and "would go too: curl" in body["toast"]["message"]
    assert host.changes == ["--simulate remove -- openssl"]
    # The job checks it again: the host may have changed since the question.
    sure = {"host": "t1", "packages": "openssl", "confirmed": "true"}
    result = _job(client, "host", "remove", **sure)
    assert not result["ok"] and "would go too: curl" in result["message"]
    assert not any(c.startswith("remove") for c in host.changes)
    result = _job(client, "host", "remove", **sure, dependents="true")
    assert result["ok"] and host.changes[-1] == "remove -- openssl"


@pytest.mark.parametrize("how", [{}, {"purge": "true"}, {"dependents": "true"}])
def test_every_removal_is_simulated_before_it_asks(
    client: TestClient, host: FakeHost, how: dict[str, str]
) -> None:
    _read(client)
    verb = "purge" if "purge" in how else "remove"
    others = "Remv curl [8]\nInst wget (1.2 Debian)\n" if "dependents" in how else ""
    host.answers[f"--simulate {verb}"] = CommandResult(0, f"Remv openssl [3]\n{others}{DONE}", "")
    params = {"host": "t1", "packages": "openssl", **how}
    ask = _press(client, "host", "remove", **params).json()["ask"]
    assert host.changes == [f"--simulate {verb} -- openssl"]  # and nothing else yet
    found = [(c["name"], c["after"]) for c in ask["changes"]]
    also = [("curl", "removed"), ("wget", "1.2")] if others else []
    assert found == [("openssl", "removed"), *also]
    assert ("with its settings" in ask["text"]) is ("purge" in how)
    assert ("1 package that would go too" in ask["text"]) is bool(others)
    assert ("No other package" in ask["note"]) is (not others)
    assert _job(client, "host", "remove", **params, confirmed="true")["ok"]
    assert host.changes[-1] == f"{verb} -- openssl"


def test_simulated_removal_names_the_others(client: TestClient, host: FakeHost) -> None:
    """In workflows."""
    host.answers["--simulate purge"] = PLAN
    plugin = _plugin(client)
    (t1,) = plugin.ctx.hosts()
    inputs = {"packages": "openssl", "purge": True, "dry_run": True}
    result = client.portal.call(plugin.run_action, "remove", t1, inputs)  # type: ignore[union-attr]
    assert result.ok and "would go: curl" in result.message
    assert host.changes == ["--simulate purge -- openssl"]


def test_removal_refusals(client: TestClient, host: FakeHost) -> None:
    assert not _press(client, "host", "remove", host="", selected="curl").json()["ok"]
    body = _press(client, "host", "remove", host="t1", packages="nginx").json()
    assert not body["ok"] and "Not installed: nginx" in body["toast"]["message"]
    result = _job(client, "host", "remove", host="t1", packages="nginx", confirmed="true")
    assert not result["ok"] and "Not installed: nginx" in result["message"]
    host.answers["--simulate remove"] = CommandResult(100, "", "E: Essential packages")
    body = _press(client, "host", "remove", host="t1", packages="libc6").json()
    assert not body["ok"] and "Essential" in body["toast"]["message"]
    result = _job(client, "host", "remove", host="t1", packages="libc6", confirmed="true")
    assert not result["ok"] and "Essential" in result["output"]
    assert not any(c.startswith("remove") for c in host.changes)


def test_autoremove(client: TestClient, host: FakeHost) -> None:
    _job(client, "pending", "check", host="t1")
    page = _panel(client, "updates", host="t1")
    assert "Remove unneeded packages (1)" in page.split('class="table-tools"')[1]  # with the search
    # The question says what goes, from which host.
    question = "Remove 1 package that nothing needs any more from 1 host?"
    question += "\n\nt1.example.lan: libcurl4"
    assert f'data-confirm="{question}"' in page
    assert _job(client, "updates", "autoremove", host="t1")["ok"]
    assert host.changes[-1] == "autoremove"


# ------------------------------------------------------------------ who may do what
def test_without_hosts(client: TestClient) -> None:
    client.put("/api/plugins/apt/tag", json={"tag": None})
    for panel in ("pending", "updates", "host"):
        assert "No hosts to show" in _panel(client, panel)
    assert not _press(client, "pending", "check", host="t1").json()["ok"]


def test_readers_can_look_but_not_change(reader_client: TestClient, host: FakeHost) -> None:
    _read(reader_client)
    for panel in ("pending", "updates", "host"):
        html = _panel(reader_client, panel, host="t1")
        assert "data-action" not in html and "data-key" not in html and "<form" not in html
    assert 'data-filter="kind"' in _panel(reader_client, "host", host="t1")
    assert _press(reader_client, "pending", "check", host="t1").status_code == 403


def test_apt_uses_only_the_public_plugin_api() -> None:
    """What an external plugin could not do, this one must not do either."""
    allowed = {"majakka.core.plugins", "majakka.core.models"}
    for file in Path(apt.__file__).parent.glob("*.py"):
        text = file.read_text(encoding="utf-8")
        used = set(re.findall(r"^\s*(?:from|import) (majakka[\w.]*)", text, re.MULTILINE))
        assert used <= allowed, f"{file.name} uses {used - allowed}"
    assert issubclass(AptPlugin, Plugin)


# ------------------------------------------------------------------ parsing
def test_names() -> None:
    assert package_names("g++, libstdc++6\nlibc6:i386 g++") == ["g++", "libstdc++6", "libc6:i386"]
    assert package_names(" , ") == []


def test_search_order_and_versions() -> None:
    out = "zz - about web servers\nnginx-core - x\nnginx - small web server\nBad - x\nnonsense\n"
    assert [f.name for f in parse_search(out, ["nginx"])] == ["nginx", "nginx-core", "zz"]
    policy = "a:\n  Installed: 1\n  Candidate: 2\nb:\n  Installed: (none)\n  Candidate: (none)\n"
    assert parse_policy(policy) == {"a": ("1", "2"), "b": ("", "")}


# ------------------------------------------------------------------ CVEs
LOOKED = """@@0
@@found
CVE-2026-0001
CVE-2026-0002
CVE-2026-0001
@@1
@@end
"""


class FakeApi:
    """cve.org and the NVD."""

    asked: ClassVar[list[str]] = []
    down = False

    def __init__(self, host: Host, **_: Any) -> None:
        self.name = host.connection.address

    async def __aenter__(self) -> FakeApi:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def request(self, method: str, path: str, *, params: Any = None) -> ApiResponse:
        cve = params["cveId"] if params else path.rpartition("/")[2]
        self.asked.append(f"{self.name} {cve}")
        if self.down:
            raise ConnectionError("no internet")
        body: Any = {"containers": {"cna": {}}}
        if self.name == cves.NVD:
            data = {"version": "3.1", "baseScore": 7.5}
            metric = {"type": "Primary", "cvssData": data}
            body = {"vulnerabilities": [{"cve": {"metrics": {"cvssMetricV31": [metric]}}}]}
        elif cve == "CVE-2026-0002":
            scores = [{"cvssV4_0": {"baseScore": 9.1}}, {"cvssV3_1": {"baseScore": 9.8}}]
            body = {"containers": {"cna": {}, "adp": [{"metrics": scores}]}}
        return ApiResponse(200, "OK", json.dumps(body))


@pytest.fixture
def looked(client: TestClient, host: FakeHost, monkeypatch: pytest.MonkeyPatch) -> FakeHost:
    FakeApi.asked, FakeApi.down = [], False
    host.answers["apt-get changelog"] = CommandResult(0, LOOKED, "")
    monkeypatch.setattr(_plugin(client).ctx.transports, "open_api", FakeApi)
    monkeypatch.setattr(cves, "NVD_PAUSE", 0)
    return host


def _settle(client: TestClient) -> None:
    async def wait() -> None:
        found = _plugin(client)._cves
        for task in list(found._looking.values()):
            await task
        if found._scoring:
            await found._scoring

    client.portal.call(wait)  # type: ignore[union-attr]


def test_rings_of_a_host_filter_its_packages(client: TestClient, looked: FakeHost) -> None:
    for panel in ("host_types", "host_fixable"):
        assert "Nothing read yet" in _panel(client, panel, host="t1")
    _read(client)
    _settle(client)
    sizes = _ring(_panel(client, "host_types", host="t1"))
    assert sum(sizes.values()) == 2
    # Each CVE once, by its own score, and not each update by its worst.
    fixes = _ring(_panel(client, "host_fixable", host="t1"))
    assert fixes == {"critical": 1, "high": 1, "medium": 0, "low": 0, "unknown": 0}

    def shown(**view: str) -> list[str]:
        return _names(_panel(client, "host", host="t1", **view))

    assert shown(fixes="critical") == shown(fixes="high") == ["openssl"]
    assert shown(fixes="low") == [] and len(shown(fixes="nonsense")) == 5
    assert {len(shown(size=k)) for k, n in sizes.items() if n} == {n for n in sizes.values() if n}
    assert shown(fixes="high", kind="unneeded") == []


def test_cves_of_updates(client: TestClient, looked: FakeHost) -> None:
    _read(client)
    _settle(client)
    page = _panel(client, "updates")
    rows = {k: r for r in page.split("<tr>") for k in ("openssl", "curl") if f">{k}<" in r}
    links = re.findall(
        r'class="pill (\w+)" title="([^"]+)">([^<]+)</span><a href="([^"]+)"[^>]*>([^<]+)<',
        rows["openssl"],  # security updates are looked up first
    )
    site = "https://app.opencve.io/cve/"
    assert links == [
        ("critical", "CVSS 3.1: critical", "9.8", f"{site}CVE-2026-0002", "CVE-2026-0002"),
        ("warning", "CVSS 3.1: high", "7.5", f"{site}CVE-2026-0001", "CVE-2026-0001"),
    ]
    assert "not known" in rows["curl"] and "opencve" not in rows["curl"]
    assert "CVE-2026-0001" in _panel(client, "host", host="t1")
    assert not looked.changes  # nothing ran as root
    assert FakeApi.asked.count(f"{cves.NVD} CVE-2026-0001") == 1
    assert f"{cves.NVD} CVE-2026-0002" not in FakeApi.asked  # it has a score already
    # All of it is kept, also after a restart, and not asked for again.
    asked = len(FakeApi.asked)

    async def again() -> tuple[int, int, int]:
        other = AptPlugin(_plugin(client).ctx)
        await other.setup()
        await other.teardown()
        return len(other._states), len(other._cves._fixes), len(other._cves._scores)

    assert client.portal.call(again) == (1, 2, 2)  # type: ignore[union-attr]
    _read(client)
    _settle(client)
    assert len(FakeApi.asked) == asked


def test_how_severe_updates_are(client: TestClient, looked: FakeHost) -> None:
    """Also one that is not labeled as security, if it resolves a CVE."""
    # openssl is looked up first: nothing is known about it. curl resolves two.
    looked.answers["apt-get changelog"] = CommandResult(
        0, LOOKED.replace("@@0\n@@found", "@@0\n@@1\n@@found").replace("0001\n@@1", "0001"), ""
    )
    _read(client)
    _settle(client)
    counts = {"critical": 1, "high": 0, "medium": 0, "low": 0, "unknown": 1}
    assert _ring(_panel(client, "types")) == counts
    chart = re.search(r'data-chart="([^"]+)"', _panel(client, "types"))
    assert chart and json.loads(html.unescape(chart[1]))["colors"] == [
        *("red", "orange", "yellow", "green", "grey")
    ]
    for severity, name in (("critical", "curl"), ("unknown", "openssl")):
        page = _panel(client, "updates", severity=severity)
        assert _keys(page) == [f"{name} on t1.example.lan"]
    # The CVE columns of the hosts, in orange, filter the updates.
    hosts = _panel(client, "pending")
    assert ">Security<" not in hosts
    assert hosts.index(">Crit<") < hosts.index(">High<") < hosts.index(">≤ Med<")
    assert hosts.index(">≤ Med<") < hosts.index(">Major<")
    for group in ("Security updates", "Version change"):
        assert f'data-group="{group}"' in hosts
    # Crit counts curl: it is not labeled as security, but resolves CVEs. ≤ Med counts openssl,
    # which has no score, and High, which does not count those that are Critical, none.
    row = re.search(r"<tbody><tr>(.*?)</tr>", hosts, re.S)
    assert row
    cells = re.findall(r'<td(?: class="(?!tick)[^"]*")?>(.*?)</td>', row[1], re.S)
    assert [re.sub(r"<[^>]+>", "", c).strip() for c in cells[2:5]] == ["1", "0", "1"]
    chosen = re.findall(r'class="link choose warning" data-choose="cves" value="([^"]+)"', hosts)
    assert chosen == ["critical t1", "lower t1"]
    assert _keys(_panel(client, "updates", cves="critical t1")) == ["curl on t1.example.lan"]
    assert _keys(_panel(client, "updates", cves="lower t1")) == ["openssl on t1.example.lan"]
    assert len(_keys(_panel(client, "updates", cves="none"))) == 2  # clicked again: all of them
    assert _keys(_panel(client, "updates", cves="critical t1", severity="unknown")) == []
    hosts = _panel(client, "pending", cves="critical t1")
    assert 'value="none" aria-pressed="true"' in hosts
    words = {9.8: "critical", 9: "critical", 8.9: "high", 7: "high", 6.9: "medium", 3.9: "low"}
    assert {s: pages._word(s) for s in words} == words


def test_cves_can_be_off(client: TestClient, looked: FakeHost) -> None:
    url = "/api/plugins/apt/settings"
    assert client.put(url, json={"settings": {"cves": False}}).status_code == 200
    _read(client)
    _settle(client)
    assert FakeApi.asked == [] and "CVEs" not in _panel(client, "updates")


def test_scores_without_internet(
    client: TestClient, looked: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeApi.down = True
    _read(client)

    async def wait() -> None:
        async with asyncio.timeout(5):
            await asyncio.gather(*_plugin(client)._cves._looking.values())
        await asyncio.sleep(0.1)

    client.portal.call(wait)  # type: ignore[union-attr]
    assert len(FakeApi.asked) == 2  # and then it waits
    page = _panel(client, "updates")
    assert "CVE-2026-0002" in page and "being looked up" in page


def test_the_command_for_changelogs() -> None:
    update = PendingUpdate(
        package="libssl3",
        current_version="3.0-1+b1",
        available_version="3.0-2",
        metadata={"source": "openssl", "source_version": "3.0-1"},
    )
    change = cves.change_of(update)
    assert change == ("openssl", "3.0-1", "3.0-2", "libssl3")
    (_, _, script) = shlex.split(cves.look_command([change]))
    assert "\nlook 0 libssl3 3.0-1 3.0-2\n" in script
    bad = change._replace(new="1; reboot")
    assert "'1; reboot'" in shlex.split(cves.look_command([bad]))[2]


def test_the_source_of_a_package() -> None:
    line = "@@sources\ncurl\tamd64\tcurl-src\t8.5.0-1\nbroken\n@@auto"
    state = parse(STATE.replace("@@auto", line), "x", datetime.now(UTC), None)
    assert cves.change_of(state.updates[0]).source == "curl-src"
    assert cves.change_of(state.updates[1]) == ("openssl", "3.0.13-1", "3.0.13-2", "openssl")


def test_links_in_a_cell() -> None:
    many = [Link(text=f"L{n}", href="/x") for n in range(5)]
    table = Table(columns=["A"], rows=[[Links(links=many, sort=2)], [Links(links=[], sort=None)]])
    assert [len(r[1][0].links) for r in table_page(table, 0, {"sort.0": "+A"}).rows] == [5, 0]
    table = table.model_copy(update={"search": True})
    assert [r[1][0].links for r in table_page(table, 0, {"search.0": "l4"}).rows] == [many]
    # All of them, side by side: the browser folds what does not fit on two lines.
    cell = templates.env.get_template("_panel_content.html").make_module({"content": None}).cell
    html = str(cell(Links(links=many)))
    assert html.count("<a ") == 5 and "data-clamp" in html
    assert '<button type="button" class="link links-toggle" aria-expanded="false" hidden>' in html
    with pytest.raises(ValueError):
        Link(text="x", href="javascript:alert(1)")
    with pytest.raises(ValueError):
        Link(text="x", href="/x", note="no pill")


def test_data_points(client: TestClient, looked: FakeHost) -> None:
    """For Host.facts, with those of other plugins."""
    _read(client)

    def data() -> dict[str, int]:
        (t1,) = client.app.state.runtime.inventory.all()  # type: ignore[attr-defined]
        return dict(t1.facts.get("data", {}))

    # openssl is labeled as security. Its CVEs are not known yet, or their scores.
    first = data()
    assert first["updates"] == 2 and sum(v for k, v in first.items() if k != "updates") <= 1
    _settle(client)
    assert data() == {
        "updates": 2,
        "reboot": 0,
        **{"security.critical": 1, "security.high": 0, "security.medium": 0},
        **{"security.low": 0, "security.unknown": 0},
    }
    assert (
        '<td class="fixed">1</td><td class="fixed">2</td>'
        in client.get("/plugins/apt/settings").text
    )  # updates: on one host, two in all


def test_data_points_can_be_off(client: TestClient, host: FakeHost) -> None:
    _read(client)

    def data() -> dict[str, int]:
        (t1,) = client.app.state.runtime.inventory.all()  # type: ignore[attr-defined]
        return dict(t1.facts.get("data", {}))

    assert data()["updates"] == 2
    page = client.get("/plugins/apt/settings").text
    assert 'name="data-all" checked' in page and 'name="data-updates"' in page
    form = {"csrf": csrf_from(client, "/hosts"), "tag": "apt", "refresh": "", "data": "yes"}
    keep = {"data-all": "on", "data-security.critical": "on"}
    assert client.post("/plugins/apt/settings", data=form | keep).status_code == 200
    assert data() == {"security.critical": 0}
    assert client.post("/plugins/apt/settings", data=form).status_code == 200
    assert data() == {}
    page = client.get("/plugins/apt/settings").text
    assert (
        'name="data-all" checked' not in page and 'name="data-security.critical" aria-label' in page
    )
    assert client.post("/plugins/apt/settings", data=form | {"data-all": "on"}).status_code == 200
    assert data() == {}  # no data point is chosen


def test_data_on_the_page_of_the_host(client: TestClient, host: FakeHost) -> None:
    web = {"name": "web01.example.lan", "address": "192.0.2.10", "os_type": "linux"}
    web |= {"ping": False, "tags": ["apt"], "settings": {"username": "m", "auth": "password"}}
    made = client.post("/api/hosts", json=web | {"settings": web["settings"] | {"password": "x"}})
    assert made.status_code == 201, made.text
    path = f"/hosts/{made.json()['id']}/edit"
    assert "No plugin provided data about this host yet." in drawer_get(client, path).text
    plugin = _plugin(client)
    new = next(h for h in plugin.ctx.hosts() if h.id == made.json()["id"])
    assert client.portal.call(plugin.run_action, "list", new, {}).ok  # type: ignore[union-attr]
    page = drawer_get(client, path).text
    assert "<summary>Data from plugins</summary>" in page
    row = page.split("<code>updates</code>")[1].split("</tr>")[0]
    assert 'href="/plugins/apt/settings#data">Apt Packages</a>' in row
    assert re.findall(r'<td class="fixed">([^<]*)</td>', row) == ["2", "yes", "2"]
    hosts = client.get("/hosts").text
    assert "<th" in hosts and ">Patches<" in hosts and ">Crit<" in hosts
    line = hosts.split("web01.example.lan</a>")[1].split("</tr>")[0]
    assert re.findall(r'<td class="mark"[^>]* data-sort="(-?\d+)">', line) == ["2", "0", "0", "0"]
    assert re.findall(r'<a class="count ?(\w*)" href="/plugins/apt"[^>]*>(\d+)<', line) == [
        ("", "2"),
        ("", "0"),
        ("", "0"),
    ]
    assert hosts.index(">Patches<") < hosts.index(">Crit<") < hosts.index(">High<")
    assert hosts.index(">High<") < hosts.index(">Reboot<") < hosts.index(">Ping<")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    found = {DataPoint.UPDATES: 3, DataPoint.SECURITY_HIGH: 1, DataPoint.SECURITY_CRITICAL: 1}
    client.portal.call(runtime.host_data.report, "apt", new, found)  # type: ignore[union-attr]
    line = client.get("/hosts").text.split("web01.example.lan</a>")[1].split("</tr>")[0]
    assert re.findall(r'<a class="count ?(\w*)" href="/plugins/apt"[^>]*>(\d+)<', line) == [
        ("", "3"),
        ("warn", "1"),
        ("warn", "1"),
    ]


def test_data_columns_only_with_data(client: TestClient) -> None:
    assert ">Patches<" in client.get("/hosts").text
    # Windows Update gives the same data: only apt's is left.
    windows = {"csrf": csrf_from(client, "/hosts"), "tag": "msft-wu", "refresh": "", "data": "yes"}
    assert client.post("/plugins/msft_wu/settings", data=windows).status_code == 200
    form = {"csrf": csrf_from(client, "/hosts"), "tag": "apt", "refresh": "", "data": "yes"}
    form |= {"data-all": "on", "data-updates": "on"}
    assert client.post("/plugins/apt/settings", data=form).status_code == 200
    hosts = client.get("/hosts").text
    assert ">Patches<" in hosts and ">Crit<" not in hosts and ">High<" not in hosts
    del form["data-all"]
    assert client.post("/plugins/apt/settings", data=form).status_code == 200
    hosts = client.get("/hosts").text
    assert ">Patches<" not in hosts and ">Crit<" not in hosts


# ------------------------------------------------------------------ upgrades with a preview
SIMULATED = """Reading package lists...
The following packages will be REMOVED:
  old-tool
The following NEW packages will be installed:
  libnew1
The following packages will be upgraded:
  curl
Inst curl [8.5.0-1] (8.5.0-2 Debian:13/stable [amd64])
Inst libnew1 (1.0-1 Debian:13/stable [amd64])
Remv old-tool [2.0]
Conf curl (8.5.0-2 Debian:13/stable [amd64])
"""


def _previewed(client: TestClient) -> None:
    tasks = _plugin(client)._previews._tasks

    async def wait() -> None:
        for task in list(tasks):
            await task

    client.portal.call(wait)  # type: ignore[union-attr]


def test_upgrade_with_a_preview(client: TestClient, host: FakeHost) -> None:
    _read(client)
    hosts = _panel(client, "pending")
    assert 'data-action="preview"' in hosts and "apt full-upgrade on t1.example.lan" in hosts
    host.answers["--simulate dist-upgrade"] = CommandResult(0, SIMULATED, "")
    body = _press(client, "pending", "preview", host="t1", mode="full").json()
    assert body["ok"] and body["href"] == "/plugins/apt/pages/upgrade?host=t1&mode=full"
    assert host.changes == ["--simulate dist-upgrade"]  # nothing has changed
    _previewed(client)
    assert client.get(body["href"]).status_code == 200
    page = html.unescape(re.sub(r"<[^>]+>", " ", _panel(client, "upgrade", host="t1", mode="full")))
    page = " ".join(page.split())
    assert "It would have 1 package upgraded, 1 new package installed, 1 package removed." in page
    assert "These packages would be removed: old-tool." in page
    assert "curl 8.5.0-1 8.5.0-2" in page and "libnew1 1.0-1" in page
    done = _job(client, "upgrade", "apply", host="t1", mode="full")
    assert done["ok"] and host.changes[-1] == "dist-upgrade"
    again = _press(client, "upgrade", "apply", host="t1", mode="full").json()
    assert not again["ok"] and "Simulate it again" in again["toast"]["message"]
    assert "It has started." in _panel(client, "upgrade", host="t1", mode="full")
    gone = _panel(client, "upgrade", host="t1", mode="upgrade")
    assert "There is no such preview" in gone
    cancel = _press(client, "upgrade", "cancel", host="t1", mode="full").json()
    assert cancel["ok"] and cancel["href"] == "/plugins/apt"


def test_proxmox_always_uses_full_upgrade(client: TestClient, host: FakeHost) -> None:
    _is(client, "Proxmox VE 9.1.2")
    t1 = _read(client)
    assert "Proxmox VE hosts always use full-upgrade" in _panel(client, "pending")
    body = _press(client, "pending", "preview", host="t1", mode="upgrade").json()
    assert not body["ok"] and host.changes == []
    plugin = _plugin(client)
    result = client.portal.call(plugin.run_action, "apply", t1, {"mode": "upgrade"})  # type: ignore[union-attr]
    assert result.ok and host.changes == ["dist-upgrade"]
    # Single packages are still only those.
    client.portal.call(plugin.run_action, "apply", t1, {"mode": "upgrade", "packages": "curl"})  # type: ignore[union-attr]
    assert host.changes[-1] == "install --only-upgrade --no-remove -- curl"


def test_versions_link_to_their_changelogs(client: TestClient, host: FakeHost) -> None:
    address = (
        "https://metadata.ftp-master.debian.org/changelogs//main/c/curl/curl_8.5.0-2_changelog"
    )
    host.answers["--print-uris"] = CommandResult(0, f"curl '{address}'\nopenssl 'file:///x'\n", "")
    _read(client)
    updates = _panel(client, "updates")
    assert f'<a href="{address}" target="_blank" rel="noopener">8.5.0-2</a>' in updates
    assert ">3.0.13-2<" in updates  # not on the web: no link
    assert updates.count('<span class="cell-to">') == 2 and 'class="table-wrap lines-2"' in updates
    head = re.findall(r'<th class="fixed"[^>]*data-column="([^"]+)"', updates)
    assert {"Package", "Version"} <= set(head) and "CVEs" not in head
    # Kept for the same update, without asking again.
    del host.answers["--print-uris"]
    _read(client)
    assert address in _panel(client, "updates")


def test_a_busy_host_keeps_the_status_column_centered() -> None:
    from majakka.core.plugins import Cell, Table
    from majakka.web.tables import column_looks

    dot = Cell(text="Up to date", dot=True, status=HealthStatus.OK)
    table = Table(columns=["Status"], rows=[[dot], [pages.busy_cell("installing")]])
    assert column_looks(table) == ["center"]
