"""The Oxidized plugin, against a small server that answers as oxidized-web does, in the versions up
to 0.19 and since. The scripts for the file with the nodes run in a real shell with awk."""

from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from, drawer_get
from majakka.core.inventory import HostSpec
from majakka.core.transport.base import CommandResult
from majakka.plugins import oxidized
from majakka.plugins.oxidized import OxidizedPlugin, api, source
from majakka.plugins.oxidized.masking import mask
from majakka.plugins.oxidized.source import Row, SourceError
from majakka.plugins.oxidized.state import Node, State, parse_nodes

needs_shell = pytest.mark.skipif(
    not all(map(shutil.which, ("sh", "awk"))), reason="needs a shell with awk"
)
CONFIG = """---
username: admin
password: hunter2
interval: 3600
model_map:
  cisco: ios
rest: 127.0.0.1:8888/ox
groups:
  office:
    password: hunter2
source:
  default: csv
  csv:
    file: ~/.config/oxidized/router.db
    delimiter: !ruby/regexp /:/
    gpg: false
    gpg_password: hunter2
    map:
      name: 0
      ip: 1
      model: 2
      group: 3
      username: 4
      password: 5
    vars_map:
      enable: 6
output:
  default: git
  git:
    password: hunter2
"""
ROUTER_DB = (
    "# the core\n"
    "sw1:192.0.2.11:ios:office:admin:hunter2:hunter3\r\n"
    "\n"
    "rt1:192.0.2.12:junos::admin:hunter2:\n"
    "sw1:192.0.2.13:ios:lab"
)


def _at(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S UTC")


class FakeOxidized:
    """Loads its nodes from the file, as Oxidized does, and backs them up when asked to."""

    def __init__(self, file: Path) -> None:
        self.file, self.new = file, True
        self.asked: list[str] = []
        self.last: dict[str, dict[str, Any]] = {}
        self.fails = {"rt1"}
        self.queue: list[str] = []
        self.nodes: list[dict[str, Any]] = []
        self.versions = {"office/sw1": [_at(1), _at(50), _at(900)], "rt1": [_at(30)]}
        same = "".join(f"interface Gi0/{n}\n switchport\n" for n in range(9))
        self.configs = {  # by the version, of which "a" is the newest
            "a": f'hostname "sw1" & <b>\nenable secret 9 newhash\n{same}ntp server 192.0.2.2\n',
            "b": f"hostname sw1\nenable secret 9 oldhash\n{same}ntp server 192.0.2.1\n",
            "c": "hostname first\n",
        }
        self.load()
        for name in ("office/sw1", "rt1"):
            self.run(name, 0.5)

    def load(self) -> None:
        self.nodes = []
        for line in self.file.read_text().splitlines():
            fields = [*line.split(":"), "", "", "", ""]
            if line and not line.startswith("#") and fields[2] in ("ios", "junos"):
                name, ip, model, group = fields[:4]
                full = f"{group}/{name}" if group else name
                self.nodes.append(
                    {"name": name, "full_name": full, "ip": ip, "group": group or "default"}
                    | {"model": model.upper(), "mtime": "unknown", "vars": {}}
                )

    def run(self, name: str, hours: float) -> None:
        status = "no_connection" if name in self.fails else "success"
        self.last[name] = {"end": _at(hours), "status": status, "time": 2.5}

    def answer(self, path: str, query: dict[str, list[str]]) -> tuple[int, str]:
        self.asked.append(path)
        if path == "/ox/nodes.json":
            found = [n | {"last": self.last.get(n["full_name"])} for n in self.nodes]
            while self.queue:  # it runs after this answer
                self.run(self.queue.pop(), 0)
            return 200, json.dumps(found)
        if path == "/ox/reload.json":
            self.load()
            return 200, '["reloaded list of nodes"]'
        if path == "/ox/node/version.json":
            times = self.versions.get(query["node_full"][0], [])
            own = [
                {"date": t, "oid": "abc"[i] * 40, "message": 'x "time":"' * 9}
                | {"author": {"name": "Oxidized", "email": "o@example.com", "time": t}}
                for i, t in enumerate(times)
            ]
            return 200, json.dumps(own, separators=(",", ":"))
        if path == "/ox/node/version/view.json":
            assert (query["node"], query["group"]) == (["sw1"], ["office"])
            text = self.configs.get(query["oid"][0][:1], "version not found")
            if not self.new:  # as for a page, although it is JSON
                text = html.escape(text)
            return 200, json.dumps(text.splitlines(keepends=True))
        if path == "/ox/node/fetch/lab/sw1.json":
            return 200, json.dumps(["hostname lab\n", "snmp-server community hunter2 RO\n"])
        if path.startswith("/ox/node/next/"):
            name = path.removeprefix("/ox/node/next/").removesuffix(".json")
            self.last.pop(name, None)  # as Oxidized does, until it ran
            self.queue.append(name)
            return 200, '["ok"]'
        runs = [{"start": _at(2), "end": _at(1), "time": 3.0}]
        if path == "/ox/nodes/stats.json":
            if not self.new:
                return 200, json.dumps({n["name"]: "#<Oxidized::Node::Stats>" for n in self.nodes})
            own = {"counter": {"success": 8, "fail": 2}, "history": {"success": runs, "fail": runs}}
            return 200, json.dumps({n["full_name"]: own for n in self.nodes})
        if path == "/ox/nodes/stats":
            titles = "Name|Total Runs|Total Failures|Failure Rate|Average Run Time|Last Status|"
            titles += "Last Update|Last Failure"
            head = "".join(f"<th>{t}</th>" for t in titles.split("|"))
            cells = "<td>7</td><td>1</td><td>14.29%</td><td>2.00</td><td><div title='success'>"
            cells += f"</div></td><td class='time'>{_at(1)}</td><td class='time'>never</td>"
            rows = "".join(f"<tr><td>{n['name']}</td>{cells}</tr>" for n in self.nodes)
            return 200, f"<table><tr>{head}</tr><tbody>{rows}</tbody></table>"
        return 404, "Not found"


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[FakeOxidized, int]]:
    folder = tmp_path / ".config/oxidized"
    folder.mkdir(parents=True)
    (folder / "config").write_text(CONFIG, newline="\n")
    (folder / "router.db").write_text(ROUTER_DB, newline="")
    fake = FakeOxidized(folder / "router.db")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            at = urlsplit(self.path)
            status, body = fake.answer(unquote(at.path), parse_qs(at.query))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_: Any) -> None: ...

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield fake, http.server_port
    http.shutdown()
    http.server_close()


def _root(path: Path) -> str:
    """As the shell writes it, also on Windows: /c/Users in place of C:/Users."""
    drive = path.drive.rstrip(":").lower()
    return (f"/{drive}" if drive else "") + path.as_posix()[len(path.drive) :]


class Shell:
    """The Docker host. It runs the commands of the plugin here, but for the search for Oxidized."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.ran, self.said = folder, [""], ""
        self.found = f"@@containers\n@@configs\n{_root(folder)}/.config/oxidized/config\n@@end\n"

    async def __aenter__(self) -> Shell:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        if command == source.FIND_COMMAND:
            return CommandResult(0, self.found, "")
        done = self.sh(command)
        return CommandResult(done.returncode, done.stdout, done.stderr)

    def sh(self, command: str) -> subprocess.CompletedProcess[str]:
        self.ran.append(command)
        if os.name == "nt":  # awk drops "\r" there, unless it is told not to
            command = command.replace(" awk ", " awk -v BINMODE=3 ")
        script = self.folder / "script"  # Windows would change the quotes in an argument
        script.write_text(command, encoding="utf-8", newline="\n")
        done = subprocess.run(
            ["sh", str(script)],
            capture_output=True,
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        out, err = done.stdout.decode(), done.stderr.decode()
        self.said += out + err
        return subprocess.CompletedProcess([], done.returncode, out, err)


def _plugin(client: TestClient) -> OxidizedPlugin:
    plugin = client.app.state.runtime.plugins.get("oxidized")  # type: ignore[attr-defined]
    assert isinstance(plugin, OxidizedPlugin)
    return plugin


def _set(client: TestClient, **settings: str) -> None:
    client.portal.call(_plugin(client).ctx.save_settings, settings)  # type: ignore[union-attr]


@pytest.fixture
def web(
    client: TestClient, server: tuple[FakeOxidized, int], monkeypatch: pytest.MonkeyPatch
) -> FakeOxidized:
    """Only the API: no host has anything to do with it."""
    monkeypatch.setattr(oxidized, "POLL", 0.01)
    _set(client, url=f"http://127.0.0.1:{server[1]}/ox/")
    return server[0]


@pytest.fixture
def shell(
    client: TestClient, web: FakeOxidized, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Shell:
    """With the Docker host in the settings too."""
    shell = Shell(tmp_path)

    async def open_(host: Any) -> Shell:
        assert host.id == "t1"
        return shell

    monkeypatch.setattr(_plugin(client).ctx.transports, "open", open_)
    _set(client, docker_host="t1")
    return shell


def _run(client: TestClient, action: str, **inputs: Any) -> Any:
    return client.portal.call(  # type: ignore[union-attr]
        _plugin(client).run_action, action, None, inputs
    )


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/oxidized/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _drawer(client: TestClient, drawer: str, **view: str) -> str:
    return drawer_get(client, f"/drawers/oxidized/{drawer}?{urlencode(view)}").text


def _press(
    client: TestClient, panel: str, action: str, at: str = "dashboard/panels", **params: str
) -> dict[str, Any]:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    r = client.post(f"/{at}/oxidized/{panel}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]

    async def settle() -> None:
        for task in list(engine._tasks):
            await task

    client.portal.call(settle)  # type: ignore[union-attr]
    return dict(r.json())


# ------------------------------------------------------------------ reading
@needs_shell
@pytest.mark.parametrize("new", [True, False])
def test_reads_the_nodes(
    client: TestClient, shell: Shell, server: tuple[FakeOxidized, int], new: bool
) -> None:
    server[0].new = new
    assert "were not read yet" in _panel(client, "nodes")
    result = _run(client, "list")
    assert result.ok and result.message == "3 nodes, 1 of which failed the last time.", result
    assert result.output == ""
    state = _plugin(client)._state()
    assert state and state.interval == 3600 and state.source.editable
    nodes = {n.full_name: n for n in state.nodes}
    assert list(nodes) == ["lab/sw1", "office/sw1", "rt1"]
    core = nodes["office/sw1"]
    assert core.versions == 3 and core.first and core.newest and core.last_success
    assert datetime.now(UTC) - core.first > timedelta(hours=899)
    assert datetime.now(UTC) - core.last_success < timedelta(hours=1)
    # It failed, but there is a version of it, so it worked before.
    assert nodes["rt1"].last_success and state.says(nodes["rt1"]) == "No connection"
    assert nodes["lab/sw1"].versions == 0 and "Waiting" in _panel(client, "status")
    if new:
        assert core.stats and (core.stats.runs, core.stats.failures) == (10, 2)
    else:  # their page does not say in which group a node is
        assert core.stats is None and nodes["rt1"].stats and nodes["rt1"].stats.runs == 7

    # No secret of the devices leaves the host, nor is one kept.
    assert "hunter" not in shell.said + state.model_dump_json()
    page = _panel(client, "nodes")
    assert "Add a node" in page and "Back up now" in page and "office" in page
    assert "Oxidized did not load" not in _panel(client, "overview")
    assert "lab" in _panel(client, "nodes", status="waiting")
    assert "No nodes to show" in _panel(client, "nodes", status="waiting", model="JUNOS")

    # The versions are only read again if something changed.
    server[0].asked.clear()
    assert _run(client, "list").ok
    assert "/ox/node/version.json" not in server[0].asked
    server[0].nodes[0]["mtime"] = _at(0)
    assert _run(client, "list").ok
    assert server[0].asked.count("/ox/node/version.json") == 1


@needs_shell
def test_oxidized_forgets_when_it_restarts(
    client: TestClient, shell: Shell, server: tuple[FakeOxidized, int]
) -> None:
    assert _run(client, "list").ok
    before = _plugin(client)._state()
    server[0].last.clear()
    assert _run(client, "list").ok
    after = _plugin(client)._state()
    assert before and after
    old, new = before.node("office/sw1"), after.node("office/sw1")
    assert old and new and new.status == "never" and new.last_success == old.last_success


@needs_shell
def test_backs_up_and_waits(
    client: TestClient, shell: Shell, server: tuple[FakeOxidized, int]
) -> None:
    assert _run(client, "list").ok
    done = _run(client, "backup", nodes="office/sw1")
    assert done.ok and done.message == "office/sw1: The last backup worked."
    assert "/ox/node/next/office/sw1.json" in server[0].asked
    done = _run(client, "backup", nodes="rt1, lab/sw1")
    assert not done.ok and done.message == "1 of 2 nodes backed up, 1 failed."
    assert "rt1: No connection" in done.output
    # Two groups have this name, and nothing has the other.
    assert "no node sw1, x$(id)" in _run(client, "backup", nodes="sw1, x$(id)").message
    assert _press(client, "nodes", "backup", selected="rt1\noffice/sw1")["ok"]


# ------------------------------------------------------------------ versions
@pytest.mark.parametrize("new", [True, False])
def test_shows_and_compares_versions(client: TestClient, web: FakeOxidized, new: bool) -> None:
    web.new = new
    assert _run(client, "list").ok
    page = _panel(client, "versions", node="office/sw1")
    assert "Version 3" in page and "First version" in page and page.count("Show changes") == 2
    assert "compare=previous" in _panel(client, "about", node="office/sw1")
    assert client.get("/plugins/oxidized/pages/version?node=office/sw1").status_code == 200

    node = {"node": "office/sw1"}
    page = _panel(client, "configuration", **node)  # the newest
    assert "hostname &#34;sw1&#34; &amp; &lt;b&gt;" in page and "192.0.2.2" in page
    assert "enable secret 9 &lt;hidden&gt;" in page and "newhash" not in page
    assert "hostname first" in _panel(client, "configuration", **node, version="c" * 40)

    page = _panel(client, "configuration", **node, compare="previous")
    assert 'class="diff"' in page and "192.0.2.1" in page and "192.0.2.2" in page
    assert "&lt;hidden, changed&gt;" in page and "hash" not in page
    assert "unchanged lines" in page
    whole = _panel(client, "configuration", **node, compare="previous", whole="true")
    assert "unchanged line" not in whole and "Gi0/4" in whole
    # The older one is on the left, also if it was chosen first.
    page = _panel(client, "configuration", **node, version="c" * 40, compare="a" * 40)
    head = page.partition('class="diff"')[2]
    assert head.index("Version 1") < head.index("Version 3")
    # The first version has none before it, and one that is not there is not asked for.
    first = _panel(client, "configuration", **node, version="c" * 40, compare="previous")
    assert "hostname first" in first and 'class="diff"' not in first
    page = _panel(client, "configuration", **node, version="../x", compare="a" * 40)
    assert "is the same in both" in page


def test_a_node_without_versions(client: TestClient, web: FakeOxidized) -> None:
    assert _run(client, "list").ok
    assert "Last configuration" in _panel(client, "versions", node="lab/sw1")
    page = _panel(client, "configuration", node="lab/sw1")
    assert "hostname lab" in page and "hunter2" not in page
    web.versions.clear()
    assert "Oxidized answered 404" in _panel(client, "configuration", node="rt1")
    assert "no such node" in _panel(client, "configuration", node="x")


def test_configurations_are_not_kept(client: TestClient, web: FakeOxidized) -> None:
    assert _run(client, "list").ok
    _panel(client, "configuration", node="office/sw1", compare="previous")
    plugin = _plugin(client)
    state = plugin._state()
    kept = client.portal.call(plugin.ctx.cache.get, "oxidized")  # type: ignore[union-attr]
    assert state and "hostname" not in state.model_dump_json() + json.dumps(kept.value)


@pytest.mark.parametrize(
    "line",
    [
        "enable secret 5 HUNTER",
        "enable password HUNTER",
        "username admin privilege 15 password 7 HUNTER",
        "username admin password 5 HUNTER role network-admin",
        "snmp-server community HUNTER RO 10",
        "snmp-server host 192.0.2.1 version 2c HUNTER",
        "snmp-agent community read cipher HUNTER",
        "set snmp community HUNTER authorization read-only",
        "snmp-server user u g v3 auth sha HUNTER priv aes 128 HUNTER",
        "radius-server key 7 HUNTER",
        "tacacs-server host 192.0.2.1 key HUNTER",
        "crypto isakmp key HUNTER address 192.0.2.1",
        " ip ospf message-digest-key 1 md5 7 HUNTER",
        " standby 1 authentication HUNTER",
        " standby 1 authentication md5 key-string 7 HUNTER",
        " wpa-psk ascii 0 HUNTER",
        " key-string HUNTER",
        "        set password ENC HUNTER",
        '    set psksecret "HUNTER with \\" spaces HUNTER"',
        '    encrypted-password "HUNTER"; ## SECRET-DATA',
        "    community HUNTER {",
        "add name=x password=HUNTER service=ppp",
        'set wpa2-pre-shared-key="HUNTER" name=x',
        "      <password>HUNTER</password>",
        "      <rocommunity>HUNTER</rocommunity>",
        '  "api_key": "HUNTER",',
    ],
)
def test_hides_secrets(line: str) -> None:
    shown, found = mask(line)
    assert "HUNTER" not in shown and "<hidden>" in shown and found, shown
    assert mask(line.replace("HUNTER", "OTHER"), found)[0].count("<hidden, changed>")
    assert mask(line, found)[0] == shown


@pytest.mark.parametrize(
    "line",
    [
        "service password-encryption",
        "enable secret 5 <secret hidden>",
        "snmp-server community <configuration removed>",
        "key chain OSPF",
        " key 1",
        "ip community-list standard X permit 65000:1",
        " set community 65000:1 additive",
        " neighbor 192.0.2.1 send-community both",
        "monkey see",
        "crypto key generate rsa",
        "interface Gi0/1",
    ],
)
def test_leaves_the_rest(line: str) -> None:
    assert mask(line) == (line, {})


def test_hides_private_keys() -> None:
    # Not a key, and not written as one: the guards of the repository look for that.
    first, last = (f"-----{edge} RSA PRIVATE KEY-----" for edge in ("BEGIN", "END"))
    text = f"a\n{first}\nAAA\nBBB\n{last}\nb"
    shown, found = mask(text)
    assert shown.splitlines()[2:] == ["<hidden>", last, "b"]
    assert "<hidden, changed>" in mask(text.replace("BBB", "CCC"), found)[0]
    assert "AAA" not in mask(text.partition("BBB")[0])[0]


def test_needs_only_the_address(client: TestClient, web: FakeOxidized) -> None:
    result = _run(client, "list")
    assert result.ok and result.message == "3 nodes, 1 of which failed the last time.", result
    page = _panel(client, "nodes")
    assert "Back up now" in page and "Add a node" not in page and "Remove" not in page
    assert "choose the Docker host" in _panel(client, "overview")
    assert _run(client, "backup", nodes="office/sw1").ok and _run(client, "reload").ok
    state = _plugin(client)._state()
    assert state and state.interval is None and not state.rows
    assert not _press(client, "add", "add", "drawers", c0="x", c2="ios")["ok"]
    assert "choose the Docker host" in _drawer(client, "node", node="office/sw1")
    # The settings are of another Oxidized then: what was read does not count.
    _set(client, url="http://oxidized.example.lan:8888")
    assert "were not read yet" in _panel(client, "nodes")


def test_says_why_it_cannot_be_read(
    client: TestClient, web: FakeOxidized, server: tuple[FakeOxidized, int]
) -> None:
    _set(client, url=f"http://127.0.0.1:{server[1]}/else")
    said = _run(client, "list").message
    assert "Oxidized answered 404" in said and "it ends with that: /prefix" in said
    _set(client, url="http://127.0.0.1:1")
    assert "Is oxidized-web on" in _run(client, "list").message
    assert "Is oxidized-web on" in _panel(client, "overview")
    for url in ("file:///etc/passwd", "oxidized:8888", "http://me:hunter2@x", "http://x:y", "x"):
        _set(client, url=url)
        said = _run(client, "list").message
        assert "address of the API" in said and "hunter2" not in said
    _set(client, url="")
    assert "Enter the address" in _panel(client, "nodes")
    assert not _press(client, "nodes", "list")["ok"]


@needs_shell
def test_the_docker_host_can_fail(client: TestClient, shell: Shell, tmp_path: Path) -> None:
    shell.found = "@@containers\n@@configs\n@@end\n"
    assert _run(client, "list").ok
    assert "found no configuration" in _panel(client, "overview")
    assert "Add a node" not in _panel(client, "nodes")
    _set(client, config=f"{_root(tmp_path)}/.config/oxidized/config")
    assert _run(client, "list").ok
    assert "Add a node" in _panel(client, "nodes")

    async def refuse(_: Any) -> Any:
        raise ConnectionError("No route to it")

    _plugin(client).ctx.transports.open = refuse  # type: ignore[method-assign]
    assert _run(client, "list").ok  # the API still answers
    assert "No route to it" in _panel(client, "overview")
    _set(client, docker_host="gone")
    assert _run(client, "list").ok
    assert "no longer exists" in _panel(client, "overview")


@needs_shell
def test_a_configuration_in_an_unusual_volume(
    client: TestClient, shell: Shell, tmp_path: Path
) -> None:
    """The path in the settings is that of the host: the volume says how the container calls it."""
    folder = f"{_root(tmp_path)}/.config/oxidized"
    other = json.dumps([{"Source": "/srv/other", "Destination": "/home/oxidized/.config/oxidized"}])
    mine = json.dumps([{"Source": folder, "Destination": "/data"}])
    shell.found = f"@@containers\n{other}\n{mine}\n@@configs\n@@end\n"
    config = tmp_path / ".config/oxidized/config"
    text = config.read_text().replace("~/.config/oxidized/router.db", "/data/router.db")
    config.write_text(text, newline="\n")
    _set(client, config=f"{folder}/config")
    assert _run(client, "list").ok
    state = _plugin(client)._state()
    assert state and state.source.editable and state.source.file == f"{folder}/router.db"


def test_refreshes_by_itself_once_it_has_an_address(
    client: TestClient, web: FakeOxidized, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    started = []

    async def start(plugin_id: str, action: str, hosts: Any, trigger: str = "") -> None:
        started.append((plugin_id, action, list(hosts)))

    monkeypatch.setattr(runtime.jobs, "start_action", start)
    call = client.portal.call  # type: ignore[union-attr]
    call(runtime.plugin_refresh.with_hosts, {})
    assert started == [("oxidized", "list", [])]
    _set(client, url="")
    call(runtime.plugin_refresh.with_hosts, {})
    assert len(started) == 1


def test_settings_page(client: TestClient) -> None:
    page = client.get("/plugins/oxidized/settings").text
    assert 'name="refresh"' in page and 'name="tag"' not in page
    assert '<option value="t1">t1.example.lan</option>' in page
    data = {"csrf": csrf_from(client, "/hosts"), "options": "1", "refresh": "0 3 * * *"}
    data |= {"option-url": "http://ox.example.lan:8888", "option-docker_host": "t1"}
    assert "Saved" in client.post("/plugins/oxidized/settings", data=data).text
    page = client.get("/plugins/oxidized/settings").text
    assert '<option value="t1" selected>' in page and 'value="0 3 * * *"' in page
    host = _plugin(client).ctx.host_setting("docker_host")
    assert host and host.id == "t1"
    with pytest.raises(ValueError, match="names a host"):
        _plugin(client).ctx.host_setting("url")


# ------------------------------------------------------------------ the list of nodes
@needs_shell
def test_changes_the_list(
    client: TestClient, shell: Shell, server: tuple[FakeOxidized, int]
) -> None:
    file = server[0].file
    assert _run(client, "list").ok
    page = _drawer(client, "add")
    assert "In use: ios, junos" in page and "router.db" in page

    new = {"c0": "sw9", "c1": "192.0.2.19", "c2": "ios", "c3": "office", "c4": "me"}
    secret = 'it\'s $HOME \\n & "x" 100%'
    result = _press(client, "add", "add", "drawers", **new, c5=secret, c6="")
    assert result["ok"] and result["href"] is None, result
    assert file.read_bytes().decode() == (ROUTER_DB + f"\nsw9:192.0.2.19:ios:office:me:{secret}:\n")
    assert Path(f"{file}.majakka.bak").read_bytes().decode() == ROUTER_DB
    state = _plugin(client)._state()
    assert state and state.node("office/sw9") and "it's" not in state.model_dump_json()

    # Only what was changed changes, and the end of the line stays as it was.
    page = _drawer(client, "node", node="office/sw1")
    row = state.row_of("office/sw1")
    assert row and "It is set. Leave this empty" in page and "hunter" not in page
    about = {"node": "office/sw1", "was": row.mark}
    same = {"c0": "sw1", "c1": "192.0.2.21", "c2": "ios", "c3": "office", "c4": "admin"}
    assert _press(client, "node", "change", "drawers", **about, **same, x6="true")["ok"]
    lines = file.read_bytes().decode().split("\n")
    assert lines[1] == "sw1:192.0.2.21:ios:office:admin:hunter2:\r" and lines[0] == "# the core"
    # The form is of before that.
    answer = _press(client, "node", "change", "drawers", **about, **same)
    assert not answer["ok"] and "changed meanwhile" in answer["message"]

    # A model that Oxidized does not know: it leaves out the node, and the job says so.
    assert _press(client, "add", "add", "drawers", c0="odd", c2="nonsense")["ok"]
    assert "did not load odd" in _panel(client, "overview")

    assert _press(client, "nodes", "remove", selected="rt1\nlab/sw1")["ok"]
    text = file.read_text()
    assert "rt1" not in text and "lab" not in text and "# the core" in text and "sw9" in text
    assert _press(client, "node", "remove", "drawers", node="office/sw9")["ok"]
    assert "sw9" not in file.read_text()
    assert not list(file.parent.glob("*.majakka-*"))
    log = client.get("/logs").text
    assert "hunter" not in log and "$HOME" not in log


@needs_shell
@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"c0": "sw1", "c2": "ios", "c3": "lab"}, "in the list already"),
        ({"c0": "", "c2": "ios"}, "Name: enter one"),
        ({"c0": "a", "c2": ""}, "Model: enter one"),
        ({"c0": "a:b", "c2": "ios"}, "between its fields"),
        ({"c0": "a", "c2": "ios", "c5": "one:two"}, "Password cannot have"),
        ({"c0": "a", "c2": "ios", "c5": "one\ntwo"}, "on one line"),
        ({"c0": "#a", "c2": "ios"}, "letters, numbers"),
        ({"c0": "a", "c2": "i os"}, "Model:"),
    ],
)
def test_refuses_what_the_file_cannot_have(
    client: TestClient, shell: Shell, server: tuple[FakeOxidized, int], fields: Any, why: str
) -> None:
    assert _run(client, "list").ok
    answer = _press(client, "add", "add", "drawers", **fields)
    assert not answer["ok"] and why in answer["message"]
    assert "one" not in answer["message"].replace("on one line", "").replace("enter one", "")
    assert server[0].file.read_bytes().decode() == ROUTER_DB


@needs_shell
def test_does_not_write_over_a_file_that_changed(tmp_path: Path) -> None:
    shell, file = Shell(tmp_path), tmp_path / "router.db"
    file.write_text("a;ios\nb;ios\n", newline="\n")
    columns = [source.Column(index=0, key="name"), source.Column(index=1, key="model")]
    found = source.Source(kind="csv", file=_root(file), separator=";", columns=columns)
    checksum, rows = source.parse_rows(shell.sh(source.rows_command(found)).stdout)
    assert [r.fields for r in rows] == [["a", "ios"], ["b", "ios"]]
    file.write_text("a;ios\n", newline="\n")
    done = shell.sh(source.remove_command(found, checksum, [1]))
    assert "@@changed" in done.stdout and file.read_text() == "a;ios\n"


@needs_shell
@pytest.mark.parametrize("separator", list(source.SEPARATORS))
def test_every_separator(tmp_path: Path, separator: str) -> None:
    shell, file = Shell(tmp_path), tmp_path / "router.db"
    file.write_text(separator.join(["a", "x.y", "", "p", "more"]) + "\n", newline="\n")
    columns = [source.Column(index=0, key="name"), source.Column(index=2, key="group")]
    columns.append(source.Column(index=3, key="password"))
    found = source.Source(kind="csv", file=_root(file), separator=separator, columns=columns)
    checksum, (row,) = source.parse_rows(shell.sh(source.rows_command(found)).stdout)
    assert row.fields == ["a", "***", "", "***", "***"]
    done = shell.sh(source.change_command(found, checksum, 1, {columns[1]: "lab"}))
    assert "@@written" in done.stdout, done.stderr
    assert file.read_text() == separator.join(["a", "x.y", "lab", "p", "more"]) + "\n"


# ------------------------------------------------------------------ where it is
def test_finds_a_container() -> None:
    mounts = [{"Source": "/srv/ox", "Destination": "/home/oxidized/.config/oxidized"}]
    text = f"@@containers\n[]\n{json.dumps(mounts)}\n@@configs\n@@end\n"
    (box, _), configs = source.parse_found(text)
    assert configs == [] and box.on_host(source.IN_CONTAINER[0]) == "/srv/ox/config"
    assert box.inside("/srv/ox/config") == source.IN_CONTAINER[0]
    assert box.inside("/srv/oxen/config") == ""
    config = source.parse_config(CONFIG, source.IN_CONTAINER[0], box)
    assert config.source.file == "/srv/ox/router.db" and config.source.editable
    elsewhere = CONFIG.replace("~/.config/oxidized/router.db", "/var/router.db")
    other = source.parse_config(elsewhere, source.IN_CONTAINER[0], box).source
    assert not other.editable and "only in the container" in other.problem


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (("default: csv", "default: http"), "another system, over HTTP"),
        (("gpg: false", "gpg: true"), "GPG"),
        (("/:/", r"/\s+/"), "delimiter"),
        (("name: 0", "hostname: 0"), "no name"),
        (("name: 0", "name: 1"), "no name"),
    ],
)
def test_lists_that_cannot_be_changed(change: tuple[str, str], problem: str) -> None:
    config = source.parse_config(CONFIG.replace(*change), "/etc/oxidized/config", None)
    assert not config.source.editable and problem in config.source.problem


def test_a_configuration_that_is_none() -> None:
    assert source.parse_config("interval: 0\n", "/etc/oxidized/config", None).interval == 0
    for text in ("a: [", "text"):
        with pytest.raises(SourceError):
            source.parse_config(text, "/x", None)


def test_the_address() -> None:
    at = api.parse_url("https://[2001:db8::1]:8443/ox/")
    assert (at.host, at.port, at.prefix, at.tls) == ("2001:db8::1", 8443, "/ox", True)
    assert api.parse_url(" http://ox.example.lan ").port == 80


@needs_shell
def test_the_configuration_is_read_without_secrets(tmp_path: Path) -> None:
    shell, file = Shell(tmp_path), tmp_path / "config"
    http = (
        "source:\n  default: http\n  http:\n    url: https://me:hunter2@nms.example.lan/api\n"
        "    pass: hunter2\n    headers:\n      X-Auth-Token: 'hunter2'\n"
        "    map:\n      name: hostname\n      password: 5\n"
    )
    for text in (CONFIG, http):
        file.write_text(text, newline="\n")
        done = shell.sh(source.config_command(_root(file)))
        assert done.returncode == 0 and "hunter2" not in done.stdout, done.stdout
        assert "password: 5" in done.stdout
        source.parse_config(done.stdout, "/etc/oxidized/config", None)
    assert shell.sh(source.config_command(_root(file) + "x")).returncode == 4


# ------------------------------------------------------------------ what it makes of it
def test_times_of_ruby() -> None:
    noon = datetime(2026, 12, 27, 12, tzinfo=UTC)
    for text in (
        "2026-12-27 12:00:00 UTC",
        "2026-12-27 14:00:00 +0200",
        "2026-12-27T12:00:00.123Z",
    ):
        assert api.a_time(text) == noon
    for value in ("never", "unknown", None, 5, "2026-13-41 12:00:00 UTC"):
        assert api.a_time(value) is None


def test_status_of_a_node() -> None:
    now = datetime.now(UTC)
    late = Node(name="a", status="success", last_success=now - timedelta(hours=5))
    state = State(settings=[], read_at=now, interval=3600, nodes=[late])
    assert state.health(late) == "late"
    state.interval = 0  # nothing runs on a schedule
    assert state.health(late) == "ok"
    assert state.health(Node(name="a", status="timelimit")) == "failed"
    assert parse_nodes([{"name": "a", "full_name": "x/y/a"}, "odd", {}])[0].group == "x/y"
    with pytest.raises(ValueError, match="not the API"):
        parse_nodes({"error": 1})


def test_a_group_with_another_name_in_oxidized() -> None:
    found = source.parse_config(CONFIG, "/etc/oxidized/config", None).source
    rows = [Row(line=1, fields=["a", "", "ios", "alias"])]
    nodes = [Node(name="a", group="real")]
    state = State(settings=[], read_at=datetime.now(UTC), source=found, rows=rows, nodes=nodes)
    assert state.row_of("real/a") == rows[0] and state.not_loaded() == []


def test_nodes_that_are_hosts(client: TestClient, web: FakeOxidized) -> None:
    """It counts as a backup of the host, although no host uses the plugin."""
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    call = client.portal.call  # type: ignore[union-attr]
    more: dict[str, Any] = {"os_type": "linux", "ping": False, "credentials_later": True}
    spec = HostSpec(name="Core switch", address="192.0.2.11", **more)
    core = call(runtime.inventory.create, spec)
    assert _run(client, "list").ok
    assert "/hosts/named/Core%20switch" in _panel(client, "nodes")
    r = client.get("/hosts/named/Core%20switch", follow_redirects=False)
    assert r.headers["location"] == f"/hosts/{core.id}/details"
    assert client.get("/hosts/named/x", follow_redirects=False).headers["location"] == "/hosts"
    call(runtime.host_data.look)
    assert runtime.host_data.values(runtime.inventory.get(core.id)) == {"backups": 1}
    assert "backups" in runtime.host_data.in_use([])
    assert call(runtime.impact.places_of, core) == []
    call(runtime.host_data.forget, "t1")
    assert runtime.host_data.values(runtime.inventory.get(core.id)) == {"backups": 1}
