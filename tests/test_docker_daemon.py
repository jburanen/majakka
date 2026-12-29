"""Docker's own settings on a host: where the logs of containers go."""

from __future__ import annotations

import base64
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from majakka.core.transport.base import CommandResult
from majakka.plugins.docker import daemon
from test_docker import (
    FakeDocker,
    _host_drawer,
    _panel,
    _plugin,
    _press,
    _press_once,
    _settle,
    _t1,
    docker,
)

__all__ = ["docker"]  # the fixture

OLD = {"log-driver": "json-file", "log-opts": {"max-size": "10m"}, "proxies": {"p": "hunter2"}}
SYSLOG = {"logs": "syslog", "protocol": "tcp", "server": "syslog.example.lan", "port": "1514"}


def _parts(text: str | None, info: str = "json-file\tfalse\t[]", args: str = "") -> dict[str, str]:
    file = "" if text is None else base64.b64encode(text.encode()).decode()
    return {"log_driver": info, "dockerd": args, "daemon": file}


def test_the_file_keeps_everything_else_and_goes_back() -> None:
    text = json.dumps(OLD, indent=4)
    back = daemon.before(text)
    assert back == {"log-driver": "json-file", "log-opts": {"max-size": "10m"}}
    new, dropped = daemon.change(text, daemon.check(SYSLOG), back)
    data = json.loads(new)
    assert dropped == ["max-size"] and data["proxies"] == OLD["proxies"] and '\n    "' in new
    assert data["log-driver"] == "syslog" and data["log-opts"] == {
        "syslog-address": "tcp://syslog.example.lan:1514",
        "syslog-facility": "daemon",
        "syslog-format": "rfc5424",
        "tag": "{{.Name}}",
    }
    assert daemon.change(new, daemon.check(SYSLOG), back) == (new, [])
    off = daemon.check({"logs": "off"})
    assert json.loads(daemon.change(new, off, back)[0]) == OLD
    assert daemon.change(text, off, {}) == (text, [])  # not syslog: not Majakka's to change
    assert daemon.change("", off, {}) == ("", [])
    # The options of other drivers can be secrets: those are not kept.
    assert daemon.before('{"log-driver": "splunk", "log-opts": {"splunk-token": "x"}}') == {}


def test_what_a_host_says_about_its_logs() -> None:
    new, _ = daemon.change("", daemon.check(SYSLOG | {"server": "2001:db8::1"}), {})
    found = daemon.parse(_parts(new))
    assert found and (found.server, found.port, found.protocol) == ("2001:db8::1", 1514, "tcp")
    assert found.pending  # Docker still uses json-file
    found = daemon.parse(_parts(new, "syslog\ttrue\t[]"))
    assert found and not found.pending and found.live_restore
    assert daemon.parse({}) is None
    found = daemon.parse(_parts(None) | {"daemon": "-"})
    assert found and not found.known and not found.pending
    for parts, why in (
        (_parts("{not json"), "not as Docker expects"),
        (_parts(None, 'json-file\tfalse\t["name=rootless"]'), "without root"),
        (_parts(None, args="dockerd --log-driver=journald"), "--log-driver"),
        (_parts(None, args="dockerd --config-file /snap/x.json"), "another file"),
    ):
        found = daemon.parse(parts)
        assert found and why in found.blocked
    found = daemon.parse(_parts(None, args=f"/usr/bin/dockerd --config-file={daemon.PATH}"))
    assert found and not found.blocked


@pytest.mark.parametrize(
    "bad",
    [{"server": ""}, {"server": "a b"}, {"server": "x/y"}, {"port": "0"}, {"port": "x"},
     {"tag": "a\nb"}, {"facility": "nope"}, {"protocol": "unix"}],
)  # fmt: skip
def test_input_that_is_refused(bad: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        daemon.check(SYSLOG | bad)


class Host(FakeDocker):
    """With the file of Docker's settings, and a Docker that restarts, or does not."""

    text: str = json.dumps(OLD)
    starts = True

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        if command.startswith("echo @@log_driver"):
            assert sudo
            parts = _parts(self.text)
            return CommandResult(
                0, "".join(f"@@{k}\n{v}\n" for k, v in parts.items()) + "@@end\n", ""
            )
        if "mktemp /etc/docker" in command:
            assert sudo
            self.text = base64.b64decode(command.split("printf %s ")[1].split(" |")[0]).decode()
        if command.startswith("again()"):
            self.ran.append(command)
            return CommandResult(0 if self.starts else 5, "" if self.starts else "@@restored\n", "")
        return await super().run(command, timeout=timeout, sudo=sudo)


@pytest.fixture
def host(client: TestClient, docker: FakeDocker, monkeypatch: pytest.MonkeyPatch) -> Host:
    fake = Host()

    async def open_(_: Any) -> Host:
        return fake

    monkeypatch.setattr(_plugin(client).ctx.transports, "open", open_)
    return fake


def _run(client: TestClient, **inputs: Any) -> Any:
    run = _plugin(client).run_action
    return client.portal.call(run, "logging", _t1(client), inputs)  # type: ignore[union-attr]


def test_the_form_changes_the_host(client: TestClient, host: Host) -> None:
    plugin = _plugin(client)
    page = _host_drawer(client)
    for group in ("Project storage", "CVE scanning", "Syslog"):
        assert f"<summary>{group}</summary>" in page
    assert "not known yet" in page  # the state in the test has nothing about it
    assert "Read now" in _panel(client, "host_settings", host="t1")
    state = plugin._state(_t1(client))
    assert state
    state.logging = daemon.parse(_parts(host.text))
    page = _host_drawer(client)
    assert "Log driver in use: json-file" in page and "Restart Docker now" in page
    assert "hunter2" not in page and "hunter2" not in state.model_dump_json()
    refused = _press(client, "host", "host_settings", host="t1", logs="syslog", server="")
    assert not refused["ok"] and "syslog server" in refused["errors"]["server"]
    same = _press(client, "host", "host_settings", host="t1", logs="off", restart="false")
    assert same["toast"]["message"] == "Nothing was changed."
    asked = _press_once(client, "host", "host_settings", host="t1", **SYSLOG, restart="true")
    assert "restart Docker on" in asked["ask"]["text"] and "syslog" not in host.text
    done = _press(client, "host", "host_settings", host="t1", restart="false", **SYSLOG)
    assert done["ok"], done
    _settle(client)
    assert json.loads(host.text)["log-opts"]["syslog-address"] == "tcp://syslog.example.lan:1514"
    assert not any(c.startswith("again()") for c in host.ran)
    result = _run(client, logs="off")
    assert result.ok and json.loads(host.text) == OLD  # as it was before
    assert _run(client, logs="off").message == "Nothing to change."


def test_a_restart_that_fails_or_would_stop_majakka(
    client: TestClient, host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "Docker restarted" in _run(client, restart=True, **SYSLOG).message
    host.starts = False
    result = _run(client, restart=True, **(SYSLOG | {"port": 1515}))
    assert not result.ok and "old settings are back" in result.message
    monkeypatch.setattr(platform, "node", lambda: "a" * 12)  # the id of web-web-1
    before = host.text
    result = _run(client, logs="off", restart=True)
    assert not result.ok and "Majakka runs in Docker" in result.message and host.text == before


def test_what_is_not_sent_stays(client: TestClient, host: Host) -> None:
    save = {"panel": "host", "action": "host_settings", "host": "t1"}
    assert _press(client, **save, folders="/srv/stacks", skip_hidden="false")["ok"]
    _settle(client)
    done = _press(client, **save, scan="false", schedule="0 2 * * *")
    assert done["ok"] and not done["toast"].get("job")  # nothing to read again
    plugin = _plugin(client)
    now = client.portal.call(plugin._settings_of, _t1(client))  # type: ignore[union-attr]
    assert (now.folders, now.skip_hidden, now.scan) == ("/srv/stacks", False, False)


# ------------------------------------------------------------------ the real scripts
@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a shell")
def test_the_scripts_write_check_and_undo(tmp_path: Path) -> None:
    etc, bin_ = tmp_path / "etc", tmp_path / "bin"
    bin_.mkdir()
    stubs = {
        "dockerd": 'case "$1" in --help) echo "  --validate";; '
        '*) ! grep -q REFUSED "${2#--config-file=}" || { echo no such; exit 1; };; esac',
        "docker": "exit 0",
        "systemctl": f'[ "$1" != restart ] || ! grep -q BROKEN "{etc.as_posix()}/daemon.json"',
    }
    for name, body in stubs.items():
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n", newline="\n")
        (bin_ / name).chmod(0o755)
    env = os.environ | {"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}

    def run(command: str) -> tuple[int, str]:
        done = subprocess.run(
            ["sh", "-c", command.replace("/etc/docker", etc.as_posix())],
            env=env, capture_output=True, text=True, timeout=30,
        )  # fmt: skip
        return done.returncode, done.stdout

    file, backup = etc / "daemon.json", etc / "daemon.json.majakka-backup"
    assert run(daemon.write_command('{"a": "BROKEN"}\n')) == (0, "")
    assert file.read_text() == '{"a": "BROKEN"}\n' and not backup.exists()
    code, out = run(daemon.restart_command(undo=True))
    assert code == 5 and "@@restored" in out and not file.exists()  # there was none before
    assert run(daemon.write_command("{}\n"))[0] == 0
    assert run(daemon.restart_command(undo=True)) == (0, "")
    code, out = run(daemon.write_command('{"a": "REFUSED"}'))
    assert code == 3 and "@@invalid" in out and file.read_text() == "{}\n"
    assert run(daemon.write_command('{"a": "BROKEN"}'))[0] == 0
    assert run(daemon.restart_command(undo=False))[0] == 5 and "BROKEN" in file.read_text()
    assert run(daemon.restart_command(undo=True))[0] == 5 and file.read_text() == "{}\n"
    assert not list(etc.glob(".majakka-*"))
    code, out = run(f"{daemon.READ}echo @@end")
    from majakka.plugins.docker.state import sections

    assert daemon.content(sections(out)) == "{}\n"
