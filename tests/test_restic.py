"""The restic plugin: its scripts with a shell, what it makes of their output, and its pages and
jobs with a host that answers as one with restic does."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from conftest import csrf_from, drawer_get
from majakka.core.db import LayoutRecord
from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import ActionSpec, PluginManifest
from majakka.core.transport.base import CommandResult
from majakka.plugins.restic import ResticPlugin, pages, retention, state
from majakka.plugins.restic.live import Source
from majakka.plugins.restic.state import (
    HostSettings,
    Runs,
    Snapshot,
    check_line,
    check_settings,
    parse,
    parse_snapshots,
)

NOW = datetime(2025, 12, 26, 12, tzinfo=UTC)
ENV = "/etc/restic/env"
UNIT = "unit restic-backup.service"
OURS, OTHERS = "a" * 64, "b" * 64
READ = """@@hostname
web
@@version
restic 0.18.0 compiled with go1.24.1 on linux/amd64
@@unit restic-backup.service
Result=success
ExecMainStatus=0
ExecMainExitTimestamp=Sat 2025-12-26 02:03:00 UTC
ActiveState=inactive
Last_ok=1766714580.123456
Last_failed=1766628180.5
@@timer restic-backup.service restic-backup.timer
ActiveState=active
NextElapseUSecRealtime=Sun 2025-12-27 02:00:00 UTC
TimersCalendar={ OnCalendar=*-*-* 02:00:00 ; next_elapse=Sun 2025-12-27 02:00:00 UTC }
@@cron
/etc/cron.d/restic\t0 4 * * 0\t1\t1\t1\trestic backup /etc
/etc/cron.d/restic\t0 5 * * 0\t0\t2\t1\trestic forget --prune
@@env unit restic-backup.service
RESTIC_REPOSITORY
RESTIC_PASSWORD
@@env cron /etc/cron.d/restic 1
RESTIC_REPOSITORY
?RESTIC_PASSWORD
@@env login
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
        "homepage": "https://example.com",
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
    assert (found.hostname, found.version) == ("web", "0.18.0")
    assert [s.id for s in found.sources if s.usable] == [UNIT, "cron /etc/cron.d/restic 1"]
    assert found.sources[1].unknown == ["RESTIC_PASSWORD"]
    assert unit.ok_at and unit.failed_at and unit.ok_at > unit.failed_at
    timer, cron, prune = found.schedules
    assert (cron.command, prune.backs_up, len(found.active)) == ("restic backup /etc", False, 2)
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
    del found.schedules[1]  # what only removes snapshots does not count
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
        {"source": "file"},
        {"source": "unit x.service; reboot"},
        {"source": "cron /etc/crontab 0"},
        {"source": "cron /etc/cron tab 1"},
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
    assert check_settings({"env_file": ENV, "source": "login"}).env == "login"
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


def _root(tmp_path: Path) -> str:
    """As the shell writes it, also on Windows: /c/Users in place of C:/Users."""
    drive = tmp_path.drive.rstrip(":").lower()
    return (f"/{drive}" if drive else "") + tmp_path.as_posix()[len(tmp_path.drive) :]


def _sh(command: str, tmp_path: Path, stubs: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run it with everything below tmp_path in place of /, and stubs for the programs."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for name, body in stubs.items():
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n", newline="\n")
        (bin_ / name).chmod(0o755)
    root = _root(tmp_path)
    for folder in ("etc", "run/systemd", "var/spool", "usr/local/lib", "usr/lib", "lib/systemd"):
        command = command.replace(f" /{folder}", f" {root}/{folder}")
        command = command.replace(f"f=/{folder}", f"f={root}/{folder}")
    # In a file: Windows would change the quotes in an argument this long.
    script = tmp_path / "script"
    script.write_text(command, encoding="utf-8", newline="\n")
    env = os.environ | {"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True, timeout=60)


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
    assert set(timers) == {"restic-backup.timer", "nas.timer", "restic-prune.timer"}
    assert not timers["restic-prune.timer"].backs_up
    assert timers["nas.timer"].when == "OnUnitActive 1d"
    assert [(s.when, s.command, s.backs_up) for s in found.schedules if not s.unit] == [
        ("0 2 * * *", "RESTIC_PASSWORD=*** restic backup /etc", True),
        ("0 3 * * *", "restic forget --prune", False),
        ("@daily", "/opt/restic.sh", True),
    ]


LIVE = {
    # Variables of the crontab, and options of the command, which win.
    "etc/crontab": """RESTIC_PASSWORD = "it's hunter2"
0 1 * * * root restic forget --prune
0 2 * * * root RESTIC_COMPRESSION=max restic -r /srv/one backup /etc >/dev/null 2>&1
@daily root . @/etc/restic/env && restic backup /srv | logger
@daily root @/etc/restic/backup.sh
""",
    "etc/restic/env": "# mine\nexport RESTIC_REPOSITORY='/srv/$two' "
    "RESTIC_PASSWORD=$(cat @/etc/restic/pw)\nPATH=/evil\n",
    "etc/restic/pw": 'a\\b"c $d\n',
    "etc/restic/backup.sh": """#!/bin/bash
set -euo pipefail
touch @/etc/ran  # nothing may run
BASE=/srv/three  # restic backup
if ! mountpoint -q /mnt; then export RESTIC_REPOSITORY="${BASE}/r"; fi
export RESTIC_PASSWORD="$(vault read pw)"
restic unlock || true
restic \\
  --password-file=~/pw backup /etc
export RESTIC_REPOSITORY=/srv/after
""",
    "etc/environment": 'RESTIC_REPOSITORY="/srv/pam repo"\nLANG=C\n',
}


def _live(tmp_path: Path, command: str, **stubs: str) -> str:
    for name, text in LIVE.items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text.replace("@/etc", f"{_root(tmp_path)}/etc"), newline="\n")
        file.chmod(0o644)
    # In a test the files cannot belong to root.
    done = _sh(command.replace("-user 0 ", ""), tmp_path, stubs)
    assert not (tmp_path / "etc/ran").exists()
    return done.stdout + done.stderr


SHOW = 'printf "%s|" "$RESTIC_REPOSITORY" "$RESTIC_PASSWORD" "$RESTIC_PASSWORD_FILE" "$1"'


@needs_shell
def test_restic_gets_the_variables_that_are_live_on_the_host(tmp_path: Path) -> None:
    def run(source: str, **stubs: str) -> list[str]:
        command = state.snapshots_command(source)
        return _live(tmp_path, command, restic=SHOW, **stubs).split("|")[:4]

    assert run("cron /etc/crontab 1") == ["/srv/one", "it's hunter2", "", "snapshots"]
    assert run("cron /etc/crontab 2") == ["/srv/$two", 'a\\b"c $d', "", "snapshots"]
    repository, password, file, _ = run("cron /etc/crontab 3")
    # A command is not run: what the crontab says is not what the script would use either.
    assert (repository, password) == ("/srv/three/r", "") and file.endswith("/pw")
    assert run("script /etc/restic/backup.sh")[0] == "/srv/three/r"
    assert run("login")[0] == "/srv/pam repo"
    assert "variables are gone from: /etc/crontab, restic line 9" in run("cron /etc/crontab 9")[0]
    systemctl = (
        'case "$*" in *"Environment "*) '
        "echo 'RESTIC_PASSWORD=a$b \"RESTIC_REPOSITORY=/srv/x y\"';; "
        f'*EnvironmentFiles*) echo "{_root(tmp_path)}/etc/environment (ignore_errors=no)";; '
        '*cat*) printf "%s\\n" "ExecStart=/bin/old" "ExecStart=" '
        '"ExecStart=-/usr/bin/restic backup \\\\" "  -p /root/pw /etc";; esac'
    )
    assert run(UNIT, systemctl=systemctl) == ["/srv/pam repo", "a$b", "/root/pw", "snapshots"]


@needs_shell
def test_majakka_learns_names_and_where_the_backups_go(tmp_path: Path) -> None:
    said = _live(tmp_path, state.READ_COMMAND, restic="echo restic 0.18.0 x", systemctl=":")
    assert "hunter2" not in said
    assert "a\\b" not in said
    found = {s.id.replace(_root(tmp_path), ""): s for s in parse(said, "x", NOW).sources}
    assert found["cron /etc/crontab 1"].names == [
        "RESTIC_COMPRESSION",
        "RESTIC_PASSWORD",
        "RESTIC_REPOSITORY",
    ]
    assert found["cron /etc/crontab 3"].unknown == ["RESTIC_PASSWORD"]
    assert found["login"].names == ["RESTIC_REPOSITORY"]
    assert found["login"].repository == "/srv/pam repo"
    assert found["cron /etc/crontab 3"].repository == "/srv/three/r"


@needs_shell
@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="needs another user")
def test_files_that_others_can_change_are_not_used(tmp_path: Path) -> None:
    _live(tmp_path, ":")
    done = _sh(state.snapshots_command("cron /etc/crontab 1"), tmp_path, {"restic": SHOW})
    assert done.returncode == state.NOT_SET_UP and not done.stdout


@needs_shell
@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("restic -r sftp:me@nas:/r -p /root/pw backup /etc", None),
        ("cd /opt && ./restic.sh >> /var/log/x.log 2>&1", None),
        ("RESTIC_PASSWORD_FILE=/root/pw restic backup --tag $(date +%F) /", None),
        ("RESTIC_PASSWORD='my hunter2' restic backup", "RESTIC_PASSWORD=*** restic backup"),
        ('env "AWS_X=my hunter2" restic backup', "env AWS_X=*** restic backup"),
        ("restic -r rest:https://me:hun/ter2@nas/", "restic -r rest:https://***@nas/"),
        ("echo hunter2 | restic backup", "echo *** | restic backup"),
        ("restic backup <<< hunter2", "restic backup <<< ***"),
        ("restic --password-command 'echo hunter2' backup", "restic --password-command *** backup"),
        ("restic --password-command='echo hunter2' backup", "restic --password-command=*** backup"),
        ("sh -c 'RESTIC_PASSWORD=hunter2 restic'", "sh -c 'RESTIC_PASSWORD=*** restic'"),
        ("mysqldump -phunter2 db; restic backup", "mysqldump -p*** db; restic backup"),
        ("fetch -u me:hunter2 http://x?t=hunter2; restic", "fetch -u *** http://x?***; restic"),
        ("sudo -u backup restic backup", None),
        ("restic backup --tag \"$(echo hunter2)\" /", 'restic backup --tag "***" /'),
    ],
)  # fmt: skip
def test_commands_are_shown_without_secrets(tmp_path: Path, line: str, shown: str | None) -> None:
    file = tmp_path / "etc/crontab"
    file.parent.mkdir()
    file.write_text(f"0 2 * * * root {line}\n", newline="\n")
    done = _sh(state.READ_COMMAND, tmp_path, {"systemctl": ":", "restic": ":"})
    assert "hunter2" not in done.stdout + done.stderr and "hun/ter2" not in done.stdout
    (found,) = parse(done.stdout, "x", NOW).schedules
    assert found.command == (shown or line)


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
        self.only = ""  # what a command needs to have to reach the repository
        self.read = READ
        self.backup = CommandResult(0, "snapshot saved\n", "")
        self.snapshots = CommandResult(0, SNAPSHOTS, "")

    async def __aenter__(self) -> FakeHost:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        assert sudo or command.startswith('exec </dev/null; "${SHELL')
        if "echo @@hostname" in command:
            return CommandResult(0, self.read, "")
        self.ran.append(command)
        if "--mode raw-data" in command:
            assert " --host=" in command
            size = 700_000_000 if "--path=" in command else 900_000_000
            return CommandResult(0, json.dumps({"total_size": size}), "")
        if "stats --json" in command:
            return CommandResult(0, '{"total_size": 3200000000, "total_file_count": 9}', "")
        if "snapshots --json" in command:
            if self.only and self.only not in command:
                return CommandResult(1, "", "Fatal: Please specify repository location")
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


ASKS = ("Save to confirm.", "Where are the variables of restic?")  # what Setup may end with


def _drawer(client: TestClient, drawer: str, status: int = 200, **view: str) -> str:
    r = drawer_get(client, f"/drawers/restic/{drawer}?{urlencode(view)}")
    assert r.status_code == status, r.text
    return r.text


def _press(client: TestClient, panel: str, action: str, **params: str) -> dict[str, Any]:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    at = "drawers" if panel in ("line", "setup") else "dashboard/panels"
    r = client.post(f"/{at}/restic/{panel}/actions/{action}", data=data)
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
    assert "The last backup worked" in page and "Backups at *-*-* 02:00:00 and at 0 4 * * 0" in page
    assert "restic-backup.timer" in _panel(client, "schedule", host="t1")
    page = _panel(client, "schedule", host="t1")
    assert "restic backup /etc" in page and ">Status<" in page and "The last run worked" in page
    assert "How its last run went is not known" in page and "The last backup worked" not in page
    assert "cannot tell which folders" in _panel(client, "retention", host="t1")
    # What was found on the host is used until something else is saved.
    assert "Find them: restic-backup.service" in _drawer(client, "setup", host="t1")
    page = _panel(client, "setup", host="t1")
    assert "Both crontab and systemd scheduling detected" in page and ASKS[0] in page
    assert "live values unit restic-backup.service" in host.ran[0]
    assert _press(client, "setup", "setup", host="t1", source="cron /etc/cron.d/restic 1")["ok"]
    assert "live values cron /etc/cron.d/restic 1" in host.ran[-1]
    page = _panel(client, "setup", host="t1")
    assert ASKS[0] not in page  # it was decided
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


def test_a_host_without_variables_says_so(client: TestClient, host: FakeHost) -> None:
    host.read = "@@hostname\nweb\n@@version\nrestic 0.18.0 x\n@@env login\n@@end\n"
    host.only = "nothing works"
    assert "No RESTIC_REPOSITORY was found" in _run(client, "list").message
    host.read = host.read.replace("login\n", "login\n?RESTIC_REPOSITORY\n")
    assert "a command works out RESTIC_REPOSITORY" in _run(client, "list").message


def test_restic_is_just_run_if_nothing_was_found(client: TestClient, host: FakeHost) -> None:
    hello = "Welcome!\n\n@@restic\n"
    host.snapshots = CommandResult(0, hello + SNAPSHOTS, "")
    host.read = "@@hostname\nweb\n@@version\nrestic 0.18.0 x\n@@env login\n@@end\n"
    assert _run(client, "list").ok  # as the account, without sudo
    assert len([c for c in host.ran if "snapshots --json" in c]) == 1
    assert _plugin(client)._states["t1"].shell == "shell account"
    host.only = "su -l root"
    assert _run(client, "list").message == "0 active schedules, 1 snapshots of this host."
    assert _plugin(client)._states["t1"].shell == "shell root"
    page = _panel(client, "setup", host="t1")
    assert "Find them: The shell of root" in _drawer(client, "setup", host="t1")
    assert "found no backup that it can run" in page and "No crontab line or systemd timer" in page
    # The same way is used to remove them.
    assert _press(client, "snapshots", "forget", host="t1", selected=OURS)["ok"]
    assert any("su -l root" in c and "restic forget" in c for c in host.ran)
    # Also if the variables that were found do not do. What the user chose is not replaced.
    host.read = READ
    assert _run(client, "list").ok and _plugin(client)._states["t1"].shell == "shell root"
    client.portal.call(  # type: ignore[union-attr]
        _plugin(client).drawer_action, "setup", "setup", {"host": "t1", "source": "login"}
    )
    assert "specify repository" in _run(client, "list").message


@needs_shell
def test_restic_in_the_shell_of_the_account(tmp_path: Path) -> None:
    command = state.snapshots_command("shell account")
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("needs bash")
    (tmp_path / ".bashrc").write_text(
        "case $- in *i*) ;; *) return;; esac\necho hello\nexport RESTIC_REPOSITORY=/srv/r\n",
        newline="\n",
    )
    (tmp_path / ".bash_profile").write_text(". ~/.bashrc\n", newline="\n")
    set_up = f"export HOME={_root(tmp_path)} SHELL=bash; "
    # The profile of the machine may set another PATH.
    command = command.replace('PATH="$PATH:', f'PATH="{_root(tmp_path)}/bin:$PATH:')
    done = _sh(set_up + command, tmp_path, {"restic": 'echo "$RESTIC_REPOSITORY $*"'})
    assert "hello" in done.stdout, done.stderr
    assert state.output(done.stdout) == "/srv/r snapshots --json --no-lock\n"


def test_lines_of_the_schedule_are_run(client: TestClient, host: FakeHost) -> None:
    assert _run(client, "list").ok
    page = _panel(client, "schedule", host="t1")
    assert page.count('data-action="run"') == 4 and "</svg>Run all</button>" in page
    assert "Last successful" in page and "restic forget --prune" in page
    host.ran.clear()
    line = "cron /etc/cron.d/restic 1"
    assert _press(client, "schedule", "run", host="t1", line=line)["ok"]
    assert "live values line /etc/cron.d/restic 1 'restic backup /etc'" in host.ran[0]
    assert not any("systemctl start" in c for c in host.ran)
    host.ran.clear()
    assert _press(client, "schedule", "run", host="t1")["ok"]
    ran = [c for c in host.ran if "systemctl start" in c or "live values line" in c]
    assert len(ran) == 3 and "restic forget" in ran[-1]  # what removes snapshots comes last
    # Not if a backup failed.
    host.backup = CommandResult(1, "", "Fatal: no space\n")
    host.ran.clear()
    result = _run(client, "run", lines=f"cron /etc/cron.d/restic 2,{line}")
    assert not result.ok and "no space" in result.message and "did not run" in result.message
    assert "The last run failed: " in _panel(client, "schedule", host="t1")
    assert not any("restic forget" in c for c in host.ran)
    assert _plugin(client)._runs["t1"].failed_at
    for wrong in ("cron /etc/cron.d/restic 9", "unit ssh.service", "x"):
        assert not _press(client, "schedule", "run", host="t1", line=wrong)["ok"]
        assert not _run(client, "run", lines=wrong).ok


def test_the_backup_action_runs_what_is_scheduled(client: TestClient, host: FakeHost) -> None:
    assert _run(client, "list").ok
    host.ran.clear()
    assert _run(client, "backup").ok
    ran = [c for c in host.ran if "systemctl start" in c or "live values line" in c]
    assert len(ran) == 2 and not any("restic forget" in c for c in ran)


def test_sizes_are_those_in_the_repository(client: TestClient, host: FakeHost) -> None:
    assert "not known yet" in _panel(client, "sizes", host="t1")
    assert "not known yet" in _panel(client, "host_sizes")
    # As restic before 0.17: without a size. That of the newest snapshot is asked for once.
    old = [{k: v for k, v in s.items() if k != "summary"} for s in json.loads(SNAPSHOTS)]
    host.snapshots = CommandResult(0, json.dumps(old), "")
    assert _run(client, "list").ok and _run(client, "list").ok
    asked = [c for c in host.ran if "restore-size" in c]
    assert len(asked) == 1 and asked[0].endswith(OURS)
    assert "3 GB" in _panel(client, "snapshots", host="t1")
    # The host as a whole and its path, once, as the snapshots are the same.
    asked = [c for c in host.ran if "raw-data" in c]
    assert (
        len(asked) == 2
        and "--path=" not in asked[0].rpartition("restic stats")[2]
        and asked[1].endswith("--path=/etc")
    )
    page = _panel(client, "sizes", host="t1")
    assert "700" in page and "MB" in page and "/etc" in page
    assert "900 MB" in _panel(client, "hosts")
    page = _panel(client, "host_sizes")
    assert "900" in page and _t1(client).name in page

    # Another snapshot: measured again. If that does not work, the last size stays.
    new = {**old[0], "id": "d" * 64}
    host.snapshots = CommandResult(0, json.dumps([*old, new]), "")
    assert _run(client, "list").ok
    assert len([c for c in host.ran if "raw-data" in c]) > 2


CRON = """GREETING = "hello there"
RESTIC_PASSWORD=hunter2
0 1 * * * root echo no
0 2 * * * root echo "$GREETING $HOME" # restic
0 3 * * * alice echo restic
0 4 * * * root echo '100\\%'; cat; exit 3 # restic%one%two
"""


@needs_shell
def test_a_crontab_line_runs_as_cron_would(tmp_path: Path) -> None:
    file = tmp_path / "etc/crontab"
    file.parent.mkdir()
    file.write_text(CRON, newline="\n")
    stubs = {"systemctl": ":", "restic": ":"}
    read = state.READ_COMMAND.replace("-user 0 ", "")
    first, alice, last = parse(_sh(read, tmp_path, stubs).stdout, "x", NOW).schedules
    assert [s.run.rpartition(" ")[2] for s in (first, alice, last)] == ["1", "", "3"]

    def run(what: state.Schedule) -> subprocess.CompletedProcess[str]:
        command = state.run_command(what).replace("-user 0 ", "")
        return _sh(command.replace("HOME=~root", f"HOME={_root(tmp_path)}"), tmp_path, stubs)

    done = run(first)
    assert done.returncode == 0 and done.stdout.startswith("hello there /"), done.stderr
    done = run(last)
    assert (done.returncode, done.stdout) == (3, "100%\none\ntwo")
    # Another line has its number now: nothing runs.
    file.write_text(CRON.replace("0 2 * * * root", "0 2 * * * root restic forget x;"), newline="\n")
    done = run(first)
    assert done.returncode == state.NOT_SET_UP and "was changed" in done.stderr


def test_workflows_can_back_up(client: TestClient, host: FakeHost) -> None:
    offered = client.app.state.runtime.workflows.actions()  # type: ignore[attr-defined]
    assert [a.label for a in offered if a.spec.backs_up] == ["restic.backup"]


def test_backups_before_updates_are_a_setting(client: TestClient, host: FakeHost) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    assert rt.jobs.backs_up() is False
    save = rt.plugins.get("restic").ctx.save_settings
    client.portal.call(save, {"backup_before_updates": True})  # type: ignore[union-attr]
    assert rt.jobs.backs_up() is True


def test_snapshots_are_forgotten_by_their_full_id(client: TestClient, host: FakeHost) -> None:
    assert _run(client, "list").ok
    assert not _press(client, "snapshots", "forget", host="t1", selected="latest")["ok"]
    unknown = _run(client, "forget", ids="c" * 64)
    assert not unknown.ok and not any("restic forget" in c for c in host.ran)
    done = _press(client, "snapshots", "forget", host="t1", selected=OURS, prune="true")
    assert done["ok"], done
    assert any(c.endswith(f"restic forget --prune -- {OURS}") for c in host.ran)


def test_the_version_is_in_the_list_and_beside_the_title_of_the_settings() -> None:
    host = Host.model_construct(id="db-01", name="db-01")
    known = state.HostState(address="192.0.2.10", version="0.12.1", read_at=datetime.now(UTC))
    table = pages.overview([(host, known, state.Runs(), "")], {}).blocks[0]
    assert dict(zip(table.columns, table.rows[0], strict=True))["Version"] == "0.12.1"  # type: ignore[union-attr]
    used = state.HostSettings()
    assert pages.setup(host, known, used, used).title_hint == "restic 0.12.1"
    assert pages.setup(host, None, None, used).title_hint == ""


def test_what_the_setup_says() -> None:
    host = Host.model_construct(id="db-01", name="db-01")
    found = _host_with([], ("@daily", "backup\t/a"), ("@daily", "backup\t/b"), ("@daily", KEEP))
    found.version = "0.12.1"
    found.sources = [_source("login")]
    for s in found.schedules:
        s.source = "/var/spool/cron/crontabs/root"
    used = HostSettings(source="login", how="schedule")

    def said() -> tuple[list[str], bool]:
        *texts, _ = pages.setup(host, found, None, used).blocks
        asks = [t.text for t in texts if t.text.endswith(ASKS)]  # type: ignore[union-attr]
        rest = [t.text for t in texts if t.text not in asks]  # type: ignore[union-attr]
        return rest, bool(asks)

    (scheduling,), is_open = said()
    assert scheduling == (
        "Crontab-based job scheduling detected, using the crontab of root: 2 backups and 1 cleanup "
        "or check. Its times are in America/Chicago."
    )
    assert not is_open
    # If the repository cannot be read, it says what may be the reason.
    found.problem, found.sources[0].unknown = "Cannot read the repository", ["RESTIC_PASSWORD"]
    assert said()[1]
    assert "a command works them out: RESTIC_PASSWORD." in str(
        pages.setup(host, found, None, used).blocks
    )
    found.problem, found.sources[0].unknown = "", []
    found.sources.append(_source("script /etc/cron.daily/restic"))
    assert said()[1]  # which repository?
    found.sources.pop()
    found.schedules[0].source, found.schedules[0].unit = "restic.timer", "restic.service"
    assert said()[0][0].startswith("Both crontab and systemd") and said()[1]
    found.schedules = found.schedules[:1]
    assert said()[0][0] == "Systemd-based job scheduling detected, using restic.timer: 1 backup."


def _source(id_: str) -> Source:
    return Source(id=id_, names=["RESTIC_REPOSITORY"])


# ------------------------------------------------------------------ which snapshots there should be
KEEP = "forget\t--keep-within-daily=30d\t--keep-within-monthly=1y"
CENTRAL = "America/Chicago"


def _nightly(days: list[date], paths: list[str], host: str = "web") -> list[Snapshot]:
    """Made at midnight in the time zone of the host."""
    at = [datetime(d.year, d.month, d.day, 0, 0, 1, tzinfo=ZoneInfo(CENTRAL)) for d in days]
    return [
        Snapshot(id=f"{paths[0]}{t:%Y%m%d}", time=t.astimezone(UTC), hostname=host, paths=paths)
        for t in at
    ]


def _host_with(snapshots: list[Snapshot], *lines: tuple[str, str]) -> state.HostState:
    """``lines``: when they run, and the restic command as ``live plan`` prints it."""
    found = state.HostState(
        address="x", read_at=datetime(2026, 12, 27, 2, 50, tzinfo=UTC), hostname="web", zone=CENTRAL
    )
    for number, (when, line) in enumerate(lines):
        command = retention.read_command(line)
        found.schedules.append(
            state.Schedule(
                source="/etc/crontab",
                when=when,
                command=line,
                backs_up=line.startswith("backup"),
                backups=[command] if isinstance(command, retention.Backup) else [],
                forgets=[command] if isinstance(command, retention.Forget) else [],
                run=f"cron /etc/crontab {number + 1}",
            )
        )
    found.snapshots = sorted(snapshots, key=lambda s: s.time, reverse=True)
    found.checks, found.notes = retention.check(found)
    return found


def test_the_list_says_when_backups_and_forget_run() -> None:
    def said(*lines: tuple[str, str]) -> tuple[str, str]:
        cell = pages._schedule(_host_with([], *lines))
        assert not isinstance(cell, str)
        return cell.text, cell.below

    a, b, c = "backup\t/a", "backup\t/b", "backup\t/c"
    assert said(("@daily", a), ("@daily", b), ("@daily", KEEP)) == (
        "Backups @Daily",
        "Forget @Daily",
    )
    assert said(("@daily", a), ("0 1 * * *", b), ("0 5 * * *", KEEP)) == (
        "Backups @Daily and at 0 1 * * *",
        "Forget at 0 5 * * *",
    )
    assert said(("@daily", a), ("0 1 * * *", b), ("0 2 * * *", c)) == (
        "Backups @Daily, at 0 1 * * * and at 0 2 * * *",
        "",
    )
    assert said(("@weekly", KEEP)) == ("No backups", "Forget @Weekly")


def _days(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


MONTH_ENDS = [date(2026, m, 1) - timedelta(days=1) for m in range(2, 12)]


def test_gaps_and_old_snapshots_are_found() -> None:
    gone = {date(2026, 12, 21), date(2026, 12, 22)}
    home = [d for d in _days(date(2026, 11, 18), date(2026, 12, 26)) if d not in gone]
    good = _days(date(2026, 11, 25), date(2026, 12, 26))
    found = _host_with(
        _nightly([date(2025, 12, 31), *MONTH_ENDS, *home], ["/home"])
        + _nightly([date(2025, 12, 31), *MONTH_ENDS, *good], ["/srv"]),
        ("@daily", "backup\t/srv"),
        ("@daily", "backup\t/home/"),
        ("0 5 * * *", KEEP),
    )
    bad, fine = found.checks
    assert (bad.paths, bad.rule) == (["/home"], "Daily for 30 days, monthly for 1 year")
    assert bad.missing == ["2026-12-22", "2026-12-21"]
    assert bad.overdue_days == ["2026-11-18", "2026-11-25"] and len(bad.overdue) == 8
    assert fine.overdue_days == ["2026-11-25"] * 2 and not fine.missing
    assert not found.notes
    assert found.trouble() == "2 snapshots missing, 9 old ones not removed"
    lasts = [s.last(Runs()) for s in found.schedules]
    assert [bool(o and o.error) for o in lasts] == [False, False, True]
    assert pages.status(found, Runs())[0] is HealthStatus.WARNING


def test_what_is_as_expected_is_not_reported() -> None:
    kept = [date(2025, 12, 31), *MONTH_ENDS, *_days(date(2026, 11, 27), date(2026, 12, 26))]
    kept.append(date(2026, 11, 30))
    found = _host_with(
        _nightly(sorted(set(kept)), ["/srv"]), ("@daily", "backup\t/srv"), ("0 5 * * *", KEEP)
    )
    assert not found.trouble() and not found.notes
    assert pages.status(found, Runs())[0] is HealthStatus.OK
    # One month is gone, and the last run made none.
    found = _host_with(
        [s for s in found.snapshots or [] if s.id not in ("/srv20260630", "/srv20261226")],
        ("@daily", "backup\t/srv"),
        ("0 5 * * *", KEEP),
    )
    assert found.checks[0].missing == ["2026-12-26", "2026-06"]
    last = found.schedules[0].last(Runs())
    assert last and "2026-12-26 00:00 made no snapshot of /srv" in last.error
    assert pages.status(found, Runs())[0] is HealthStatus.CRITICAL
    # Then someone ran it from Majakka.
    key = found.schedules[0].key
    ran = Runs(lines={key: retention.Outcome(at=found.read_at)})
    assert pages.status(found, ran)[0] is HealthStatus.WARNING


def test_counted_rules_and_other_cases() -> None:
    week = _days(date(2026, 12, 20), date(2026, 12, 26))
    rule = "forget\t-d=7\t--keep-weekly=2"
    done = _host_with(_nightly(week, ["/a"]), ("@daily", "backup\t/a"), ("0 5 * * *", rule))
    assert done.checks[0].rule == "7 daily, 2 weekly" and not done.trouble()
    # Forget runs at the same time, unless both wait.
    both = ("@daily", "backup\t/a"), ("0 0 * * *", rule)
    assert [n.warning for n in _host_with(_nightly(week, ["/a"]), *both).notes] == [True]
    both = ("@daily", "backup\t--retry-lock\t/a"), ("0 0 * * *", f"{rule}\t--retry-lock")
    assert not _host_with(_nightly(week, ["/a"]), *both).notes
    # No rule: only the last days count. Of folders that are not known, nothing is said.
    old = _nightly([date(2026, 10, 1), *week], ["/a"])
    lone = _host_with(old, ("@daily", "backup\t/a"))
    assert not lone.trouble() and "Nothing on this host removes" in lone.notes[0].text
    unclear = _host_with(old, ("@daily", "backup\t?"))
    assert not unclear.trouble() and "cannot tell which folders" in unclear.notes[0].text
    assert unclear.schedules[0].last(Runs()) is None
    # A rule that is not known: only the newest snapshot has to be there.
    guess = _host_with(old, ("@daily", "backup\t/a"), ("0 5 * * *", "forget\t--keep-daily=?"))
    assert not guess.trouble() and guess.checks[0].rule == "Could not be read"
    never = _host_with(old, ("@daily", "backup\t/a"), ("@daily", "backup\t/b"))
    assert never.trouble() == "No snapshots of /b"
    # Others in the repository, and folders that are not on the schedule any more.
    others = _nightly(week[:1], ["/a"], "db") + _nightly(week[:1], ["/old"])
    more = _host_with(old + others, ("@daily", "backup\t/a"))
    assert [(c.paths, c.scheduled) for c in more.checks] == [(["/a"], True), (["/old"], False)]


@pytest.mark.parametrize(
    ("when", "crons"),
    [
        ("@daily", ["0 0 * * *"]),
        ("0 2 * * 1-5", ["0 2 * * 1-5"]),
        ("*-*-* 02:00:00", ["00 02 * * *"]),
        ("Mon..Fri *-*-* 00/6:30:00", ["30 0-23/6 * * Mon-Fri"]),
        ("*-*-01 00:00:00, *-*-15 00:00:00", ["00 00 01 * *", "00 00 15 * *"]),
        ("Mon *-*-01 00:00:00", None),
        ("OnUnitActive 1d", None),
        ("@reboot", None),
    ],
)
def test_when_something_runs(when: str, crons: list[str] | None) -> None:
    assert retention.crons(when) == crons


def test_commands_that_remove_nothing_are_no_rules() -> None:
    read = retention.read_command
    assert read("forget") is None and read("forget\t--dry-run\t-d=7") is None
    assert read("forget\t--keep-last=0") is None and read("prune") is None
    found = read(
        "forget\t--keep-last=unlimited\t--keep-within=1y2m\t--keep-tag=a,b\t--group-by=host"
    )
    assert isinstance(found, retention.Forget) and found.group == ["host"]
    text = "All newest, all for 1 year 2 months, those with the tag a,b"
    assert retention.describe(found) == text
    assert read("backup\t--other-paths\t/a") == retention.Backup()


@needs_shell
def test_the_script_finds_folders_and_rules(tmp_path: Path) -> None:
    root = _root(tmp_path)
    files = {
        "etc/timezone": "America/Chicago\n",
        "etc/crontab": f"""KEEP="--keep-daily 7 --keep-weekly 4"
0 1 * * * root restic -r sftp:u:hunter2@nas:/r -p {root}/hunter2 backup /etc '/srv/my data' >/x 2>&1
0 2 * * * root restic forget $KEEP --prune -o x=hunter2
@daily root {root}/etc/restic.sh hunter2
0 4 * * * root docker run restic/restic backup /data
0 5 * * * root restic backup --files-from /list --tag $(date) && restic forget -d7 -y=1 -n
""",
        "etc/restic.sh": """#!/bin/sh
DIR=/var/lib/x
restic unlock
restic backup --exclude hunter2 --host other "$DIR" --retry-lock=5m
restic backup $1 --unheard-of hunter2
echo restic backup /not/this
restic forget --keep-within-daily 30d --keep-last "$2" --path "$DIR"
""",
        "etc/systemd/system/restic-prune.service": "[Service]\nExecStart=restic forget -l 5\n",
    }
    for name, text in files.items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, newline="\n")
        file.chmod(0o755)
    systemctl = (
        'case "$*" in *TriggeredBy*) echo restic-prune.timer;; '
        '*cat*) echo "ExecStart=restic forget -l 5";; *.timer) echo ActiveState=active;; esac'
    )
    command = state.READ_COMMAND.replace("-user 0 ", "").replace("readlink -f", "false")
    done = _sh(command, tmp_path, {"systemctl": systemctl, "restic": ":", "journalctl": ":"})
    plans = done.stdout.split("@@plan ")[1:]
    assert len(plans) == 6 and not done.stderr, done.stderr
    assert not any("hunter2" in p.split("@@")[0] for p in plans)
    found = parse(done.stdout, "x", NOW)
    assert found.zone == CENTRAL
    prune, first, rules, script, docker, files_from = found.schedules
    assert prune.forgets[0].keep == {"last": 5} and not prune.backs_up
    assert [b.paths for b in first.backups] == [["/etc", "/srv/my data"]]
    assert rules.forgets[0].keep == {"daily": 7, "weekly": 4} and not rules.forgets[0].unknown
    known, unknown = script.backups
    assert (known.paths, known.host, known.waits) == (["/var/lib/x"], "other", True)
    assert unknown.paths == []
    (rule,) = script.forgets
    assert rule.unknown and rule.within == {"daily": "30d"} and rule.paths == ["/var/lib/x"]
    assert docker.backups[0].paths == [] and files_from.backups[0].paths == []
    assert not files_from.forgets


def test_days_that_follow_each_other_are_one_issue() -> None:
    found = _with_issues()
    days = ["2026-12-26", "2026-12-24", "2026-12-23", "2026-12-22", "2026-06"]
    found.checks = [retention.Check(paths=["/a"], count=3, missing=days)]
    [(_, own)] = retention.issues(found, {})
    assert [i.text.removeprefix("Missing: ") for i in own] == [
        "2026-12-26",
        "2026-12-22 to 2026-12-24",
        "2026-06",
    ]


def test_the_rings_of_sizes_have_whole_numbers() -> None:
    def ring(**found: int) -> tuple[str, list[float | None]]:
        chart = pages._ring(found).blocks[0]
        return chart.unit, chart.series[0].values  # type: ignore[union-attr]

    assert ring(a=340_300_000_000, b=71_400_000_000) == ("GB", [340, 71])
    assert ring(a=1_400_000_000_000, b=200_000_000) == ("GB", [1400, 1])  # a small one stays
    assert ring(a=5) == ("B", [5])


def test_the_docs_are_for_the_version_of_the_host() -> None:
    def link(version: str) -> tuple[str, str]:
        found = pages.docs(version)
        return found.text, found.href

    base = "https://restic.readthedocs.io/en"
    assert link("0.12.1") == ("Restic docs for 0.12.1", f"{base}/v0.12.1/")
    assert link("0.18.0-dev") == ("Restic docs for 0.18.0", f"{base}/v0.18.0/")
    assert link("") == ("Restic docs", f"{base}/stable/")


def _bar(client: TestClient, path: str = "/plugins/restic/hosts/t1") -> str:
    return client.get(path).text.split('id="widgets"')[1].split("</div>\n</div>")[0]


def _save_bar(client: TestClient, *widgets: str) -> None:
    data = {
        "csrf": csrf_from(client, "/"),
        "page": "restic/hosts",
        "host": "t1",
        "layout": "[]",
        "widgets": json.dumps(widgets),
    }
    assert "Page saved." in client.post("/dashboard/layout", data=data).text


def test_the_page_of_a_host_has_a_link_to_the_docs(client: TestClient, host: FakeHost) -> None:
    key = 'data-widget="restic/docs"'
    bar = _bar(client)
    assert key in bar and "<span>Restic docs" in bar and "/png/restic.png" in bar
    assert 'href="https://restic.readthedocs.io/en/' in bar and 'target="_blank"' in bar
    # The plugin says what it shows, so it cannot be edited, and is saved by its key.
    assert "data-link=" not in bar and "widget-edit" not in bar and "widget-remove" in bar
    assert key not in _bar(client, "/plugins/restic")
    assert client.get("/dashboard/widgets/restic/docs?page=restic/hosts").status_code == 404
    # Removed, it stays away, also after another change to the page. It can come back.
    _save_bar(client, "restic/failed")
    assert key not in _bar(client) and "restic/failed" in _bar(client)
    _save_bar(client, "restic/docs", "restic/failed")
    assert key in _bar(client)


def test_who_changed_the_page_before_gets_the_link_too(client: TestClient, host: FakeHost) -> None:
    _save_bar(client, "restic/failed")
    database = client.app.state.runtime.db  # type: ignore[attr-defined]

    async def before() -> None:
        async with database.session() as s:
            for rec in await s.scalars(select(LayoutRecord)):
                rec.removed = []
            await s.commit()

    client.portal.call(before)  # type: ignore[union-attr]
    bar = _bar(client)
    assert bar.index("restic/failed") < bar.index("restic/docs")


def test_what_can_be_entered_for_a_crontab_line() -> None:
    assert check_line(" @daily ", " restic check ") == ("@daily", "restic check")
    assert check_line("0  2 * * *", "") == ("0 2 * * *", "")
    assert check_line("0 2 * * odd", "", "0 2 * * odd")[0] == "0 2 * * odd"  # as it was
    for when, command in (
        ("@never", "restic check"),
        ("99 * * * *", "restic check"),
        ("@daily", "restic check\n* * * * * root id"),
        ("@daily", "RESTIC_PASSWORD=*** restic check"),
        ("@daily", "rm -rf /tmp/x"),
        ("@daily", "restic " + "x" * 3000),
    ):
        with pytest.raises(ValueError):
            check_line(when, command)


def _edited(tmp_path: Path, line: state.Schedule, *change: Any) -> Any:
    root = _root(tmp_path)
    stubs = {
        "restic": ":",
        "systemctl": ":",
        # As on Debian: -l prints the crontab, and a file replaces it.
        "crontab": f'f={root}/var/spool/cron/crontabs/$2; [ "$3" = -l ] && exec cat "$f"; '
        'cat "$3" >"$f"',
    }
    command = state.edit_command(line, *change).replace("-user 0 ", "")
    command = command.replace("b=/var/backups", f"b={root}/backups")
    return _sh(command, tmp_path, stubs)


@needs_shell
@pytest.mark.parametrize("file", ["etc/cron.d/restic", "var/spool/cron/crontabs/root"])
def test_only_the_chosen_crontab_line_is_changed(tmp_path: Path, file: str) -> None:
    user = "" if "spool" in file else "root "
    before = f"""# restic, daily
PATH=/usr/bin:/bin

@daily {user}restic backup /a
  0 3 * * * {user}RESTIC_PASSWORD=hunter2 restic backup "/b c" 'it'\\''s'
@weekly {user}echo other
@daily {user}restic forget --keep-daily 7 # last"""
    path = tmp_path / file
    path.parent.mkdir(parents=True)
    (tmp_path / "backups").mkdir()
    path.write_text(before, newline="\n")
    read = state.READ_COMMAND.replace("-user 0 ", "")
    stubs = {"systemctl": ":", "restic": ":"}
    found = [s for s in parse(_sh(read, tmp_path, stubs).stdout, "x", NOW).schedules if s.run]
    assert len(found) == 3 and "hunter2" not in found[1].command

    # The command with a secret stays as it is when only the schedule changes.
    done = _edited(tmp_path, found[1], "30 4 * * *", "")
    assert done.returncode == 0, done.stderr
    now = before.replace("  0 3 * * *", "30 4 * * *") + "\n"
    assert path.read_text() == now
    copies = list((tmp_path / "backups").iterdir())
    assert len(copies) == 1 and copies[0].read_text().rstrip("\n") == before
    assert os.name == "nt" or copies[0].stat().st_mode & 0o077 == 0

    command = "restic backup /a && restic check --read-data-subset=1\\% 'x y' \\\\1 &"
    assert _edited(tmp_path, found[0], "@daily", command).returncode == 0
    now = now.replace("restic backup /a", command)
    assert path.read_text() == now
    # It is not the line that was shown any more.
    done = _edited(tmp_path, found[0], "@daily", "restic check")
    assert done.returncode == state.NOT_SET_UP and "changed on the host" in done.stderr
    assert path.read_text() == now
    assert _edited(tmp_path, found[2], "@daily", "", True).returncode == 0
    assert path.read_text() == now.replace(
        f"@daily {user}restic forget --keep-daily 7 # last\n", ""
    )
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_a_crontab_line_is_edited_in_its_drawer(client: TestClient, host: FakeHost) -> None:
    assert _run(client, "list").ok
    line = next(s for s in _plugin(client)._states["t1"].schedules if s.editable)
    assert "Edit this line" in _panel(client, "schedule", host="t1")
    assert "Remove the line" in _drawer(client, "line", host="t1", line=line.run)
    assert "no longer there" in _drawer(client, "line", 404, host="t1", line="cron /etc/shadow 1")

    host.ran.clear()
    given = {"host": "t1", "line": line.run, "was": line.command}
    same = _press(client, "line", "edit_line", **given, when=line.when, command=line.command)
    assert same["ok"] and not host.ran
    for wrong in ({"when": "nope"}, {"command": "id"}, {"command": ""}, {"was": "x"}):
        sent = given | {"when": "@daily", "command": "restic check"} | wrong
        assert not _press(client, "line", "edit_line", **sent)["ok"]
    assert not host.ran
    done = _press(client, "line", "edit_line", **given, when="@daily", command="restic check -v")
    assert done["ok"] and not done.get("href"), done
    assert "restic check -v" in host.ran[0] and "live values edit" in host.ran[0]
    host.ran.clear()
    assert _press(client, "line", "remove_line", **given)["ok"]
    assert "live values edit" in host.ran[0]
    log = client.get("/api/activity").text
    assert "restic.edit_line" in log and "restic check -v" not in log


def test_only_administrators_edit_crontab_lines(client: TestClient, host: FakeHost) -> None:
    manifest = ResticPlugin.manifest
    assert all(d.admin_only for d in manifest.drawers)
    for name in ("edit_line", "remove_line"):
        action = manifest.action(name)
        assert action and not action.workflow
        assert [d.id for d in manifest.drawers if name in d.actions] == ["line"]


def _with_issues() -> state.HostState:
    """Gaps on three days, two of them in a row, and two old snapshots."""
    found = _host_with([], ("@daily", "backup\t/a"), ("@daily", KEEP))
    found.snapshots = [_snap("a" * 63 + str(n), n) for n in (0, 1, 2)]
    missing = ["2026-12-20", "2026-12-18", "2026-12-17"]
    old = [s.id for s in found.snapshots[1:]]
    found.checks = [retention.Check(paths=["/a"], count=3, missing=missing, overdue=old)]
    return found


def _snap(id_: str, days: int) -> Snapshot:
    return Snapshot(id=id_, time=NOW - timedelta(days=days), hostname="db-01", paths=["/a"])


def test_issues_are_accepted_one_by_one() -> None:
    found = _with_issues()
    [(_, own)] = retention.issues(found, {})
    assert [i.text for i in own] == [
        "Missing: 2026-12-20",
        "Missing: 2026-12-17 to 2026-12-18",
        "Not removed: 2, from 2025-12-24 to 2025-12-25",
    ]
    assert found.trouble() == "3 snapshots missing, 2 old ones not removed"
    how = retention.Accepted(at=NOW, reason="The disk was full")
    accepted = {k: how for i in own[1:] for k in i.keys}
    assert found.trouble(accepted) == "1 snapshot missing"
    [(_, now)] = retention.issues(found, accepted)
    assert [bool(i.accepted) for i in now] == [False, True, True]
    assert not {i.id for i in now if i.accepted} & {i.id for i in own}

    # What is new is not accepted: another day, and another old snapshot.
    assert found.snapshots
    found.snapshots.append(_snap("b" * 64, 9))
    found.checks[0].overdue.append("b" * 64)
    found.checks[0].missing.insert(0, "2026-12-21")
    assert found.trouble(accepted) == "2 snapshots missing, 1 old one not removed"


def test_a_line_is_fine_once_what_it_left_is_accepted() -> None:
    line = state.Schedule(when="@daily", source="x", active=True)
    line.outcome = retention.Outcome(at=NOW, error="2 old", about=[["old|a"], ["old|b", "old|c"]])
    how = retention.Accepted(at=NOW)

    def error(*keys: str) -> str:
        last = line.last(Runs(accepted=dict.fromkeys(keys, how)))
        assert last
        return last.error

    assert error() == error("old|a") == "2 old"
    assert error("old|a", "old|c") == ""


def test_accepting_issues_is_logged_apart_and_can_be_undone(
    client: TestClient, host: FakeHost
) -> None:
    assert _run(client, "list").ok
    plugin = _plugin(client)
    known = plugin._states["t1"]
    known.snapshots, known.checks = _with_issues().snapshots, _with_issues().checks
    told: list[Any] = []

    async def hear(event: Any) -> None:
        told.append(event)

    client.app.state.runtime.events.subscribe("exception.", hear)  # type: ignore[attr-defined]
    page = _panel(client, "retention", host="t1")
    assert "Missing: 2026-12-20" in page and "Dismiss this warning" in page
    assert "Dismiss the selected warning(s)</button>" in page
    first, second, third = (i.id for _, own in retention.issues(known, {}) for i in own)
    chosen = "\n".join([f"0-{first}", f"0-{third}", "0"])  # with their numbers, as the table has it
    done = _press(client, "retention", "accept", host="t1", selected=chosen, reason=" Disk  full ")
    assert done["ok"], done
    page = _panel(client, "retention", host="t1")
    assert ": Disk full" in page and "Stop accepting this" in page
    assert known.trouble(plugin._runs["t1"].accepted) == "2 snapshots missing"
    # It is kept across a restart.
    saved = client.portal.call(plugin.ctx.store.get, "runs:t1")  # type: ignore[union-attr]
    assert len(Runs.model_validate(saved.value).accepted) == 3

    entries = client.get("/api/exceptions", params={"host": "t1"}).json()["entries"]
    assert [e["action"] for e in entries] == ["restic.accept"] * 2
    assert entries[1]["detail"] == {"issue": "/a: Missing: 2026-12-20", "reason": "Disk full"}
    assert entries[0]["actor"] not in ("system", "") and entries[0]["host_id"] == "t1"
    assert "Missing: 2026-12-20" in client.get("/logs?log=exceptions").text
    assert told[0].type == "exception.accepted" and told[0].data["plugins"] == ["restic"]
    assert "accepted 2 issues" in told[0].data["title"]

    assert not _press(client, "retention", "accept", host="t1", selected=first)["ok"]  # changed
    assert not _press(client, "retention", "withdraw", host="t1", selected=second)["ok"]
    mine = next(
        i.id
        for _, own in retention.issues(known, plugin._runs["t1"].accepted)
        for i in own
        if i.accepted and i.kind == "missing"
    )
    assert _press(client, "retention", "withdraw", host="t1", selected=mine)["ok"]
    assert known.trouble(plugin._runs["t1"].accepted) == "3 snapshots missing"
    assert told[1].type == "exception.withdrawn"


def test_who_edited_a_crontab_is_in_the_activity_log(client: TestClient, host: FakeHost) -> None:
    assert _run(client, "list").ok
    line = next(s for s in _plugin(client)._states["t1"].schedules if s.editable)
    given = {"host": "t1", "line": line.run, "was": line.command}
    assert _press(client, "line", "remove_line", **given)["ok"]
    [entry] = client.get("/api/activity", params={"q": "restic.remove_line"}).json()["entries"]
    assert entry["actor"] not in ("system", "") and entry["detail"]["file"] == line.source


@needs_shell
def test_the_destination_is_known_without_its_login(tmp_path: Path) -> None:
    def seen(address: str) -> str:
        file = tmp_path / "etc/environment"
        file.parent.mkdir(exist_ok=True)
        file.write_text(f"RESTIC_REPOSITORY={address}\nRESTIC_PASSWORD=hunter2\n", newline="\n")
        read = state.READ_COMMAND.replace("-user 0 ", "")
        said = _sh(read, tmp_path, {"systemctl": ":", "restic": ":"}).stdout
        assert "hunter2" not in said and "s3cret" not in said
        login = next(s for s in parse(said, "x", NOW).sources if s.id == "login")
        return login.repository

    assert seen("b2:bucket:db-01") == "b2:bucket:db-01"
    assert seen("rest:https://me:s3cret@nas.example.lan/r") == "rest:https://nas.example.lan/r"
    assert seen("rest:https://me:s3cret@x@nas.example.lan/r") == "rest:https://nas.example.lan/r"


def test_a_size_that_cannot_be_measured_stays_as_it_was(client: TestClient, host: FakeHost) -> None:
    assert _run(client, "list").ok
    plugin = _plugin(client)
    before = plugin._states["t1"]
    now = before.model_copy(deep=True, update={"usage": {}})
    assert now.snapshots
    now.snapshots[0].id = "e" * 64

    class Slow:
        async def run(self, *_: Any, **__: Any) -> CommandResult:
            raise TimeoutError

    assert client.portal
    client.portal.call(plugin._measure_usage, Slow(), now, before, "login")
    assert now.used == before.used == 900_000_000


def test_the_setup_names_the_destinations() -> None:
    host = Host.model_construct(id="db-01", name="db-01")
    found = _host_with([], ("@daily", "backup\t/a"))
    found.version = "0.12.1"
    login, script = _source("login"), _source("script /etc/cron.daily/restic")
    login.repository, script.repository = "b2:bucket:db-01", "/srv/repo"
    found.sources = [login, script]

    def said() -> list[tuple[str, str]]:
        used = HostSettings(source="login", how="schedule")
        blocks = pages.setup(host, found, None, used).blocks
        return [(b.heading, b.text) for b in blocks if b.type == "text"]

    both = "Backblaze B2: b2:bucket:db-01; A folder: /srv/repo"
    assert ("Destinations", both) in said()
    found.sources.pop()
    assert ("Destination", "Backblaze B2: b2:bucket:db-01") in said()
