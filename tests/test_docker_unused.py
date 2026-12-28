"""The Docker plugin: volumes and images that no container uses, and what cron does with Docker."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from majakka.core.models import Connection, Host
from majakka.core.plugins import PanelContent, Table
from majakka.core.transport.base import CommandResult
from majakka.plugins.docker import DockerPlugin, crontab, pages
from majakka.plugins.docker.cves import VOLUME
from majakka.plugins.docker.state import Container, HostState, Project, read_command
from majakka.plugins.docker.unused import parse_images, parse_volumes, size_text

NOW = datetime(2026, 12, 28, tzinfo=UTC)
A, B, C = ("sha256:" + x * 64 for x in "123")
HOST = Host(id="t1", name="web-01", connection=Connection(address="192.0.2.1"))
WEB, IDLE = "/opt/web/compose.yaml", "/opt/idle/compose.yaml"
VOLUMES = (
    f"{'a' * 64}\tlocal\t2026-12-01T10:00:00+02:00\t"
    '{"com.docker.volume.anonymous":""}\n'
    'idle_data\tlocal\t2026-11-01T10:00:00Z\t{"com.docker.compose.project":"idle"}\n'
    'gone_data\tlocal\t<no value>\t{"com.docker.compose.project":"gone"}\n'
    f"{VOLUME}\tlocal\t2026-11-01T10:00:00Z\tnull\n"
)
IMAGES = (
    f"{A}\tnginx\t1.25\t187MB\t2026-12-22 10:00:00 +0200 EET\n"
    f"{B}\tpostgres\t16\t1.05GB\t2026-12-22 10:00:00 +0200 EET\n"
    f"{B}\tpostgres\tlatest\t1.05GB\t2026-12-22 10:00:00 +0200 EET\n"
    f"{C}\t<none>\t<none>\t12.5kB\tsome day\n"
    f"{C}\t<none>\t<none>\t12.5kB\tsome day\n"  # in both lists
)


def _state(**more: Any) -> HostState:
    return HostState(
        address="192.0.2.1",
        read_at=NOW,
        containers=[
            Container(id="1", name="db", image="x", state="running", status="Up", project="web"),
            Container(id="2", name="lone", image="x", state="running", status="Up"),
        ],
        projects=[
            Project(path=WEB, docker_name="web", name="web"),
            Project(path=IDLE, name="first", images=["postgres:16"]),
        ],
        **more,
    )


def _table(content: PanelContent) -> Table:
    return next(b for b in content.blocks if isinstance(b, Table))


def test_unused_images_are_those_that_no_container_runs() -> None:
    found = parse_images(IMAGES, f"{'c' * 64} {A}\n")
    assert [(i.id, i.names) for i in found] == [(B, ["postgres:16", "postgres:latest"]), (C, [])]
    assert found[0].size == 1_050_000_000 and found[1].size == 12_500
    assert found[0].created and found[0].created.isoformat() == "2026-12-22T10:00:00+02:00"
    assert found[1].created is None
    assert [size_text(n) for n in (1_050_000_000, 187_000_000, 12_500)] == [
        "1.1 GB",
        "187 MB",
        "12 kB",
    ]


def test_unused_things_say_which_project_may_need_them() -> None:
    state = _state(volumes=parse_volumes(VOLUMES), images=parse_images(IMAGES, f"x {A}"))
    table = _table(pages.unused([(HOST, state)], {}, {}))
    rows = {r[0].text: r for r in table.rows}  # type: ignore[union-attr]
    assert set(rows) == {
        *("aaaaaaaaaaaa…", "idle_data", "gone_data", VOLUME),
        *("postgres:16", "No tag (333333333333)"),
    }
    more = {k: r[0].below_more for k, r in rows.items()}  # type: ignore[union-attr]
    assert "is down" in more["idle_data"] and "is down" in more["postgres:16"]
    assert more["gone_data"] == "Its project, gone, was not found on the host"
    assert "CVEs" in more[VOLUME] and more["aaaaaaaaaaaa…"] == ""
    # Another panel chose a project: only what belongs to it. And only one type, on request.
    key = pages.project_key(HOST, state.projects[1])
    view = {"project": key}
    table = _table(pages.unused(pages.scope([(HOST, state)], view), {}, view))
    assert [r[0].text for r in table.rows] == ["idle_data", "postgres:16"]  # type: ignore[union-attr]
    table = _table(pages.unused([(HOST, state)], {}, {"kind": "images"}))
    assert len(table.rows) == 2 and table.filters[0].choices["volumes"] == "Volumes (4)"  # type: ignore[index]


def test_a_cache_from_before_says_to_read_again() -> None:
    known = [(HOST, _state())]
    assert "read it again" in str(pages.unused(known, {}, {}).blocks[0])
    assert "read it again" in str(pages.cron(known, {}, {}).blocks[0])


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("docker system prune -af >/dev/null 2>&1", "docker system prune -af"),
        ("/usr/bin/docker compose -f /opt/web/compose.yaml pull -q", None),
        ("docker exec -e PW=hunter2 db pg_dump -phunter2", "docker exec db …"),
        ("docker exec other sh -c 'echo hunter2'", "docker exec …"),
        ("docker login -u me -p hunter2", "docker login …"),
        ("docker run -e PW=hunter2 alpine", "docker run …"),
        ("docker -H tcp://me:hunter2@192.0.2.1 ps", "docker …"),
        ("docker volume create --opt o=password=hunter2 x", "docker volume create …"),
        ("docker system prune --filter label=hunter2", "docker system prune --filter …"),
        ("PW=hunter2 docker compose --env-file=/hunter2 up -d", "docker compose …"),
        ("PW=hunter2 /opt/web/backup.sh hunter2", "/opt/web/backup.sh …"),
        ("cd /opt/docker && ./go.sh && curl https://x/hunter2", "cd /opt/docker; ./go.sh; curl …"),
        ('bash -c "docker restart db; echo hunter2"', "docker restart db; echo …"),
        ("docker rm $(docker ps -aq)", "docker rm …; docker ps -aq"),
        ("nice sh /opt/x.sh", "/opt/x.sh"),
        ("mysqldump -phunter2 --all /srv/docker", "mysqldump …"),
        ("docker exec db 'hunter2", "…"),  # a quote that is not closed
    ],
)
def test_a_command_is_shown_without_secrets(command: str, shown: str | None) -> None:
    said = crontab.summary(command, {"db"})
    assert said == (shown or "docker compose -f /opt/web/compose.yaml pull -q")
    assert "hunter2" not in said


CRON = """@@root
0
@@mine root
@@file /etc/crontab
# m h dom mon dow user command
SHELL=/bin/sh
MAILTO="a b c d e f"
17 *\t* * *\troot\tcd / && run-parts --report /etc/cron.hourly
@@file /etc/cron.d/jobs
0 3 * * 0 root docker image prune -af
@@file /var/spool/cron/crontabs/deploy
@daily docker exec db pg_dump -phunter2 | gzip > /srv/db.gz
*/5 * * * * /usr/local/bin/tidy.sh --token hunter2
5 5 * * * cd /opt/web-old && ./docs.sh
6 5 * * * cd /opt/idle && ./make.sh
@@scripts
/etc/cron.daily/logrotate
/etc/cron.weekly/images
@@end
"""


def test_jobs_are_those_that_have_to_do_with_docker() -> None:
    read = crontab.parse(CRON)
    assert read.root and "/usr/local/bin/tidy.sh" in read.scripts
    assert "/srv/db.gz" not in read.scripts  # written to, not run
    jobs = crontab.jobs(
        read,
        ["/usr/local/bin/tidy.sh", "/etc/cron.weekly/images"],
        {WEB: "/opt/web", IDLE: "/opt/idle"},
        {"db": WEB, "lone": ""},
    )
    assert [(j.source, j.user, j.when, j.text, j.projects) for j in jobs] == [
        ("/etc/cron.d/jobs", "root", "0 3 * * 0", "docker image prune -af", []),
        *(
            ("/var/spool/cron/crontabs/deploy", "deploy", *rest)
            for rest in (
                ("@daily", "docker exec db …; gzip", [WEB]),
                ("*/5 * * * *", "/usr/local/bin/tidy.sh …", []),
                ("6 5 * * *", "cd /opt/idle; ./make.sh", [IDLE]),
            )
        ),
        ("/etc/cron.weekly/images", "root", "@weekly", "/etc/cron.weekly/images", []),
    ]
    state = _state(cron=jobs)
    table = _table(pages.cron([(HOST, state)], {}, {}))
    assert len(table.rows) == 5
    view = {"project": pages.project_key(HOST, state.projects[0])}
    table = _table(pages.cron(pages.scope([(HOST, state)], view), {}, view))
    assert [r[0].text for r in table.rows] == ["docker exec db …; gzip"]  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="as expected"):
        crontab.parse(CRON.replace("@@end", ""))


class Shell:
    """Answers with the crontabs; as root only if sudo works."""

    def __init__(self, sudo: bool) -> None:
        self.sudo, self.asked = sudo, list[bool]()

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        self.asked.append(sudo)
        if sudo and not self.sudo:
            return CommandResult(1, "", "sudo: a password is required")
        text = CRON if sudo else CRON.replace("@@root\n0", "@@root\n1000")
        return CommandResult(0, text if "@@root" in command else "@@end\n", "")


@pytest.mark.parametrize("sudo", [True, False])
async def test_crontabs_are_read_as_root_or_else_say_what_is_missing(sudo: bool) -> None:
    state, shell = _state(), Shell(sudo)
    await DockerPlugin._read_cron(None, shell, state)  # type: ignore[arg-type]
    assert shell.asked == ([True, True] if sudo else [True, False, False])
    assert bool(state.cron_note) is not sudo
    assert state.cron and state.cron[1].projects == [WEB]
    assert "hunter2" not in state.model_dump_json()  # nor in the cache


SH = shutil.which("sh")


@pytest.mark.skipif(not SH, reason="needs a shell")
def test_the_commands_are_valid_and_find_scripts_that_use_docker(tmp_path: Path) -> None:
    assert SH
    for command in (crontab.READ, read_command(["/opt"], [])):
        subprocess.run([SH, "-n", "-c", command], check=True)
    texts = {
        "uses": "#!/bin/bash\ndocker ps\n",
        "plain.sh": "docker-compose up -d\n",
        "comment.sh": "#!/bin/sh\n # docker\nls\n",
        "a.log": "docker started\n",
        "other.sh": "dockerize\n",
    }
    for name, text in texts.items():
        (tmp_path / name).write_text(text, newline="\n")
    paths = [(tmp_path / n).as_posix() for n in [*texts, "missing"]]
    env = os.environ | {"PATH": f"{Path(SH).parent}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(
        [SH, "-c", crontab.scripts_command(paths)], capture_output=True, text=True, env=env
    )
    found = [line.rpartition("/")[2] for line in done.stdout.splitlines()]
    assert found == ["uses", "plain.sh", "@@end"], done
