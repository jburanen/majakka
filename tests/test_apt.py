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
from majakka.core.models import PatchOptions, PendingUpdate
from majakka.core.plugins import Plugin
from majakka.core.transport.base import CommandResult
from majakka.plugins import apt
from majakka.plugins.apt import AptPlugin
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
def host(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> FakeHost:
    fake = FakeHost()

    async def open_(_: Any) -> FakeHost:
        return fake

    monkeypatch.setattr(_plugin(client).ctx.transports, "open", open_)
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


def _keys(html: str) -> list[str]:
    return re.findall(r'data-key="([^"]+)"', html)


def _ring(html: str) -> dict[str, int]:
    match = re.search(r'data-chart="([^"]+)"', html)
    assert match
    chart = json.loads(unescape(match[1]))
    return dict(zip(chart["keys"], chart["series"][0]["values"], strict=True))


def test_overview(client: TestClient, host: FakeHost) -> None:
    for panel in ("types", "sizes", "numbers", "pending"):
        assert "ot read yet" in _panel(client, panel)
    assert "Check t1.example.lan for updates" in _panel(client, "pending")  # also the first time
    assert "data-fit" in client.get("/plugins/apt").text
    host.state = STATE.replace("8.5.0-2 amd64", "9.0.1-1 amd64").replace(
        "@@end", "@@pro\noff\n@@end"
    )
    _job(client, "pending", "check", host="")
    assert _ring(_panel(client, "types")) == {"security": 1, "other": 1}
    assert _ring(_panel(client, "sizes")) == {"major": 1, "minor": 0, "patch": 1, "other": 0}
    assert _panel(client, "numbers").count("<strong>1</strong>") == 3

    row = "<td>t1.example.lan (2)</td>"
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


def test_overview_of_some_hosts(client: TestClient, host: FakeHost) -> None:
    for panel in ("types", "sizes", "numbers", "pending"):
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
    for panel in ("pending", "updates", "installed"):
        assert "Not read yet: t1.example.lan" in _panel(client, panel)
    result = _job(client, "updates", "check", host="")
    assert result["message"] == "2 update(s) available, 1 for security."
    assert host.changes == ["update -qq"]
    assert "Not read yet" not in _panel(client, "pending")
    assert _keys(_panel(client, "updates")) == ["openssl", "curl"]  # security first
    page = _panel(client, "installed", host="t1")
    # Not the one that was removed. The one of another architecture has it in its name.
    assert _keys(page) == ["curl", "libc6", "libc6:i386", "libcurl4", "openssl"]
    assert "&lt;b&gt;URLs" in page and "<b>URLs" not in page
    assert _keys(_panel(client, "installed")) == []  # all hosts: only for looking
    entries = client.get("/api/activity").json()["entries"]
    assert [(e["action"], e["actor"]) for e in entries if e["job_id"]] == [
        ("apt.check", "admin"),
        ("job.start", "admin"),
    ]


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        ({"kind": "manual"}, ["curl", "openssl"]),
        ({"kind": "auto"}, ["libc6", "libc6:i386", "libcurl4"]),
        ({"kind": "unneeded"}, ["libcurl4"]),
        ({"kind": "nonsense"}, ["curl", "libc6", "libc6:i386", "libcurl4", "openssl"]),
        ({"search.0": "CURL tool"}, ["curl"]),
        ({"search.0": "nothing-like-it"}, []),
    ],
)
def test_filter_and_search_installed(
    client: TestClient, host: FakeHost, view: dict[str, str], expected: list[str]
) -> None:
    _job(client, "installed", "list", host="t1")
    assert host.changes == []  # needs no root
    assert _keys(_panel(client, "installed", host="t1", **view)) == expected


def test_packages_are_still_known_after_a_restart(client: TestClient, host: FakeHost) -> None:
    _job(client, "updates", "check", host="t1")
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
    result = _job(client, "installed", "list", host="t1")
    assert not result["ok"] and "does not have apt" in result["message"]


# ------------------------------------------------------------------ updates
@pytest.mark.parametrize(
    ("params", "command"),
    [
        ({"mode": "full"}, "dist-upgrade"),
        ({"mode": "upgrade"}, "upgrade --with-new-pkgs"),
        ({"mode": "security"}, "install --only-upgrade --no-remove -- openssl"),
        (
            {"mode": "upgrade", "selected": "openssl\ncurl\ngone"},
            "install --only-upgrade --no-remove -- curl openssl",
        ),
        (
            {"mode": "upgrade", "selected": "curl", "dry_run": "true"},
            "--simulate install --only-upgrade --no-remove -- curl",
        ),
    ],
)
def test_updates(client: TestClient, host: FakeHost, params: dict[str, str], command: str) -> None:
    result = _job(client, "updates", "apply", host="t1", **params)
    assert host.changes == [command]
    assert result["ok"] and DONE in result["message"]
    assert ("Only simulated" in result["message"]) is ("dry_run" in params)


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
    for panel, action in (("find", "install"), ("installed", "remove"), ("updates", "apply")):
        body = _press(client, panel, action, host="t1", packages=name).json()
        assert not body["ok"] and "Not valid" in body["toast"]["message"]
    assert host.changes == []


# ------------------------------------------------------------------ removing
PLAN = CommandResult(0, "Remv openssl [3]\nRemv curl [8]\n" + DONE, "")


def test_remove_stops_if_others_need_it(client: TestClient, host: FakeHost) -> None:
    host.answers["--simulate remove"] = PLAN
    result = _job(client, "installed", "remove", host="t1", selected="openssl")
    assert not result["ok"] and "would go too: curl" in result["message"]
    assert host.changes == ["--simulate remove -- openssl"]
    result = _job(client, "installed", "remove", host="t1", selected="openssl", dependents="true")
    assert result["ok"] and host.changes[-1] == "remove -- openssl"


def test_simulated_removal_names_the_others(client: TestClient, host: FakeHost) -> None:
    host.answers["--simulate purge"] = PLAN
    params = {"host": "t1", "selected": "openssl", "purge": "true", "dry_run": "true"}
    result = _job(client, "installed", "remove", **params)
    assert result["ok"] and "would go: curl" in result["message"]
    assert host.changes == ["--simulate purge -- openssl"]


def test_removal_refusals(client: TestClient, host: FakeHost) -> None:
    assert not _press(client, "installed", "remove", host="", selected="curl").json()["ok"]
    result = _job(client, "installed", "remove", host="t1", selected="nginx")
    assert not result["ok"] and "Not installed: nginx" in result["message"]
    host.answers["--simulate remove"] = CommandResult(100, "", "E: Essential packages")
    result = _job(client, "installed", "remove", host="t1", selected="libc6")
    assert not result["ok"] and "Essential" in result["output"]
    assert not any(c.startswith("remove") for c in host.changes)


def test_autoremove(client: TestClient, host: FakeHost) -> None:
    _job(client, "updates", "check", host="t1")
    assert "Remove unneeded packages (1)" in _panel(client, "updates", host="t1")
    assert _job(client, "updates", "autoremove", host="t1")["ok"]
    assert host.changes[-1] == "autoremove"


# ------------------------------------------------------------------ who may do what
def test_without_hosts(client: TestClient) -> None:
    client.put("/api/plugins/apt/tag", json={"tag": None})
    for panel in ("pending", "updates", "installed", "find"):
        assert "No hosts to show" in _panel(client, panel)
    assert not _press(client, "updates", "check", host="t1").json()["ok"]


def test_readers_can_look_but_not_change(reader_client: TestClient) -> None:
    for panel in ("pending", "updates", "installed", "find"):
        html = _panel(reader_client, panel)
        assert "data-action" not in html and "data-key" not in html and "<form" not in html
    assert 'data-filter="host"' in _panel(reader_client, "installed")
    assert _press(reader_client, "updates", "check", host="t1").status_code == 403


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
