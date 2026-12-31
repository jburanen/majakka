"""What the Docker plugin says about orphaned volumes and images, and the cron jobs about Docker."""

from __future__ import annotations

import re

from majakka.plugins.docker import cron, orphans
from majakka.plugins.docker.cves import TRIVY, VOLUME
from majakka.plugins.docker.envfile import HIDDEN
from majakka.plugins.docker.state import Project, describe

COMPOSE = """services:
  web:
    image: nginx:${TAG:-1.25}
  db:
    image: docker.io/library/postgres
  app:
    build: .
volumes:
  data:
  shared:
    external: true
  own:
    name: my-own
"""


def _project() -> Project:
    project = Project(path="/opt/Web/compose.yaml", files=["/opt/Web/compose.yaml"])
    describe(project, COMPOSE)
    return project


def test_volumes_of_a_project_that_is_down_are_not_orphaned() -> None:
    names = ["shared", "my-own", "old", VOLUME]
    lines = [f"{n}\t2026-01-02T03:04:05Z\t" for n in names]
    lines += ["web_data\t2026-01-02T03:04:05Z\tweb", "gone_data\t2026-01-02T03:04:05Z\tgone"]
    volumes = orphans.parse_volumes("\n".join(lines))
    assert volumes[0].created == "2026-01-02"

    def found(scans: bool) -> list[str]:
        return [v.name for v in orphans.orphaned_volumes(volumes, [_project()], scans)]

    assert found(True) == ["gone_data", "old"]
    assert found(False) == ["gone_data", VOLUME, "old"]


def test_images_of_containers_and_projects_are_not_orphaned() -> None:
    def line(id_: str, name: str, tag: str) -> str:
        return f"sha256:{id_}\t{name}\t{tag}\t<none>\t10MB\t2026-01-02 03:04:05 +0000 UTC"

    trivy, _, trivy_tag = TRIVY.partition(":")
    text = "\n".join(
        [
            line("1", "redis", "7"),  # a container has it
            line("2", "nginx", "1.24"),
            line("3", "postgres", "latest"),
            line("4", "web-app", "latest"),
            line("5", "postgres", "15"),
            line("6", "<none>", "<none>"),
            line("7", trivy, trivy_tag),
        ]
    )
    images = orphans.parse_images(text, ["sha256:1"])
    found = orphans.orphaned_images(images, [_project()], scans=True)
    assert [i.name for i in found] == ["postgres:15", ""]


def test_only_commands_that_run_docker_count() -> None:
    for command in (
        "docker system prune -f",
        "/usr/bin/docker volume prune --all",
        "cd /opt/web && docker compose pull",
        "cd /opt/web; docker-compose up -d",
        "sudo -u admin docker ps",
        "TAG=1 nice -n 10 docker build .",
        "flock -n /run/x.lock timeout 60 docker pull redis",
        "bash -lc 'docker ps'",
        'echo "$(docker ps -q)"',
        "[ -f /x ] || docker start web",
        "if true; then docker ps; fi",
    ):
        assert re.search(cron.RUNS, command), command
    for command in (
        "restic backup /var/lib/docker/volumes",
        "restic backup /opt/docker",
        "python3 /home/admin/docker-nginx/update.py",
        "/opt/docker/backup.sh",
        "sudo systemctl restart docker",
        "apt-get install docker",
        "cd /opt/docker && ls",
        "tar cf /backup/docker.tar /srv",
    ):
        assert not re.search(cron.RUNS, command), command


def test_cron_jobs_are_read_without_secrets() -> None:
    jobs = cron.parse(
        "/etc/crontab\t\t0 3 * * * root docker system prune -f\n"
        "/etc/cron.d/x\t\tDOCKER_HOST=unix:///run/docker.sock\n"
        "crontab\tadmin\t@daily docker exec -e DB_PASSWORD=CHANGEME db dump\n"
        "/etc/cron.weekly/clean\troot\t@weekly /etc/cron.weekly/clean\n"
    )
    assert [(j.when, j.user) for j in jobs] == [
        ("0 3 * * *", "root"),
        ("@daily", "admin"),
        ("@weekly", "root"),
    ]
    assert jobs[0].command == "docker system prune -f"
    assert jobs[1].command == f"docker exec -e DB_PASSWORD={HIDDEN} db dump"


def test_secrets_in_commands_are_hidden() -> None:
    for command in (
        "docker exec db mysqldump -pCHANGEME all",
        "docker login --password CHANGEME registry.example.lan",
        "docker run app https://me:CHANGEME@example.lan/",
        "docker run curl -H 'Authorization: Bearer CHANGEME'",
    ):
        assert "CHANGEME" not in cron.hide(command)
    assert cron.hide("cd /opt/web && docker compose pull") == "cd /opt/web && docker compose pull"
