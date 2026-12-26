"""The restic plugin: its scripts with a shell, what it makes of their output, and its pages and
jobs with a host that answers as one with restic does."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import ActionSpec, PluginManifest
from majakka.core.transport.base import CommandResult
from majakka.plugins.restic import ResticPlugin, pages, state
from majakka.plugins.restic.state import HostSettings, Runs, check_settings, parse, parse_snapshots

NOW = datetime(2025, 12, 26, 12, tzinfo=UTC)
ENV = "/etc/restic/env"
OURS, OTHERS = "a" * 64, "b" * 64
READ = f"""@@hostname
web
@@version
restic 0.18.0 compiled with go1.24.1 on linux/amd64
@@unit restic-backup.service
Result=success
ExecMainStatus=0
ExecMainExitTimestamp=Sat 2025-12-26 02:03:00 UTC
ActiveState=inactive
EnvironmentFiles={ENV} (ignore_errors=no)
Last_ok=1766714580.123456
Last_failed=1766628180.5
@@timer restic-backup.service restic-backup.timer
ActiveState=active
NextElapseUSecRealtime=Sun 2025-12-27 02:00:00 UTC
TimersCalendar={{ OnCalendar=*-*-* 02:00:00 ; next_elapse=Sun 2025-12-27 02:00:00 UTC }}
@@cron
/etc/cron.d/restic\t0 4 * * 0
@@end
"""


def _snap(id_: str, host: str, time: str) -> dict[str, Any]:
    summary = {"total_bytes_processed": 5_400_000_000, "data_added": 12}
    return {"id": id_, "time": time, "hostname": host, "paths": ["/etc"], "summary": summary}


SNAPSHOTS = json.dumps(
    [
        _snap(OURS, "web", "2025-12-26T04:02:59.123456789+02:00"),
        _snap(OTHERS, "db", "2025-12-26T05:00:00Z"),
    ]
)


# ------------------------------------------------------------------ the plugin API
def test_what_an_action_that_backs_up_needs() -> None:
    about: dict[str, Any] = {
        "id": "x_y", "short_name": "x", "long_name": "X", "version": "1", "author": "A",
        "icon": "<path d='M1 1h1'/>", "uses_hosts": True,
    }  # fmt: skip
    action = ActionSpec(short_name="go", name="Go", uses_hosts=True, workflow=True, backs_up=True)
    with pytest.raises(ValueError, match="need the capability backup"):
        PluginManifest(**about, actions=[action], capabilities=["storage"])
    PluginManifest(**about, actions=[action], capabilities=["backup"])
    for wrong in ({"uses_hosts": False}, {"workflow": False}):
        flags = {"uses_hosts": True, "workflow": True, **wrong}
        with pytest.raises(ValueError, match="backs_up"):
            ActionSpec(short_name="go", name="Go", backs_up=True, **flags)
    needs = [{"name": "folder", "label": "Folder", "required": True}]
    with pytest.raises(ValueError, match="backs_up"):
        ActionSpec(**action.model_dump() | {"inputs": needs})


# ------------------------------------------------------------------ parsing
def test_what_a_host_says() -> None:
    found = parse(READ, "192.0.2.1", NOW)
    (unit,) = found.units
    assert (found.hostname, found.version, unit.env_file) == ("web", "0.18.0", ENV)
    assert unit.ok_at and unit.failed_at and unit.ok_at > unit.failed_at
    timer, cron = found.schedules
    assert (timer.when, timer.active) == ("*-*-* 02:00:00", True)
    assert found.next_at == datetime(2025, 12, 27, 2, tzinfo=UTC)
    assert (cron.source, cron.when) == ("/etc/cron.d/restic", "0 4 * * 0")
    failed = parse(READ.replace("Result=success", "Result=exit-code"), "x", NOW).units[0]
    assert failed.failed_at == datetime(2025, 12, 26, 2, 3, tzinfo=UTC)
    with pytest.raises(ValueError):
        parse(READ.replace("@@end\n", ""), "x", NOW)
    never = "@@unit restic-backup.service\nResult=success\nExecMainStatus=0\nLast_ok=\n@@end\n"
    assert parse(never, "x", NOW).units[0].ok_at is None


def test_snapshots_are_read_newest_first() -> None:
    found, total = parse_snapshots(SNAPSHOTS)
    assert [s.id for s in found] == [OTHERS, OURS] and total == 2
    assert found[1].time == datetime(2025, 12, 26, 2, 2, 59, 123456, tzinfo=UTC)
    assert parse_snapshots("null") == ([], 0) and parse_snapshots("[]") == ([], 0)
    assert parse_snapshots('[{"id": 1}, "x"]') == ([], 0)
    for wrong in ("", "Fatal: no", "{}"):
        with pytest.raises(ValueError):
            parse_snapshots(wrong)
    assert pages.size(5_400_000_000) == "5 GB" and pages.size(12) == "12 B"
    assert pages.size(0) == "0 B" and pages.size(None) == ""


def test_how_the_backups_are_doing() -> None:
    found = parse(READ, "x", NOW)
    assert pages.status(found, Runs())[0] is HealthStatus.OK
    assert pages.status(found, Runs(failed_at=NOW))[0] is HealthStatus.CRITICAL
    later = Runs(failed_at=NOW, ok_at=NOW + timedelta(hours=1))
    assert pages.status(found, later)[0] is HealthStatus.OK
    assert pages.status(None, Runs())[0] is HealthStatus.UNKNOWN
    found.schedules[0].active = False
    assert pages.status(found, Runs())[0] is HealthStatus.OK  # crontab is left
    found.schedules.pop()
    assert pages.status(found, Runs())[0] is HealthStatus.WARNING


@pytest.mark.parametrize(
    "bad",
    [
        {"env_file": "etc/env"},
        {"env_file": "/etc/../tmp/env"},
        {"how": "nope"},
        {"how": "service", "unit": "a b"},
        {"how": "service", "unit": "--now.service"},
        {"how": "paths", "env_file": ENV},
        {"how": "paths", "paths": "/etc"},  # no repository
        {"how": "paths", "env_file": ENV, "paths": "/"},
        {"how": "paths", "env_file": ENV, "paths": "/etc, home"},
    ],
)
def test_settings_that_are_refused(bad: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        check_settings(bad)


def test_settings_and_commands() -> None:
    assert check_settings({"how": "service", "unit": "nightly"}).unit == "nightly.service"
    chosen = check_settings(
        {"env_file": ENV, "how": "paths", "paths": "/etc, /srv/it's", "excludes": "*.tmp"}
    )
    command = state.backup_command(chosen)
    assert command.endswith("""backup --tag majakka --exclude='*.tmp' -- /etc '/srv/it'"'"'s'""")
    assert state.forget_command(ENV, [OURS], True).endswith(f"forget --prune -- {OURS}")
    assert state.clean("open rest:https://me:pw@nas.example.lan/") == (
        "open rest:https://***@nas.example.lan/"
    )
    for wrong in ("", "latest", "--prune", OURS + " x"):
        with pytest.raises(ValueError):
            state.snapshot_ids(wrong)
    with pytest.raises(ValueError, match="no more than"):
        state.snapshot_ids(",".join(f"{i:064x}" for i in range(state.MAX_FORGET + 1)))


# ------------------------------------------------------------------ the real scripts
needs_shell = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a shell")


def _sh(command: str, tmp_path: Path, stubs: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run it with everything below tmp_path in place of /, and stubs for the programs."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name, body in stubs.items():
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n", newline="\n")
        (bin_ / name).chmod(0o755)
    root = tmp_path.as_posix()
    for folder in ("etc", "run/systemd", "var/spool", "usr/local/lib", "usr/lib", "lib/systemd"):
        command = command.replace(f" /{folder}", f" {root}/{folder}")
        command = command.replace(f"f=/{folder}", f"f={root}/{folder}")
    env = os.environ | {"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run(
        ["sh", "-c", command], env=env, capture_output=True, text=True, timeout=60
    )


@needs_shell
def test_the_script_finds_backups_and_shows_no_secrets(tmp_path: Path) -> None:
    files = {
        "etc/systemd/system/restic-backup.service": "[Service]\nExecStart=/opt/run.sh\n",
        "etc/systemd/system/nas.service": "[Service]\nExecStart=restic -r x:hunter2 backup /etc\n",
        "etc/systemd/system/restic-prune.service": "[Service]\nExecStart=restic forget --prune\n",
        "etc/systemd/system/restic-backup@.service": "[Service]\nExecStart=restic backup %i\n",
        "etc/systemd/system/other.service": "# restic backup\n[Service]\nExecStart=/bin/true\n",
        "etc/crontab": "RESTIC_PASSWORD=hunter2\n# 0 1 * * * root restic backup /\n"
        "0 2 * * * root RESTIC_PASSWORD=hunter2 restic backup /etc\n"
        "0 3 * * * root restic forget --prune\n@daily root /opt/restic.sh\n",
    }
    for name, text in files.items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, newline="\n")
    systemctl = (
        'for u; do :; done; case "$*" in *TriggeredBy*) echo "${u%.service}.timer";; '
        "*.timer) echo ActiveState=active; "
        'echo "TimersMonotonic={ OnUnitActiveUSec=1d ; next_elapse=1h }";; '
        "*) echo Result=success; echo ExecMainStatus=0; "
        "echo 'ExecMainExitTimestamp=Sat 2025-12-26 02:03:00 UTC';; esac"
    )
    journalctl = f'case "$*" in *{state._FAILED}*) echo "1766628180.5 web systemd[1]: x";; esac'
    done = _sh(
        state.READ_COMMAND,
        tmp_path,
        {"systemctl": systemctl, "journalctl": journalctl, "restic": "echo restic 0.18.0 x"},
    )
    assert "hunter2" not in done.stdout + done.stderr
    found = parse(done.stdout, "x", NOW)
    assert found.version == "0.18.0" and found.hostname
    assert {u.name for u in found.units} == {"restic-backup.service", "nas.service"}
    assert all(u.ok_at and u.failed_at for u in found.units)
    timers = {s.source: s for s in found.schedules if s.unit}
    assert set(timers) == {"restic-backup.timer", "nas.timer"}
    assert timers["nas.timer"].when == "OnUnitActive 1d"
    assert [s.when for s in found.schedules if not s.unit] == ["0 2 * * *", "@daily"]


@needs_shell
def test_restic_gets_its_variables_from_a_safe_file_only(tmp_path: Path) -> None:
    stubs = {"restic": 'echo "$RESTIC_REPOSITORY $*"'}
    command = state.snapshots_command(ENV)
    # In a test the file cannot belong to root.
    allowed = command.replace("-user 0 ", "")
    missing = _sh(command, tmp_path, stubs)
    assert missing.returncode == state.NOT_SET_UP and "There is no file" in missing.stderr
    file = tmp_path / "etc/restic/env"
    file.parent.mkdir(parents=True)
    file.write_text("RESTIC_REPOSITORY=/srv/repo\n", newline="\n")
    file.chmod(0o600)
    done = _sh(allowed, tmp_path, stubs)
    assert done.stdout == "/srv/repo snapshots --json --no-lock\n", done.stderr
    if hasattr(os, "getuid") and os.getuid() == 0:
        return
    refused = _sh(command, tmp_path, stubs)
    assert refused.returncode == state.NOT_SET_UP and "belong to root" in refused.stderr
    # What the shell says about a file that is not a script could be part of a password.
    file.write_text("RESTIC_PASSWORD=my hunter2\n", newline="\n")
    done = _sh(allowed, tmp_path, stubs)
    assert "hunter2" not in done.stdout + done.stderr


@needs_shell
def test_a_service_that_fails_is_reported(tmp_path: Path) -> None:
    stubs = {"systemctl": '[ "$1 $2" = "start --wait" ]; exit 1', "journalctl": "echo no space"}
    done = _sh(state.service_command("restic-backup.service"), tmp_path, stubs)
    assert (done.returncode, done.stdout) == (1, "no space\n")


# ------------------------------------------------------------------ pages and jobs
class FakeHost:
    def __init__(self) -> None:
        self.ran: list[str] = []
        self.read = READ
        self.backup = CommandResult(0, "snapshot saved\n", "")
        self.snapshots = CommandResult(0, SNAPSHOTS, "")

    async def __aenter__(self) -> FakeHost:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        assert sudo
        if "echo @@hostname" in command:
            return CommandResult(0, self.read, "")
        self.ran.append(command)
        if "snapshots --json" in command:
            return self.snapshots
        if "systemctl start" in command or "restic backup" in command:
            return self.backup
        return CommandResult(0, "", "")


def _plugin(client: TestClient) -> ResticPlugin:
    plugin = client.app.state.runtime.plugins.get("restic")  # type: ignore[attr-defined]
    assert isinstance(plugin, ResticPlugin)
    return plugin


def _t1(client: TestClient) -> Host:
    return _plugin(client).ctx.hosts()[0]


def _run(client: TestClient, action: str, **inputs: Any) -> Any:
    run = _plugin(client).run_action
    return client.portal.call(run, action, _t1(client), inputs)  # type: ignore[union-attr]


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/restic/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _press(client: TestClient, panel: str, action: str, **params: str) -> dict[str, Any]:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    r = client.post(f"/dashboard/panels/restic/{panel}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]

    async def settle() -> None:
        for task in list(engine._tasks):
            await task

    client.portal.call(settle)  # type: ignore[union-attr]
    return r.json()  # type: ignore[no-any-return]


@pytest.fixture
def host(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> FakeHost:
    fake = FakeHost()

    async def open_(_: Any) -> FakeHost:
        return fake

    monkeypatch.setattr(_plugin(client).ctx.transports, "open", open_)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    client.portal.call(runtime.host_use.save_tag, "restic", "apt")  # type: ignore[union-attr]
    return fake


def test_the_pages(client: TestClient, host: FakeHost) -> None:
    assert "Not read yet" in _panel(client, "hosts")
    assert "was not read yet" in _panel(client, "snapshots", host="t1")
    result = _run(client, "list")
    assert result.ok and result.message == "2 active schedules, 1 snapshots of this host."
    page = _panel(client, "hosts")
    assert "The last backup worked" in page and "*-*-* 02:00:00, 0 4 * * 0" in page
    assert "restic-backup.timer" in _panel(client, "schedule", host="t1")
    # What was found on the host is used until something else is saved.
    assert ENV in _panel(client, "setup", host="t1")
    page = _panel(client, "snapshots", host="t1")
    assert OURS in page and OTHERS not in page and "Also 1 of other hosts" in page
    assert OTHERS in _panel(client, "snapshots", host="t1", others="true")
    assert client.get("/plugins/restic/hosts/t1").status_code == 200


def test_hosts_show_whether_they_have_backups(client: TestClient, host: FakeHost) -> None:
    def data() -> dict[str, int]:
        return _t1(client).facts.get("data", {})

    assert ">Backups<" not in client.get("/hosts").text  # no host has any data about it
    assert _run(client, "list").ok
    assert data()["backups"] == 2
    assert 'title="2 scheduled backups, from Restic."' in client.get("/hosts").text
    host.read = "@@hostname\nweb\n@@version\n@@cron\n@@end\n"
    result = _run(client, "list")
    assert "restic is not installed" in result.message and data()["backups"] == 0
    page = client.get("/hosts").text
    assert 'class="count warn" href="/plugins/restic" title="0 scheduled backups' in page


def test_a_repository_that_does_not_answer_keeps_what_was_known(
    client: TestClient, host: FakeHost
) -> None:
    assert _run(client, "list").ok
    host.snapshots = CommandResult(12, "", "x\nFatal: rest:https://me:hunter2@nas/: refused\n")
    result = _run(client, "list")
    assert "Cannot read the repository" in result.message and "hunter2" not in result.message
    page = _panel(client, "snapshots", host="t1")
    assert OURS in page and "from before" in page
    assert _t1(client).facts["data"]["backups"] == 2


def test_a_backup_starts_the_service_or_restic(client: TestClient, host: FakeHost) -> None:
    refused = _press(client, "hosts", "backup", host="t1")
    assert not refused["ok"] and "how to make a backup" in refused["toast"]["message"]
    assert not _run(client, "backup").ok
    assert _run(client, "list").ok
    assert _press(client, "hosts", "backup", host="t1")["ok"]
    assert any("systemctl start --wait" in c for c in host.ran)
    runs = _plugin(client)._runs["t1"]
    assert runs.ok_at and not runs.failed_at

    form = {"host": "t1", "env_file": ENV, "how": "paths", "excludes": ""}
    assert not _press(client, "setup", "setup", **form, paths="etc")["ok"]
    assert _press(client, "setup", "setup", **form, paths="/etc, /srv")["ok"]
    assert _plugin(client)._settings["t1"] == HostSettings(
        env_file=ENV, how="paths", paths=["/etc", "/srv"]
    )
    host.backup = CommandResult(3, "", "Warning: at least one source file could not be read\n")
    result = _run(client, "backup")
    assert not result.ok and "incomplete" in result.message
    assert "The last backup failed" in _panel(client, "hosts")
    widget = client.get("/dashboard/widgets/restic/failed", params={"page": "restic"})
    assert widget.json()["value"] == 1

    # Settings and failures are still there after a restart.
    again = ResticPlugin(_plugin(client).ctx)
    client.portal.call(again.setup)  # type: ignore[union-attr]
    assert again._settings["t1"].how == "paths" and again._runs["t1"].failed_at


def test_workflows_can_back_up(client: TestClient, host: FakeHost) -> None:
    offered = client.app.state.runtime.workflows.actions()  # type: ignore[attr-defined]
    assert [a.label for a in offered if a.spec.backs_up] == ["restic.backup"]


def test_snapshots_are_forgotten_by_their_full_id(client: TestClient, host: FakeHost) -> None:
    assert _run(client, "list").ok
    assert not _press(client, "snapshots", "forget", host="t1", selected="latest")["ok"]
    unknown = _run(client, "forget", ids="c" * 64)
    assert not unknown.ok and not any("forget" in c for c in host.ran)
    done = _press(client, "snapshots", "forget", host="t1", selected=OURS, prune="true")
    assert done["ok"], done
    assert any(c.endswith(f"restic forget --prune -- {OURS}") for c in host.ran)
