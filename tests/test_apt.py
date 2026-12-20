"""The apt plugin: its page, jobs and cache, with a host that answers as apt does."""

from __future__ import annotations

import json
import re
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from conftest import csrf_from
from majakka.core.access import Known
from majakka.core.models import Host, PatchOptions, PendingUpdate
from majakka.core.plugins import Plugin
from majakka.core.transport.base import CommandResult
from majakka.plugins import apt
from majakka.plugins.apt import AptPlugin
from majakka.plugins.apt.pages import labels
from majakka.plugins.apt.state import package_names, parse_candidates, parse_search, size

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


def _keys(html: str) -> list[str]:
    return re.findall(r'data-key="([^"]+)"', html)


def _ring(html: str) -> dict[str, int]:
    match = re.search(r'data-chart="([^"]+)"', html)
    assert match
    chart = json.loads(unescape(match[1]))
    return dict(zip(chart["keys"], chart["series"][0]["values"], strict=True))


def test_overview(client: TestClient, host: FakeHost) -> None:
    for panel in ("types", "sizes", "hosts", "systems", "pending"):
        assert "ot read yet" in _panel(client, panel)
    assert "Check t1.example.lan for updates" in _panel(client, "pending")  # also the first time
    assert "data-fit" in client.get("/plugins/apt").text
    host.state = STATE.replace("8.5.0-2 amd64", "9.0.1-1 amd64").replace(
        "@@end", "@@pro\noff\n@@end"
    )
    _job(client, "pending", "check", host="")
    assert _ring(_panel(client, "types")) == {"security": 1, "other": 1}
    assert _ring(_panel(client, "sizes")) == {"major": 1, "minor": 0, "patch": 1, "other": 0}

    row = '<td><a href="/plugins/apt/hosts/t1">t1.example.lan</a> (2 to upgrade)</td>'
    page = _panel(client, "pending")
    assert 'data-filter="type"' not in page and 'data-column="Installed"' in page
    assert 'title="Check t1.example.lan for updates. Last: 20' in page
    assert row in page and 'title="Ubuntu Pro is not enabled"' in page
    assert 'class="dot critical" role="img" title="Security updates are pending"' in page
    assert row in _panel(client, "pending", type="security")
    assert row in _panel(client, "pending", type="security", size="patch")
    # Each filter fits an update, but none fits both.
    page = _panel(client, "pending", type="security", size="major")
    assert row not in page and "No host has such updates." in page
    assert row in _panel(client, "pending", type="nonsense")


def test_updates_by_host_and_os(
    client: TestClient, host: FakeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    t1, plugin = _read(client), _plugin(client)
    state = plugin._states["t1"]
    assert _ring(_panel(client, "hosts")) == {"t1": 2}
    assert _ring(_panel(client, "systems")) == {"unknown": 2}
    # As soon as Majakka knows the OS, without reading the packages again.
    access = client.app.state.runtime.access  # type: ignore[attr-defined]
    access._known["t1"] = Known(connection=t1.connection, os="Debian 12")
    assert _ring(_panel(client, "systems")) == {"Debian": 2}
    (t1,) = plugin.ctx.hosts()

    # More hosts than a ring has parts: t2 to t10, with one update each, or none.
    hosts = [t1]
    for i in range(2, 11):
        new = {"id": f"t{i}", "name": f"h{i:02}.example.lan"}
        # Two versions of Ubuntu are one part.
        facts = {"os": "Ubuntu 24.04" if i < 4 else "Ubuntu 26.04"} if i < 5 else {}
        hosts.append(t1.model_copy(update={**new, "facts": facts}))
        more = {"updates": state.updates[: i < 10]}
        plugin._states[f"t{i}"] = state.model_copy(update=more)
    monkeypatch.setattr(plugin.ctx, "hosts", lambda: hosts)
    one_each = {f"t{i}": 1 for i in range(2, 8)}
    assert _ring(_panel(client, "hosts")) == {"t1": 2, **one_each, "*": 2}
    assert _ring(_panel(client, "systems")) == {"unknown": 5, "Ubuntu": 3, "Debian": 2}
    assert "3 others" in _panel(client, "hosts") and "Not known" in _panel(client, "systems")

    def shown(**view: str) -> list[str]:
        return re.findall(r'href="/plugins/apt/hosts/([^"]+)"', _panel(client, "pending", **view))

    assert shown(on="t3") == ["t3"] and shown(on="*") == ["t8", "t9"]  # t10 has no updates
    assert shown(os="Ubuntu") == ["t2", "t3", "t4"]
    assert shown(os="Ubuntu", on="t1") == [] and len(shown(on="nonsense")) == 10
    assert shown(os="Debian", type="security") == ["t1"]

    # By Package follows the rings too, and shows only the updates that fit.
    def packages(**view: str) -> list[str]:
        return _keys(_panel(client, "updates", **view))

    first = state.updates[0].package
    assert len(packages()) == len(packages(on="nonsense")) == 10
    assert packages(on="t1") == ["openssl on t1.example.lan", "curl on t1.example.lan"]
    assert packages(on="t1", type="security") == ["openssl on t1.example.lan"]
    assert packages(on="t1", type="other") == ["curl on t1.example.lan"]
    assert packages(on="*") == [f"{first} on h08.example.lan", f"{first} on h09.example.lan"]
    assert packages(os="Debian", size="major") == []
    assert "No such updates." in _panel(client, "updates", os="Debian", size="major")
    page = client.get("/plugins/apt").text.split('id="dashboard"')[1]
    assert page.count('data-shares="type size on os"') == 6  # four rings and two tables


def test_proxmox_is_not_debian(client: TestClient, host: FakeHost) -> None:
    host.state = STATE.replace("openssl\t", "pve-manager\t")
    _read(client)
    assert _ring(_panel(client, "systems")) == {"Proxmox VE": 2}


def test_overview_of_some_hosts(client: TestClient, host: FakeHost) -> None:
    for panel in ("types", "sizes", "hosts", "systems", "pending"):
        assert "has a tag of: critical" in _panel(client, panel, tags="critical")
        assert "has a tag of" not in _panel(client, panel, tags="critical, APT")


def test_ubuntu_pro_is_blank_elsewhere(client: TestClient, host: FakeHost) -> None:
    _job(client, "pending", "check", host="")
    assert "Ubuntu Pro is" not in _panel(client, "pending")
    host.state = STATE.replace("@@end", "@@pro\non\n@@end")
    _job(client, "pending", "check", host="")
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
        assert "Not read yet: t1.example.lan" in _panel(client, panel, host="t1")
    result = _job(client, "pending", "check", host="")
    assert result["message"] == "2 update(s) available, 1 for security."
    assert host.changes == ["update -qq"]
    assert "Not read yet" not in _panel(client, "pending")
    page = _panel(client, "updates")  # security first
    assert _keys(page) == ["openssl on t1.example.lan", "curl on t1.example.lan"]
    assert 'data-filter="host"' not in page and 'data-action="check"' not in page
    buttons = re.findall(r"<button[^>]*data-action[^>]*>([\w ()]+)</button>", page)
    assert buttons == [
        "Install security updates",
        "Remove unneeded packages (1)",
        "Upgrade selected",
        "Simulate",
    ]
    assert re.findall(r'title="(Upgrade [^"]+)"', page) == [
        "Upgrade openssl to 3.0.13-2",
        "Upgrade curl to 8.5.0-2",
    ]
    assert '<a href="/plugins/apt/hosts/t1">t1.example.lan</a>' in page
    page = _panel(client, "host", host="t1")
    # Not the one that was removed. The one of another architecture has it in its name.
    assert _keys(page) == ["openssl", "curl", "libc6", "libc6:i386", "libcurl4"]
    assert "&lt;b&gt;URLs" in page and "<b>URLs" not in page
    assert 'title="Upgrade openssl to 3.0.13-2"' in page and page.count('data-action="apply"') == 2
    assert "3.0.13-2</td>" in page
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
    assert _keys(_panel(client, "host", host="t1", **view)) == expected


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
    assert 'data-panel="apt/numbers"' not in main
    assert "<h2>By Package</h2>" in main
    offered = re.findall(r'data-add="apt/([^"]+)"', client.get("/").text)
    assert offered == ["types", "sizes", "hosts", "systems", "pending"]
    page = client.get("/plugins/apt/hosts/t1").text
    shown = page.split('id="dashboard"')[1]
    assert re.findall(r'data-panel="([^"]+)"', shown) == ["apt/host"]
    assert '<a href="/plugins/apt">Debian APT</a>' in page and "t1.example.lan</h1>" in page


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
def test_search_and_install(client: TestClient, host: FakeHost) -> None:
    host.answers = {
        "apt-cache search": CommandResult(
            0, "bashtop - like htop\nhtop - interactive processes viewer\n", ""
        ),
        "apt-cache policy": CommandResult(0, "htop:\n  Installed: (none)\n  Candidate: 3.3\n", ""),
    }
    body = _press(client, "find", "search", host="t1", query="  htop ").json()
    assert body["view"] == {"host": "t1", "query": "htop"}
    page = _panel(client, "find", **body["view"])
    assert _keys(page) == ["htop", "bashtop"] and "<td>3.3</td>" in page
    result = _job(client, "find", "install", host="t1", selected="htop")
    assert result["ok"] and host.changes == ["install --no-remove -- htop"]
    entry = client.get("/api/activity", params={"area": "apt"}).json()["entries"][0]
    assert (entry["action"], entry["detail"]["packages"]) == ("apt.install", "htop")


def test_unknown_names_are_not_taken_for_patterns(client: TestClient, host: FakeHost) -> None:
    result = _job(client, "find", "install", host="t1", packages="curl, python3.")
    assert not result["ok"] and "Unknown packages: python3." in result["message"]
    assert host.changes == []


@pytest.mark.parametrize("name", ["curl;reboot", "--yes", "curl-", "$(id)", "Curl", "a b;c", "*"])
def test_bad_names_never_reach_the_host(client: TestClient, host: FakeHost, name: str) -> None:
    for panel, action in (("find", "install"), ("host", "remove"), ("updates", "apply")):
        body = _press(client, panel, action, host="t1", packages=name).json()
        assert not body["ok"] and "Not valid" in body["toast"]["message"]
    assert host.changes == []


# ------------------------------------------------------------------ removing
PLAN = CommandResult(0, "Remv openssl [3]\nRemv curl [8]\n" + DONE, "")


def test_remove_stops_if_others_need_it(client: TestClient, host: FakeHost) -> None:
    host.answers["--simulate remove"] = PLAN
    result = _job(client, "host", "remove", host="t1", selected="openssl")
    assert not result["ok"] and "would go too: curl" in result["message"]
    assert host.changes == ["--simulate remove -- openssl"]
    result = _job(client, "host", "remove", host="t1", selected="openssl", dependents="true")
    assert result["ok"] and host.changes[-1] == "remove -- openssl"


def test_simulated_removal_names_the_others(client: TestClient, host: FakeHost) -> None:
    host.answers["--simulate purge"] = PLAN
    params = {"host": "t1", "selected": "openssl", "purge": "true", "dry_run": "true"}
    result = _job(client, "host", "remove", **params)
    assert result["ok"] and "would go: curl" in result["message"]
    assert host.changes == ["--simulate purge -- openssl"]


def test_removal_refusals(client: TestClient, host: FakeHost) -> None:
    assert not _press(client, "host", "remove", host="", selected="curl").json()["ok"]
    result = _job(client, "host", "remove", host="t1", selected="nginx")
    assert not result["ok"] and "Not installed: nginx" in result["message"]
    host.answers["--simulate remove"] = CommandResult(100, "", "E: Essential packages")
    result = _job(client, "host", "remove", host="t1", selected="libc6")
    assert not result["ok"] and "Essential" in result["output"]
    assert not any(c.startswith("remove") for c in host.changes)


def test_autoremove(client: TestClient, host: FakeHost) -> None:
    _job(client, "pending", "check", host="t1")
    assert "Remove unneeded packages (1)" in _panel(client, "updates", host="t1")
    assert _job(client, "updates", "autoremove", host="t1")["ok"]
    assert host.changes[-1] == "autoremove"


# ------------------------------------------------------------------ who may do what
def test_without_hosts(client: TestClient) -> None:
    client.put("/api/plugins/apt/tag", json={"tag": None})
    for panel in ("pending", "updates", "host", "find"):
        assert "No hosts to show" in _panel(client, panel)
    assert not _press(client, "pending", "check", host="t1").json()["ok"]


def test_readers_can_look_but_not_change(reader_client: TestClient, host: FakeHost) -> None:
    _read(reader_client)
    for panel in ("pending", "updates", "host", "find"):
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


def test_search_order_and_candidates() -> None:
    out = "zz - about web servers\nnginx-core - x\nnginx - small web server\nBad - x\nnonsense\n"
    assert [f.name for f in parse_search(out, ["nginx"])] == ["nginx", "nginx-core", "zz"]
    policy = "a:\n  Installed: 1\n  Candidate: 2\nb:\n  Candidate: (none)\n"
    assert parse_candidates(policy) == {"a": "2"}
