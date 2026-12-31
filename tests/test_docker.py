"""The Docker plugin: compose files, env files, best practice, parsing, and its pages and jobs with
a host that answers as Docker does."""

from __future__ import annotations

import base64
import json
import re
import shlex
import subprocess
import sys
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from conftest import csrf_from, drawer_get
from majakka.core.models import Connection, HealthStatus, Host
from majakka.core.plugins import Cell, Links
from majakka.core.transport.base import CommandResult
from majakka.core.transport.https import ApiResponse
from majakka.plugins.docker import DockerPlugin, _make_folder, pages, registry
from majakka.plugins.docker.changes import images_command, parse_images
from majakka.plugins.docker.compose import Compose, ComposeError, split_image
from majakka.plugins.docker.cves import Severity, parse_scan, scan_command
from majakka.plugins.docker.envfile import HIDDEN, EnvFile, interpolate, mask_secrets, masked
from majakka.plugins.docker.lint import Level, findings, line_changes, standardize
from majakka.plugins.docker.state import (
    PS_FORMAT,
    Container,
    HostSettings,
    Project,
    _running_ports,
    _wanted_ports,
    check_settings,
    describe,
    differences,
    parse,
    parse_project,
    project_command,
)

NOW = datetime(2026, 12, 22, tzinfo=UTC)
REAL_DIGEST = registry.digest
REAL_VERSION = registry.version


@pytest.fixture(autouse=True)
def no_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests ask no registry for digests: tests that need one fill in plugin._digests."""

    async def digest(_open: Any, image: str) -> str:
        raise ValueError("no registry in tests")

    async def version(_open: Any, image: str, digest: str) -> str:
        raise ValueError("no registry in tests")

    monkeypatch.setattr(registry, "digest", digest)
    monkeypatch.setattr(registry, "version", version)


WEB = """# The web stack
services:
  web:
    image: nginx:1.25   # pinned
    ports:
      - "8080:80"
    environment:
      TZ: Europe/Helsinki
    depends_on:
      - db
  db:
    image: postgres
    volumes:
      - data:/var/lib/postgresql/data
    environment:
      - POSTGRES_PASSWORD=hunter2
volumes:
  data:
"""


def test_what_compose_config_printed_is_read_and_never_shown_as_an_error() -> None:
    from majakka.plugins.docker.state import _config

    config = '{"name": "web", "services": {"db": {"environment": {"DB_PASSWORD": "hunter2"}}}}'
    assert _config(config) == (json.loads(config), "")
    # Warnings around it, as older compose versions write them to the same output.
    warned = f'WARN[0000] The "X" variable is not set.\n{config}\nWARN[0000] more\n'
    assert _config(warned)[0]["name"] == "web"
    # Cut off: the error does not repeat it, as it has the values of secrets in it.
    config_error = _config(config[:40])[1]
    assert "hunter2" not in config_error and "cannot be read" in config_error
    assert _config("required variable TAG is missing a value\n") == (
        {},
        "required variable TAG is missing a value",
    )
    assert _config("")[1] == "docker compose config did not answer."


def test_variables_are_filled_in_as_compose_does_keeping_the_layout() -> None:
    text = (
        "# keep ${A}\n"
        "services:\n"
        "  web:\n"
        "    image: app:${TAG:-1.2}  # pinned\n"
        '    ports: ["${ADDR:-127.0.0.1}:${PORT-80}:80"]\n'
        "    command: echo $$HOME $A ${EMPTY:-d} ${A:+on} ${NONE}\n"
    )
    out, missing = interpolate(text, {"A": "1", "PORT": "8080", "EMPTY": ""})
    assert out.splitlines()[0] == "# keep ${A}"  # comments as they are
    assert "image: app:1.2  # pinned" in out
    assert '["127.0.0.1:8080:80"]' in out
    assert "command: echo $HOME 1 d on ${NONE}" in out
    assert missing == ["NONE"]
    # The environment where compose runs comes before .env.
    project = Project(path="/opt/web/compose.yaml", files=["/opt/web/compose.yaml"])
    view = parse_project(
        _project_output("services: {}\n", "TAG=1\nA=2\n", {"TAG": "9"}), project, NOW
    )
    assert view.values() == {"TAG": "9", "A": "2"}
    assert view.resolved("app:${TAG}") == "app:9"


def test_the_start_order_follows_what_services_depend_on() -> None:
    order = pages.start_order({"web": ["api", "db"], "api": ["db", "gone"], "db": [], "x": ["x"]})
    assert order == {"db": 1, "api": 2, "web": 3, "x": 1}  # a loop does not count
    assert pages.start_order({"a": ["b"], "b": ["a"]}) in ({"a": 2, "b": 1}, {"a": 1, "b": 2})


def test_a_tag_may_be_a_variable() -> None:
    assert split_image("ghcr.io/goauthentik/radius:${AUTHENTIK_TAG:-2024.2}") == (
        "ghcr.io/goauthentik/radius",
        "${AUTHENTIK_TAG:-2024.2}",
        "",
    )
    assert split_image("app:$TAG") == ("app", "$TAG", "")
    assert split_image("localhost:5000/app") == ("localhost:5000/app", "", "")
    assert split_image("nginx:1.25@sha256:abc") == ("nginx", "1.25", "sha256:abc")
    # A tag from a variable is a version chosen elsewhere: best practice does not warn.
    compose = Compose("services:\n  a:\n    image: app:${TAG}\n    restart: always\n")
    assert not [f for f in findings(compose) if "no fixed version" in f.text]


def test_secrets_are_hidden_in_a_file_on_a_page() -> None:
    text = (
        "services:\n  db:\n    environment:\n"
        "      DB_PASSWORD: hunter2\n"
        "      - API_TOKEN=abc123\n"
        "      AUTH_KEY: ${AUTH_KEY}\n"
        "      TZ: UTC\n"
        "    command: login --with s3cr3t-value\n"
    )
    out = mask_secrets(text, ["s3cr3t-value", "x"])
    assert f"DB_PASSWORD: {HIDDEN}" in out and f"- API_TOKEN={HIDDEN}" in out
    assert "AUTH_KEY: ${AUTH_KEY}" in out  # only names a variable
    assert "TZ: UTC" in out and f"--with {HIDDEN}" in out
    assert "hunter2" not in out and "abc123" not in out


# ------------------------------------------------------------------ compose files
def test_a_file_that_is_not_changed_stays_as_it_was() -> None:
    for text in (WEB, "services:\n    a:\n        image: x\n        ports:\n        - 80:80\n"):
        assert Compose(text).dump() == text


def test_the_project_is_named_by_the_file_or_else_its_first_service() -> None:
    assert Compose(WEB).project_name == "web"
    assert Compose("name: shop\n" + WEB).project_name == "shop"


def test_compose_names_a_project_as_on_the_command_line_until_it_runs() -> None:
    # Never run, or stopped with down: no -p, so compose names it from the file's name, the
    # .env or the folder, as `docker compose up` at the host does, not by its first service.
    never = Project(path="/opt/stacks/web/compose.yaml", name="web-app")
    assert never.compose_args() == "-f /opt/stacks/web/compose.yaml"
    # Running: by the name Docker runs it as, whatever that is, to reach its containers.
    running = Project(path="/opt/stacks/web/compose.yaml", name="web-app", docker_name="other")
    assert running.compose_args() == "-f /opt/stacks/web/compose.yaml -p other"
    # Created again: down by that name, up as on the command line.
    assert running.compose_args(running=False) == "-f /opt/stacks/web/compose.yaml"


def test_the_start_order_is_drawn_only_with_dependencies() -> None:
    from majakka.core.plugins import Diagram, Table
    from majakka.plugins.docker.state import HostState, ProjectView

    host = Host(id="t1", name="t1", connection=Connection(address="t1.example.lan"))
    project = Project(path="/opt/web/compose.yaml")

    def blocks(text: str) -> list[type]:
        view = ProjectView(project=project, read_at=NOW, text=text, compose=Compose(text))
        state = HostState(address="t1.example.lan", read_at=NOW)
        return [type(b) for b in pages.services(host, project, view, state, None).blocks]

    assert blocks(WEB)[:2] == [Diagram, Table]
    # No service depends on another: they all start together, and the table is enough.
    alone = WEB.replace("    depends_on:\n      - db\n", "")
    assert Diagram not in blocks(alone) and Table in blocks(alone)


def test_times_are_rounded_as_people_say_them() -> None:
    from datetime import timedelta

    def ago(**delta: float) -> str:
        return pages.relative(NOW - timedelta(**delta), NOW)

    assert ago(seconds=20) == "less than a minute"
    assert ago(minutes=1) == "1 min" and ago(minutes=90) == "90 mins"
    assert ago(minutes=100) == "2 hours" and ago(hours=1, minutes=40) == "2 hours"
    assert ago(hours=30) == "30 hours" and ago(days=3) == "3 days" and ago(days=1.6) == "2 days"


def test_changes_keep_comments_and_indentation() -> None:
    c = Compose(WEB)
    c.set_name("stack")
    c.set_image("web", "nginx:1.27")
    c.set_items("web", "ports", ["443:443"])
    c.set_items("web", "volumes", ["./html:/usr/share/nginx/html:ro"])
    c.set_env("web", "FLAG", "yes")
    c.set_env("db", "POSTGRES_PASSWORD", "${DB_PASSWORD}")
    c.set_value("db", "restart", "no")
    out = c.dump()
    assert out.startswith("# The web stack\nname: stack\n")  # the header stays on top
    assert "image: nginx:1.27   # pinned" in out
    assert '      - "443:443"' in out and "8080:80" not in out
    assert 'FLAG: "yes"' in out  # yes would be true for YAML 1.1
    assert "- POSTGRES_PASSWORD=${DB_PASSWORD}" in out  # the list stays a list
    assert '    image: postgres\n    restart: "no"\n' in out
    assert Compose(out).service("web").volumes == ["./html:/usr/share/nginx/html:ro"]
    c.remove_env("web", "FLAG")
    c.remove_env("web", "TZ")
    assert "environment" not in c.services["web"]


def test_ports_and_mounts_that_stay_are_not_touched() -> None:
    c = Compose(
        """services:
  web:
    image: nginx
    ports:
      - "80:80"  # plain
      - target: 443
        published: "443"
        mode: host
      - ${PORT}:81  # for later
      - "82:82"
"""
    )
    assert c.service("web").ports == ["80:80", "443:443", "${PORT}:81", "82:82"]
    before = c.dump()
    c.set_items("web", "ports", c.service("web").ports)
    assert c.dump() == before
    c.set_items("web", "ports", ["8080:80", "443:443", "${PORT}:81", "83:83", "84:84"])
    out = c.dump()
    assert "mode: host" in out and "# for later" in out
    assert c.service("web").ports == ["8080:80", "443:443", "${PORT}:81", "83:83", "84:84"]
    c.set_items("web", "ports", ["${PORT}:81"])
    assert c.service("web").ports == ["${PORT}:81"]
    c.set_items("web", "ports", [])
    assert "ports" not in c.dump()


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("set_name", ("Not Valid",)),
        ("set_items", ("web", "ports", ["99999:80"])),
        ("check_item", ("web", "ports", "80;rm -rf /")),
        ("set_items", ("web", "volumes", ["relative/only"])),
        ("set_env", ("web", "1BAD", "x")),
        ("set_env", ("web", "OK", "two\nlines")),
        ("set_value", ("web", "restart", "sometimes")),
        ("set_image", ("web", "nginx latest")),
        ("set_image", ("nope", "nginx")),
    ],
)
def test_changes_that_are_not_valid_are_refused(method: str, args: tuple[str, ...]) -> None:
    with pytest.raises(ComposeError):
        getattr(Compose(WEB), method)(*args)


@pytest.mark.parametrize("text", ["", "- a\n", "services: []\n", "a: [\n", "services: {}\n"])
def test_what_is_not_a_compose_file_is_refused(text: str) -> None:
    with pytest.raises(ComposeError):
        Compose(text)


def test_images_split_into_repository_tag_and_digest() -> None:
    assert split_image("nginx") == ("nginx", "", "")
    assert split_image("registry.example.lan:5000/team/app:1.2") == (
        "registry.example.lan:5000/team/app",
        "1.2",
        "",
    )
    assert split_image("nginx:1.25@sha256:abc") == ("nginx", "1.25", "sha256:abc")


# ------------------------------------------------------------------ env files
def test_env_files_change_one_line_and_keep_the_rest() -> None:
    env = EnvFile('# settings\nTZ=UTC\nexport NAME="my app" # comment\n\nDB_PASSWORD=x\n')
    assert [(v.key, v.value) for v in env.variables] == [
        ("TZ", "UTC"),
        ("NAME", "my app"),
        ("DB_PASSWORD", "x"),
    ]
    env.set("TZ", "Europe/Helsinki")
    env.set("NEW", "has spaces & $dollar")
    env.remove("DB_PASSWORD")
    assert env.dump() == (
        '# settings\nTZ=Europe/Helsinki\nexport NAME="my app" # comment\n\n'
        'NEW="has spaces & \\$dollar"\n'
    )
    with pytest.raises(ComposeError):
        env.remove("DB_PASSWORD")
    assert masked("DB_PASSWORD", "secret") == "••••••" and masked("TZ", "UTC") == "UTC"
    assert masked("RADIUS_AUTH_PORT", "1812") == "1812"  # AUTH alone does not make a secret
    assert masked("AUTH_TOKEN", "secret") == "••••••"


# ------------------------------------------------------------------ best practice
def test_findings_say_what_could_be_better() -> None:
    found = findings(Compose('version: "3"\n' + WEB))
    texts = [(f.level, f.service, f.text.split(":")[0].split(" ")[0]) for f in found]
    assert (Level.LAYOUT, "", "The") in texts  # version
    assert any(f.service == "db" and "no fixed version" in f.text for f in found)
    assert any(f.service == "db" and "POSTGRES_PASSWORD is written" in f.text for f in found)
    assert any(f.service == "web" and "healthcheck" in f.text for f in found)
    assert not any(f.service == "web" and "fixed version" in f.text for f in found)


def test_the_standard_layout_changes_how_it_looks_not_what_it_does() -> None:
    text = 'version: "3"\nx-base: &base\n  restart: always\n' + WEB.replace(
        "  db:\n", "  db:\n    <<: *base\n"
    ).replace('      - "8080:80"', "      - 8080:80")
    new, changes = standardize(Compose(text), "web")
    out = new.dump()
    assert "version" not in out and out.count("name: web") == 1
    assert '      - "8080:80"' in out
    assert "POSTGRES_PASSWORD: hunter2" in out
    assert "# pinned" in out and "<<: *base" in out
    assert out.count("restart: always") == 1  # the merged key is not copied
    assert "Remove the obsolete version." in changes
    assert Compose(out).plain()["services"]["web"] == Compose(text).plain()["services"]["web"]
    again, more = standardize(new, "web")
    assert more == [] and again.dump() == out
    assert ("-", 'version: "3"') in line_changes(text, out)


# ------------------------------------------------------------------ reading a host
def _ps(*rows: tuple[str, ...]) -> str:
    assert all(len(r) == PS_FORMAT.count("\t") + 1 for r in rows)
    return "\n".join("\t".join(r) for r in rows)


OLD = "sha256:" + "d" * 64
CONTAINERS = _ps(
    (
        "a" * 64,
        "web-web-1",
        "nginx:1.25",
        "running",
        "Up 2 hours",
        "0.0.0.0:8080->80/tcp, :::8080->80/tcp",
        "web",
        "web",
        "/opt/web/compose.yaml",
        "2026-12-22",
    ),
    # Its image was pulled again since: docker ps names it by its id.
    ("b" * 64, "web-db-1", OLD, "exited", "Exited (1) 1 hour ago", "", "web", "db", "", ""),
    ("c" * 64, "scratch", "alpine", "running", "Up 5 minutes (unhealthy)", "", "", "", "", ""),
)
PROJECTS = json.dumps(
    [{"Name": "web", "Status": "running(1)", "ConfigFiles": "/opt/web/compose.yaml"}]
)
NGINX_DIGEST, POSTGRES_DIGEST = "sha256:" + "e" * 64, "sha256:" + "f" * 64
IMAGE_IDS = f"{'a' * 64} sha256:{'1' * 64}\n{'b' * 64} {OLD}\n{'c' * 64} sha256:{'3' * 64}"
DIGESTS = (
    f'sha256:{"1" * 64} ["nginx@{NGINX_DIGEST}"]\n'
    f'{OLD} ["postgres@{POSTGRES_DIGEST}"]\n'
    f"sha256:{'3' * 64} []"  # built on the host
)
READ = (
    f"@@version\n27.3.1\n@@compose\n2.29.7\n@@containers\n{CONTAINERS}\n"
    f"@@images\n{'b' * 64}\tpostgres\n@@image_ids\n{IMAGE_IDS}\n@@digests\n{DIGESTS}\n"
    f"@@projects\n{PROJECTS}\n"
    "@@files\n/opt/web/compose.yaml\n/opt/idle/docker-compose.yml\n@@end\n"
)


def test_a_host_is_read_from_what_docker_prints() -> None:
    state = parse(READ, "192.0.2.1", NOW)
    assert (state.version, state.compose) == ("27.3.1", "2.29.7")
    assert [c.name for c in state.standalone] == ["scratch"]
    web = next(c for c in state.containers if c.name == "web-web-1")
    assert (web.name, web.ports, web.running) == ("web-web-1", "8080->80/tcp", True)
    assert (web.image, web.outdated) == ("nginx:1.25", False)
    # Named by the name it was created with, and older than the image of that name now.
    db = next(c for c in state.containers if c.name == "web-db-1")
    assert (db.image, db.image_id, db.outdated) == ("postgres", OLD, True)
    # The digests that the registry gave the image each one runs; none for one built here.
    assert web.digests == [f"nginx@{NGINX_DIGEST}"]
    assert db.digests == [f"postgres@{POSTGRES_DIGEST}"]
    assert next(c for c in state.containers if c.name == "scratch").digests == []
    assert [(p.path, p.docker_name) for p in state.projects] == [
        ("/opt/idle/docker-compose.yml", ""),
        ("/opt/web/compose.yaml", "web"),
    ]
    with pytest.raises(RuntimeError, match="not installed"):
        parse("@@version\nsh: docker: not found\n@@end\n", "192.0.2.1", NOW)


INSPECT = [
    {
        "Name": "/web-web-1",
        "State": {"Status": "running"},
        "Config": {
            "Image": "nginx:1.25",
            "Env": ["TZ=UTC", "PATH=/usr/bin"],
            "Labels": {
                "com.docker.compose.service": "web",
                "com.docker.compose.config-hash": "old",
            },
        },
        "HostConfig": {
            "PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}]},
            "RestartPolicy": {"Name": "no"},
        },
        "Mounts": [],
    }
]
CONFIG = {
    "services": {
        "web": {
            "image": "nginx:1.27",
            "ports": [{"target": 80, "published": "8080", "protocol": "tcp"}],
            "environment": {"TZ": "Europe/Helsinki"},
        },
        "db": {"image": "postgres", "environment": {"POSTGRES_PASSWORD": "hunter2"}},
    }
}


def _project_output(
    text: str, dotenv: str | None = "TZ=UTC\n", shell: dict[str, str] | None = None
) -> str:
    b64 = base64.b64encode(text.encode()).decode()
    env = base64.b64encode(dotenv.encode()).decode() if dotenv is not None else ""
    set_here = "".join(
        f"{k} {base64.b64encode(v.encode()).decode()}\n" for k, v in (shell or {}).items()
    )
    return (
        f"@@compose\n{b64}\n@@dotenv\n{env}\n@@shell\n{set_here}"
        f"@@config\n{json.dumps(CONFIG)}\n"
        f"@@hash\nweb new\ndb x\n@@inspect\n{json.dumps(INSPECT)}\n@@end\n"
    )


def test_running_and_compose_file_are_compared_setting_by_setting() -> None:
    project = Project(
        path="/opt/web/compose.yaml", files=["/opt/web/compose.yaml"], docker_name="web"
    )
    view = parse_project(_project_output(WEB), project, NOW)
    assert view.compose is not None and view.dotenv is not None
    rows = {(d.service, d.setting): d for d in differences(view)}
    assert not rows[("web", "Image")].same
    assert rows[("web", "Ports")].same
    assert not rows[("web", "Configuration")].same
    assert rows[("web", "Variable TZ")].running == "UTC"
    assert rows[("db", "Container")].running == "none"
    assert "label=com.docker.compose.project=web" in project_command(project)


@pytest.mark.parametrize(
    ("in_file", "running", "same"),
    [
        ("0.0.0.0", ["0.0.0.0"], True),
        ("::", ["::"], True),
        ("", [""], True),
        ("", ["0.0.0.0", "::"], True),
        ("0.0.0.0", [""], False),  # it still listens on IPv6 too
        ("127.0.0.1", ["0.0.0.0"], False),
    ],
)
def test_ports_are_compared_with_their_addresses(
    in_file: str, running: list[str], same: bool
) -> None:
    port = {"target": 80, "published": "8080", "protocol": "tcp", "host_ip": in_file}
    want = _wanted_ports({"ports": [port]})
    binds = [{"HostIp": ip, "HostPort": "8080"} for ip in running]
    container = {"HostConfig": {"PortBindings": {"80/tcp": binds}}}
    assert (_running_ports(container, want) == want) is same


def test_digests_say_if_a_tag_has_moved_on() -> None:
    assert registry.ref("nginx") == "docker.io/library/nginx:latest"
    assert registry.ref("lscr.io/linuxserver/plex:1.4") == "ghcr.io/linuxserver/plex:1.4"
    assert registry.ref(f"nginx@{NGINX_DIGEST}") is None  # pinned: it never moves on
    mine = [f"docker.io/library/nginx@{NGINX_DIGEST}", f"other/app@{POSTGRES_DIGEST}"]
    assert registry.same_image("nginx:1.25", mine, NGINX_DIGEST) is True
    assert registry.same_image("nginx:1.25", mine, POSTGRES_DIGEST) is False  # of another repo
    assert registry.same_image("myapp:dev", mine, NGINX_DIGEST) is None  # nothing to compare


class FakeRegistry:
    """Answers as Docker Hub does: a HEAD for a manifest wants a token first."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str, dict[str, str]]] = []

    def __call__(
        self, name: str, *, port: int = 443, headers: dict[str, str] | None = None
    ) -> FakeRegistry:
        self.name, self.headers = name, dict(headers or {})
        return self

    async def __aenter__(self) -> FakeRegistry:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def request(self, method: str, path: str, **kw: Any) -> ApiResponse:
        self.asked.append((self.name, method, path, self.headers))
        if self.name == "auth.docker.io":
            assert kw["params"] == {
                "service": "registry.docker.io",
                "scope": "repository:library/nginx:pull",
            }
            return ApiResponse(200, "OK", json.dumps({"token": "t0ken"}))
        if self.headers.get("Authorization") != "Bearer t0ken":
            challenge = (
                'Bearer realm="https://auth.docker.io/token",service="registry.docker.io",'
                'scope="repository:library/nginx:pull"'
            )
            return ApiResponse(401, "Unauthorized", "", {"www-authenticate": challenge})
        return ApiResponse(200, "OK", "", {"docker-content-digest": NGINX_DIGEST})


def test_the_digest_of_a_tag_comes_from_a_head_request(client: TestClient) -> None:
    fake = FakeRegistry()
    found = client.portal.call(REAL_DIGEST, fake, "nginx")  # type: ignore[union-attr]
    assert found == NGINX_DIGEST
    first, token, again = fake.asked
    assert first[:3] == ("registry-1.docker.io", "HEAD", "/v2/library/nginx/manifests/latest")
    # The lists of images for each platform first: Docker keeps their digest when it pulls.
    assert first[3]["Accept"].startswith("application/vnd.oci.image.index.v1+json")
    assert token[:2] == ("auth.docker.io", "GET")
    assert again[1] == "HEAD" and again[3]["Authorization"] == "Bearer t0ken"
    with pytest.raises(ValueError, match="pinned"):
        client.portal.call(REAL_DIGEST, fake, f"nginx@{NGINX_DIGEST}")  # type: ignore[union-attr]


class VersionRegistry(FakeRegistry):
    """Has a list for each platform, an image, and its labels, which it keeps elsewhere."""

    def __init__(self, notes: dict[str, str], labels: dict[str, str]) -> None:
        super().__init__()
        self.notes, self.labels = notes, labels

    async def request(self, method: str, path: str, **kw: Any) -> ApiResponse:
        if self.name == "cdn.example.com":
            self.asked.append((self.name, method, path, self.headers))
            return ApiResponse(200, "OK", json.dumps({"config": {"Labels": self.labels}}))
        r = await super().request(method, path, **kw)
        if r.status != 200 or self.name == "auth.docker.io":
            return r
        if "/blobs/" in path:
            return ApiResponse(307, "Moved", "", {"location": "https://cdn.example.com/x?sig=1"})
        if path.endswith("sha256:amd"):
            return ApiResponse(200, "OK", json.dumps({"config": {"digest": "sha256:cfg"}}))
        entries = [
            {"digest": "sha256:proof", "platform": {"os": "unknown", "architecture": "unknown"}},
            {"digest": "sha256:arm", "platform": {"os": "linux", "architecture": "arm64"}},
            {
                "digest": "sha256:amd",
                "platform": {"os": "linux", "architecture": "amd64"},
                "annotations": self.notes,
            },
        ]
        return ApiResponse(200, "OK", json.dumps({"manifests": entries}))


def test_the_version_of_an_image_comes_from_its_registry(client: TestClient) -> None:
    def version(fake: FakeRegistry) -> str:
        return client.portal.call(REAL_VERSION, fake, "nginx", NGINX_DIGEST)  # type: ignore[union-attr]

    fake = VersionRegistry({registry.VERSION: "1.31.11"}, {})
    assert version(fake) == "1.31.11"
    assert len(fake.asked) == 3 and fake.asked[-1][2].endswith(f"/manifests/{NGINX_DIGEST}")
    fake = VersionRegistry({}, {registry.VERSION: "2.0.1"})
    assert version(fake) == "2.0.1"
    # The token is not for the storage that the registry sends on to.
    assert fake.asked[-1][0] == "cdn.example.com" and "Authorization" not in fake.asked[-1][3]
    # None, the name of a branch, and the version of the Ubuntu below it.
    of_ubuntu = {registry.VERSION: "24.04", "org.opencontainers.image.ref.name": "ubuntu"}
    for labels in ({}, {registry.VERSION: "main"}, of_ubuntu):
        assert version(VersionRegistry({}, labels)) == ""


class MovingRegistry(FakeRegistry):
    """Sends the request on to a mirror, as registry.k8s.io does."""

    async def request(self, method: str, path: str, **kw: Any) -> ApiResponse:
        self.asked.append((self.name, method, path, self.headers))
        if self.name == "registry.k8s.io":
            where = "https://mirror.example.com/v2/pause/manifests/3.9?region=x"
            return ApiResponse(307, "Temporary Redirect", "", {"location": where})
        return ApiResponse(200, "OK", "", {"docker-content-digest": NGINX_DIGEST})


def test_the_digest_follows_a_registry_to_its_mirror(client: TestClient) -> None:
    fake = MovingRegistry()
    image = "registry.k8s.io/pause:3.9"
    assert client.portal.call(REAL_DIGEST, fake, image) == NGINX_DIGEST  # type: ignore[union-attr]
    assert [(a[0], a[2]) for a in fake.asked] == [
        ("registry.k8s.io", "/v2/pause/manifests/3.9"),
        ("mirror.example.com", "/v2/pause/manifests/3.9?region=x"),
    ]


def test_registries_and_versions() -> None:
    assert registry.where("nginx:1.25") == ("docker.io", "library/nginx")
    assert registry.where("lscr.io/linuxserver/plex") == ("ghcr.io", "linuxserver/plex")
    assert not registry.listed("registry.example.lan/app")
    assert registry.newest_first(["latest", "1.9", "1.10.1", "v2.0", "alpine"]) == [
        "v2.0",
        "1.10.1",
        "1.9",
        "latest",
        "alpine",
    ]


# ------------------------------------------------------------------ the plugin, with a fake host
class FakeDocker:
    """Answers the plugin's commands from a few files, and keeps what it ran."""

    def __init__(self) -> None:
        self.files: dict[str, str] = {"/opt/web/compose.yaml": WEB, "/opt/web/.env": "TZ=UTC\n"}
        self.ran: list[str] = []
        self.invalid = False
        self.git = CommandResult(0, "", "")  # what git pull answers
        self.as_root: list[str] = []

    async def __aenter__(self) -> FakeDocker:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        self.ran.append(command)
        if sudo:
            self.as_root.append(command)
        if "GIT_TERMINAL_PROMPT=0 git" in command:
            return self.git
        if "echo @@version" in command:
            return CommandResult(0, READ, "")
        if "aquasec/trivy" in command and "--image-src remote" in command:
            return CommandResult(0, NEWER_REPORT, "")  # the newer image: only zlib is left
        if "aquasec/trivy" in command:
            image = shlex.split(command)[-1]
            if image == "alpine":
                return CommandResult(1, "", "FATAL\tunable to find the image")
            return CommandResult(0, TRIVY_REPORT, "")
        if command.startswith("for f in"):
            paths = shlex.split(command.split(";")[0])[3:]
            out = "".join(
                f"@@file {p}\n{base64.b64encode(self.files[p].encode()).decode()}\n"
                for p in paths
                if p in self.files
            )
            return CommandResult(0, out + "@@end\n", "")
        if "echo @@compose" in command:
            path = shlex.split(command.split("base64 < ")[1].split("|")[0])[0]
            dotenv = self.files.get(path.replace("compose.yaml", ".env"), "")
            return CommandResult(0, _project_output(self.files[path], dotenv), "")
        if "echo @@taken" in command:
            folder = shlex.split(command.split("d=", 1)[1].split(";")[0])[0]
            there = any(f.startswith(f"{folder}/") for f in self.files)
            return CommandResult(0, "@@taken\n" if there else "@@made\n", "")
        if "|| exit 4" in command:
            path = shlex.split(command)[2]
            if path not in self.files:
                return CommandResult(4, "", "")
            return CommandResult(0, base64.b64encode(self.files[path].encode()).decode(), "")
        if "mktemp" in command:
            if self.invalid and "config -q" in command:
                return CommandResult(3, "@@invalid\n", "services.web: bad")
            data = dict(re.findall(r"""printf %s (\S+) \| base64 -d > "\$(\w+)\"""", command))
            targets = dict(re.findall(r"""cat "\$(\w+)" > ([^;\s]+)""", command))
            assert data and len(data) == len(targets)
            for content, name in data.items():
                self.files[targets[name]] = base64.b64decode(content).decode()
            return CommandResult(0, "", "")
        return CommandResult(0, "done\n", "")


@pytest.fixture
def docker(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    fake = FakeDocker()
    plugin = _plugin(client)

    async def open_(_: Any) -> FakeDocker:
        return fake

    monkeypatch.setattr(plugin.ctx.transports, "open", open_)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    client.portal.call(runtime.host_use.save_tag, "docker", "apt")  # type: ignore[union-attr]
    (t1,) = plugin.ctx.hosts()
    assert client.portal.call(plugin.run_action, "read", t1, {}).ok  # type: ignore[union-attr]
    return fake


def _plugin(client: TestClient) -> DockerPlugin:
    plugin = client.app.state.runtime.plugins.get("docker")  # type: ignore[attr-defined]
    assert isinstance(plugin, DockerPlugin)
    return plugin


def _t1(client: TestClient) -> Host:
    return _plugin(client).ctx.hosts()[0]


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/docker/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _host_drawer(client: TestClient) -> str:
    r = drawer_get(client, "/drawers/docker/host?host=t1")
    assert r.status_code == 200, r.text
    return r.text


def _press(client: TestClient, panel: str, action: str, **params: str) -> dict[str, Any]:
    """Press a button, and go on if it asks first, as its dialog does."""
    body = _press_once(client, panel, action, **params)
    return _press_once(client, panel, action, **params, confirmed="true") if "ask" in body else body


def _press_once(client: TestClient, panel: str, action: str, **params: str) -> dict[str, Any]:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    at = "drawers" if panel == "host" else "dashboard/panels"
    r: Response = client.post(f"/{at}/docker/{panel}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _settle(client: TestClient) -> None:
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]

    async def settle() -> None:
        for task in list(engine._tasks):
            await task

    client.portal.call(settle)  # type: ignore[union-attr]


def _edit(client: TestClient, **view: str) -> str:
    """The drawer of the project, as its pencil opens it."""
    r = drawer_get(client, f"/drawers/docker/project?{urlencode({**WHERE, **view})}")
    assert r.status_code == 200, r.text
    return r.text


def _save(client: TestClient, action: str = "edit", **fields: Any) -> dict[str, Any]:
    """Save the drawer of the project, with these fields changed."""
    found = re.search(r"&#34;seen&#34;: &#34;([0-9a-f]+)&#34;", _edit(client))
    assert found
    return _send(client, "project", action, **WHERE, seen=found[1], **fields)


def _send(client: TestClient, drawer: str, action: str, **fields: Any) -> dict[str, Any]:
    params = {k: v if isinstance(v, str) else json.dumps(v) for k, v in fields.items()}
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    r: Response = client.post(f"/drawers/docker/{drawer}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


WHERE = {"host": "t1", "path": "/opt/web/compose.yaml"}


def _widget(client: TestClient, widget: str) -> dict[str, Any]:
    """A widget of the page of the project, as the page asks for it."""
    params = {"page": "docker/pages/project", **WHERE}
    r = client.get(f"/dashboard/widgets/docker/{widget}", params=params)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _open_project(client: TestClient) -> None:
    """Read the project as its page does, and wait for it."""
    plugin = _plugin(client)
    project = plugin._state(_t1(client)).project(WHERE["path"])  # type: ignore[union-attr]
    client.portal.call(plugin._read_project, _t1(client), project)  # type: ignore[union-attr]


def test_the_main_page_lists_containers_and_projects(
    client: TestClient, docker: FakeDocker
) -> None:
    assert client.get("/plugins/docker").status_code == 200
    # At first every container; a menu next to the search chooses which.
    containers = _panel(client, "containers")
    assert "web-web-1" in containers and "scratch" in containers
    assert OLD not in containers
    assert "Runs an older image: postgres is now another one" in containers
    menu = re.search(r'<select data-filter="only" aria-label="Show">(.*?)</select>', containers)
    assert menu, containers
    choices = re.findall(r'<option value="(\w*)"( selected)?>([^<]+)</option>', menu[1])
    assert choices == [
        ("", " selected", "All containers (3)"),
        ("running", "", "Running (2)"),
        ("unhealthy", "", "Unhealthy (1)"),
        ("standalone", "", "Not in a project (1)"),
    ], choices
    unhealthy = _panel(client, "containers", only="unhealthy")
    assert "scratch" in unhealthy and "web-web-1" not in unhealthy
    standalone = _panel(client, "containers", only="standalone")
    assert "scratch" in standalone and "web-web-1" not in standalone
    # A click on the row of a project shows only its containers, and a second click all.
    projects = _panel(client, "projects")
    key = "/opt/web/compose.yaml on t1"
    assert f'data-choose="project" value="{key}" aria-pressed="false"' in projects
    assert 'class="link choose muted"' in projects
    only = _panel(client, "containers", project=key)
    assert "web-web-1" in only and "scratch" not in only and "Only the project web" in only
    assert "All containers (2)" in only
    chosen = _panel(client, "projects", project=key)
    assert 'data-choose="project" value="all" aria-pressed="true"' in chosen
    assert "web-db-1" not in _panel(client, "containers", only="running")
    projects = _panel(client, "projects")
    assert "/plugins/docker/pages/project?host=t1" in projects
    # web has no name in its file: an info icon says so. Its path is the folder, not the file.
    assert 'class="cell-info"' in projects and "has no name" in projects
    # On the second line of the host, below it and the buttons.
    assert '<span class="cell-below" title="/opt/web">/opt/web</span>' in projects
    assert "compose.yaml<" not in projects and "Project path" not in projects
    assert 'class="star"' in projects  # favorites
    # db has exited
    assert (
        '>Running services: web | <span class="cell-below-more">Stopped or exited services: db'
        in projects
    )
    # Project first, which it is sorted by until someone sorts it otherwise, then State.
    assert re.search(r'aria-sort="ascending"><button[^>]*data-sort="Project"', projects)
    titles = re.findall(r'data-sort="([^"]+)"', projects)
    assert titles[:5] == ["Project", "State", "Svcs", "Nets", "Vols"], titles
    assert "Add a compose file" not in projects
    # At first only the projects that run: idle is not running.
    assert "/opt/idle" not in projects
    assert 'data-filter="running" checked>Running (1)' in projects
    assert 'data-filter="stopped">Not running (1)' in projects
    stopped = _panel(client, "projects", running="false", stopped="true")
    assert "/opt/idle" in stopped and ">/opt/web<" not in stopped
    assert "Start (docker compose up -d)" in stopped
    both = _panel(client, "projects", stopped="true")
    assert "/opt/idle" in both and ">/opt/web<" in both
    # One power button each: down for web, which runs, and up for idle.
    assert both.count('data-action="up"') == 1 and both.count('data-action="down"') == 1
    none = _panel(client, "projects", running="false")
    assert "No project here is in the state" in none and 'data-filter="running"' in none
    # The rest of the table stays: its search and its columns, with the message in it.
    assert 'type="search"' in none and 'data-sort="Project"' in none
    assert "runs as" not in projects


def test_each_host_has_settings_in_its_details(client: TestClient, docker: FakeDocker) -> None:
    assert 'href="/hosts/t1/details?plugin=docker"' in _panel(client, "projects")
    assert "Container logs" in _panel(client, "host_settings", host="t1")
    form = _host_drawer(client)
    assert "/opt, /srv" in form and "Preferred project folder" in form
    assert 'data-field="skip_hidden" checked' in form
    body = _press(
        client,
        "host",
        "host_settings",
        host="t1",
        folders="/srv/stacks, /home/me/.stacks",
        skip_hidden="false",
        preferred="/srv/stacks",
    )
    assert body["ok"] and body["toast"]["job"], body
    _settle(client)
    read = next(c for c in reversed(docker.ran) if "echo @@version" in c)
    assert "for d in /srv/stacks /home/me/.stacks;" in read and "-prune" not in read
    assert "-maxdepth 2" in read
    form = _host_drawer(client)
    assert (
        "/srv/stacks, /home/me/.stacks" in form and 'data-field="skip_hidden" checked' not in form
    )
    for bad in ({"folders": "relative/path"}, {"folders": "/a", "preferred": "/x/../etc"}):
        body = _press(client, "host", "host_settings", host="t1", **bad)
        assert not body["ok"] and "full path" in str(body["errors"])


def test_rings_of_what_runs_by_host_filter_the_tables(
    client: TestClient, docker: FakeDocker
) -> None:
    for ring, count in (("projects_ring", 1), ("containers_ring", 2), ("standalone_ring", 1)):
        chart = re.search(r'data-chart="([^"]+)"', _panel(client, ring))
        assert chart, ring
        data = json.loads(unescape(chart[1]))
        assert (data["kind"], data["filter"], data["keys"]) == ("ring", "on", ["t1"])
        assert data["series"][0]["values"] == [count]
    plugin = _plugin(client)
    t1 = _t1(client)
    other = t1.model_copy(update={"id": "t2", "name": "t2.example.lan"})
    known = [(t1, plugin._state(t1)), (other, plugin._state(t1))]
    assert [h.id for h, _ in pages.chosen_hosts(known, {"on": "t2"})] == ["t2"]
    assert len(pages.chosen_hosts(known, {})) == 2
    assert len(pages.chosen_hosts(known, {"on": "gone"})) == 2  # not there any more: all
    assert "web-web-1" in _panel(client, "containers", on="t1", only="")


def test_all_panels_follow_all_filters(client: TestClient, docker: FakeDocker) -> None:
    plugin = _plugin(client)
    t1 = _t1(client)
    other = t1.model_copy(update={"id": "t2", "name": "t2.example.lan"})
    known = [(t1, plugin._state(t1)), (other, plugin._state(t1))]
    state = plugin._state(t1)
    assert state
    web = pages.project_key(t1, next(p for p in state.projects if p.docker_name == "web"))
    # A project chosen: only its host, and only its containers, in the other panels.
    scoped = pages.scope(known, {"project": web})
    assert [h.id for h, _ in scoped] == ["t1"]
    assert {c.project for _, s in scoped if s for c in s.containers} == {"web"}
    # But not in a panel that chooses projects itself: it still shows them all.
    assert len(pages.scope(known, {"project": web}, "project")) == 2
    assert len(pages.scope(known, {"project": "all"})) == 2  # a row clicked again: all
    # A host chosen narrows the CVE rings too; a container, the hosts and projects.
    assert [h.id for h, _ in pages.scope(known, {"on": "t2"}, "project")] == ["t2"]
    scoped = pages.scope(known, {"container": "web-web-1 on t2"})
    assert [h.id for h, _ in scoped] == ["t2"]
    assert [c.name for _, s in scoped if s for c in s.containers] == ["web-web-1"]
    # Every panel of the main page shares all of them, and says when others chose.
    main = [p for p in plugin.manifest.panels if not p.page and not p.per_host]
    assert all(p.shares == pages.FILTERS for p in main)
    assert "Only what is chosen in the other panels" in _panel(client, "hosts", project=web)
    assert "Only what is chosen in the other panels" in _panel(client, "projects", on="t1")


def test_each_place_of_a_ring_keeps_its_own_legend(client: TestClient, docker: FakeDocker) -> None:
    key = "docker/projects_ring"
    csrf = csrf_from(client, "/")
    assert client.post("/dashboard/add", data={"csrf": csrf, "panel": key}).status_code == 200

    def places(address: str) -> list[str]:
        """Each panel of a page, and whether its rings have their names on them. Not those in
        the list of panels to add."""
        text = re.sub(r"<template.*?</template>", "", client.get(address).text, flags=re.S)
        found = re.findall(r'<section class="panel"([^>]*)data-panel="([^"]+)"', text)
        return [
            f"{panel}{' on' if 'data-legend="on_ring"' in attrs else ''}" for attrs, panel in found
        ]

    def legend(page: str, place: int, value: str) -> int:
        data = {"csrf": csrf, "page": page, "place": place, "panel": key, "legend": value}
        return client.post("/dashboard/look", data=data).status_code

    on_page = places("/plugins/docker").index(key)
    on_dashboard = places("/").index(key)
    assert legend("docker", on_page, "on_ring") == 204
    assert f"{key} on" in places("/plugins/docker") and key in places("/")  # not on the dashboard
    assert legend("docker", on_page, "beside") == 204 and key in places("/plugins/docker")
    assert legend("_dashboard", on_dashboard, "on_ring") == 204
    assert f"{key} on" in places("/") and key in places("/plugins/docker")  # nor the other way
    assert legend("docker", on_page, "sideways") == 400
    assert legend("docker", on_page + 1, "on_ring") == 409  # moved meanwhile
    # The search bar of a table, hidden in one place only, with the same route.
    hosts = places("/plugins/docker").index("docker/hosts")

    def hide(page: str, place: int, value: str, panel: str = "docker/hosts") -> int:
        data = {"csrf": csrf, "page": page, "place": place, "panel": panel, "hide_tools": value}
        return client.post("/dashboard/look", data=data).status_code

    assert hide("docker", hosts, "true") == 204
    assert 'data-hide-tools data-panel="docker/hosts"' in client.get("/plugins/docker").text
    assert hide("docker", hosts, "false") == 204
    assert "data-hide-tools" not in client.get("/plugins/docker").text
    assert hide("docker", hosts, "maybe") == 400
    # Collapsed to its title bar, in one place only too. Its size is kept.
    data = {"csrf": csrf, "page": "docker", "place": hosts, "panel": "docker/hosts"}
    for value, there in (("true", True), ("false", False)):
        answer = client.post("/dashboard/look", data=data | {"collapsed": value})
        assert answer.status_code == 204
        page = client.get("/plugins/docker").text
        assert ('data-collapsed data-panel="docker/hosts"' in page) == there
        assert "data-collapsed" not in client.get("/").text
    data = {"csrf": csrf, "page": "docker", "place": hosts, "panel": "docker/hosts", "title": "x"}
    assert client.post("/dashboard/look", data=data).status_code == 409  # not a look
    # The button, hidden until the script finds a ring in the panel; never the title dialog.
    page = client.get("/plugins/docker").text
    assert 'class="panel-legend" hidden' in page and "Title and settings" not in page
    assert 'class="panel-search" hidden' in page


def test_the_hosts_table_filters_the_others_by_host(client: TestClient, docker: FakeDocker) -> None:
    table = _panel(client, "hosts")
    assert "t1.example.lan" in table and "Docker 27.3.1, Compose 2.29.7" in table  # below
    assert 'data-column="Docker"' not in table and 'data-group="CVEs"' in table
    assert 'data-action="scan"' in table and 'data-action="update"' in table
    assert "1 of 2" in table and "2 of 3" in table  # projects and containers that run
    assert "2 containers fail" in table and 'data-filter="show"' in table
    # A click on the row sets the same name as the rings; on the chosen host, it shows all again.
    assert 'data-choose="on" value="t1" aria-pressed="false"' in table
    chosen = _panel(client, "hosts", on="t1")
    assert "Only the host chosen" in chosen and 'value="all" aria-pressed="true"' in chosen
    assert "t1.example.lan" in _panel(client, "hosts", show="problems")  # its containers fail


def test_counts_of_a_project_and_the_info_of_a_cell() -> None:
    project = Project(path="/opt/web/compose.yaml")
    describe(project, WEB + "networks:\n  edge:\n")
    assert (len(project.services), project.networks, project.volumes) == (2, 1, 1)
    describe(project, WEB.replace("    depends_on:", "    networks: [edge]\n    depends_on:"))
    assert project.networks == 2  # edge, and default for db
    assert Cell(text="web", info="Advice").info == "Advice"
    with pytest.raises(ValueError, match="info"):
        Cell(text="web", info="Advice", dot=True, status=HealthStatus.OK)


def test_the_page_of_a_project(client: TestClient, docker: FakeDocker) -> None:
    _open_project(client)
    page = client.get("/plugins/docker/pages/project", params={**WHERE, "project": "web"})
    assert page.status_code == 200 and "Project" in page.text
    summary = _panel(client, "project", **WHERE)
    # The buttons in a row; below a line, the name with Update beside it. No
    # choice of how it starts: always up -d. How much runs, and the CVEs, are widgets.
    assert ">Running<" not in summary and ">Services<" not in summary and "Runs as" not in summary
    assert "/opt/web/compose.yaml on" not in summary and "Recreate the running" not in summary
    assert re.search(r'panel-buttons">.*?data-action="restart"', summary, re.S)
    for widget in ("running", "cves", "fixable"):  # on the page of a project at first
        assert f'data-widget="docker/{widget}"' in page.text
    assert _widget(client, "running") == {"value": 1, "href": None, "total": 2}
    assert 'data-widget="docker/running"' not in client.get("/plugins/docker").text
    # Nothing to fill in: that is in the drawer, from a button in the title bar.
    assert "<form" not in summary and "Released images (detected)" in summary
    assert summary.count('<hr class="block divider">') == 1 and "Start mode" not in summary
    assert "It has no name in its compose file yet" in summary
    assert "Volumes:</span> data</p>" in summary
    assert "drawer=%2Fdrawers%2Fdocker%2Fproject%3F" in page.text and "Edit project" in page.text
    services = _panel(client, "services", **WHERE)
    assert "nginx:1.25" in services and "service%3Ddb" in services  # its pencil
    # Boxes: the step in which compose starts each service, and its name. db starts first.
    assert "<span>1. db</span>" in services and "<span>2. web</span>" in services
    assert "Start order: the services on the left start first" in services
    drift = _panel(client, "drift", **WHERE)
    assert "nginx:1.27" in drift and "Different" in drift
    assert "hunter2" not in _panel(client, "drift", **WHERE, everything="true")
    # "Show what is the same" beside the search, in the row that is hidden at first.
    tools = drift[drift.index('class="table-tools"') :]
    assert tools.index('placeholder="Search"') < tools.index("Show what is the same")
    assert 'data-hide-tools data-panel="docker/drift"' in page.text
    assert 'data-hide-tools data-panel="docker/services"' not in page.text
    assert 'placeholder="Search"' in _panel(client, "services", **WHERE)
    # The file as it is, in a fixed-width font, or as compose resolves it; secrets hidden.
    raw = _panel(client, "file", **WHERE)
    assert 'data-own-subtitle="/opt/web/compose.yaml"' in raw  # the path after the title
    assert '<pre class="code">' in raw and "# pinned" in raw and "hunter2" not in raw
    assert 'data-filter="resolved">Resolved variables' in raw
    assert f"POSTGRES_PASSWORD={HIDDEN}" in raw
    resolved = _panel(client, "file", **WHERE, resolved="true")
    assert 'data-filter="resolved" checked' in resolved and "# pinned" in resolved
    assert f"POSTGRES_PASSWORD={HIDDEN}" in resolved and "hunter2" not in resolved
    lint = _panel(client, "lint", **WHERE)
    assert "Suggest a standard layout" in lint
    # Layout is not urgent: a list in grey, not a green check.
    assert 'role="img" title="Layout" aria-label="Layout"' in lint and 'circle cx="5"' in lint
    # Each row: the service, and below it all of the finding, wrapped.
    wraps = r'>db</a>.*?<div class="cell-wraps">[^<]+</div>'
    assert re.search(wraps, lint, re.S) and "<details" not in lint
    assert ">Finding<" not in lint
    variables = _panel(client, "variables", **WHERE)
    assert "TZ" in variables and "UTC" in variables


def test_a_project_that_was_not_found_is_not_read(client: TestClient, docker: FakeDocker) -> None:
    text = _panel(client, "services", host="t1", path="/etc/shadow")
    assert "no such project" in text
    assert not any("/etc/shadow" in c for c in docker.ran)
    other = "/drawers/docker/project?host=t1&path=/etc/shadow"
    assert "no such project" in drawer_get(client, other).text
    body = _send(client, "project", "edit", host="t1", path="/etc/shadow", seen="x")
    assert not body["ok"] and not any("/etc/shadow" in c for c in docker.ran)


def test_one_save_changes_all_of_a_project(client: TestClient, docker: FakeDocker) -> None:
    path = WHERE["path"]
    docker.files["/opt/web/.env"] = "# mine\nTZ=UTC\nDB_PASSWORD=s3cr3t\nOLD=1\n"
    _plugin(client)._tags["docker.io/library/nginx"] = (["1.27", "1.25"], datetime.now(UTC))
    form = _edit(client, service="db")
    assert ">1.27</option>" in form and "Another…" in form
    assert re.search(r'value="db" data-switch checked', form)
    assert "s3cr3t" not in form and "hunter2" not in form and "data-kept" in form
    assert _save(client)["toast"]["message"] == "Nothing to change."
    assert docker.files[path] == WEB and not any("mktemp" in c for c in docker.ran)

    fields: dict[str, Any] = {
        "name": "web",
        "type": "",
        "file0": [["TZ", "UTC"], ["DB_PASSWORD", None], ["NEW", "a b"]],
        "s0_image": "nginx",
        "s0_tag": "1.27",
        "s0_restart": "unless-stopped",
        "s0_container": "",
        "s0_ports": [["443:443"], ["8080:80"], [""]],
        "s0_mounts": [["./a:/a"]],
        "s0_env": [["TZ", "Europe/Helsinki"], ["FLAG", "yes"]],
        "s1_image": "postgres",
        "s1_tag": "",
        "s1_env": [["POSTGRES_PASSWORD", None]],
    }
    body = _save(client, **fields)
    change = {"name": "web", "detail": "nginx", "before": "1.25", "after": "1.27"}
    assert body["ask"]["changes"] == [change] and body["ask"]["options"] == []
    assert docker.files[path] == WEB  # nothing yet
    docker.ran.clear()
    body = _save(client, **fields, confirmed="true")
    assert body["ok"] and "Start (up) applies it" in body["toast"]["message"], body
    text = docker.files[path]
    assert text.startswith("# The web stack\nname: web\n")
    assert "image: nginx:1.27   # pinned" in text and "restart: unless-stopped" in text
    assert Compose(text).service("web").ports == ["443:443", "8080:80"]
    assert "- ./a:/a" in text and 'FLAG: "yes"' in text and "POSTGRES_PASSWORD=hunter2" in text
    env = docker.files["/opt/web/.env"]
    assert env == '# mine\nTZ=UTC\nDB_PASSWORD=s3cr3t\nNEW="a b"\n'
    # Both in one command, checked together before either is written, with copies of the old ones.
    (wrote,) = [c for c in docker.ran if "mktemp" in c]
    check = wrote.index('-f "$tmp" --env-file "$tmp1" -p web')
    assert check < wrote.index("config -q") < wrote.index('cat "$tmp" >')
    assert wrote.count("majakka-backup") == 2
    log = client.get("/logs", params={"kind": "activity"}).text
    assert "docker.edit" in log and "s3cr3t" not in log and "a b" not in log


def test_build_arguments_change_and_the_rest_of_the_build_stays() -> None:
    c = Compose(
        """services:
  demo:
    build:
      context: ./demo
      args:
        # The commit to build
        REF: abc
  short:
    build: ./short
  listed:
    build:
      context: .
      args:
        - REF=abc
  web:
    image: nginx
"""
    )
    c.set_build_arg("demo", "REF", "0123")
    c.set_build_arg("short", "REF", "abc")
    c.set_build_arg("listed", "REF", "def")
    out = c.dump()
    assert '        # The commit to build\n        REF: "0123"\n' in out
    assert "    build:\n      context: ./short\n      args:\n        REF: abc\n" in out
    assert "        - REF=def\n" in out
    c.remove_build_arg("listed", "REF")
    assert c.services["listed"]["build"] == {"context": "."}
    with pytest.raises(ComposeError, match="not built"):
        c.set_build_arg("web", "REF", "x")


@pytest.mark.parametrize(
    "other", ["build: *b", "build:\n      context: .\n      args: *a", "<<: *s"]
)
def test_build_arguments_that_services_share_are_not_changed(other: str) -> None:
    text = f"""services:
  one: &s
    build: &b
      context: .
      args: &a
        REF: abc
  two:
    {other}
"""
    c = Compose(text)
    for service in ("one", "two"):
        with pytest.raises(ComposeError, match="share"):
            c.set_build_arg(service, "REF", "def")
    assert c.dump() == Compose(text).dump()


def test_edit_build_arguments(client: TestClient, docker: FakeDocker) -> None:
    assert "Build arguments" not in _edit(client)  # nothing is built
    path = WHERE["path"]
    docker.files[path] = WEB.replace(
        "    image: nginx:1.25   # pinned\n",
        "    build:\n      context: ./web\n      args:\n        REF: abc  # commit\n"
        "        API_TOKEN: s3cr3t\n",
    )
    form = _edit(client)
    assert "Build arguments" in form and 'data-rows="s0_args"' in form
    assert 'data-rows="s1_args"' not in form and "s3cr3t" not in form
    body = _save(client, s0_args=[["REF", "def"], ["REF", "x"], ["1BAD", "x"]])
    assert body["errors"].keys() == {"s0_args.1", "s0_args.2"}
    args = [["REF", "def"], ["API_TOKEN", None], ["DEBUG", "yes"]]
    body = _save(client, s0_args=args, confirmed="true")
    assert body["ok"], body
    text = docker.files[path]
    assert "        REF: def  # commit\n        API_TOKEN: s3cr3t\n" in text
    assert '        DEBUG: "yes"\n' in text
    body = _save(client, "edit_up", s0_args=[["REF", "123"]], confirmed="true")
    assert body["ok"] and body["toast"]["job"], body
    _settle(client)
    assert "API_TOKEN" not in docker.files[path]
    assert any("up -d --build" in c for c in docker.ran)


SECTIONS = """x-build: &build
  context: .
  args:
    # The commit to build
    APP_REF: abc-dirty
x-app: &app
  image: "app:1"
  init: true
  retries: 3
  environment:
    - TZ=UTC
    - DB_PASSWORD=s3cr3t
x-command: &command serve
x-mounts: &mounts
  - ./data:/data
x-both: &both
  <<: *app
  restart: always
services:
  web:
    <<: *app
    build: *build
    command: *command
    volumes: *mounts
  worker:
    <<: *both
    build: *build
  db:
    image: postgres:16
"""


def test_the_shared_sections_of_a_file() -> None:
    c = Compose(SECTIONS)
    found = {s.title: s for s in c.shared()}
    assert list(found) == [
        "Shared values",
        "x-build",
        "x-build / args",
        "x-app",
        "x-app / environment",
        "x-mounts",
        "x-both",
    ]
    assert found["x-build / args"].used_by == ["web", "worker"]
    assert found["x-app"].used_by == ["web", "worker"] and found["x-mounts"].used_by == ["web"]
    assert found["x-both"].items == [("restart", "always")]  # not what it merges
    c.set_shared(("x-build", "args"), "APP_REF", "0123456")
    c.set_shared(("x-app",), "image", "app:2")
    c.set_shared(("x-app",), "init", "false")
    c.set_shared(("x-app",), "retries", "4")
    c.set_shared(("x-app", "environment"), "TZ", "Europe/Helsinki")
    c.set_shared((), "x-command", "work")
    c.set_shared_list(("x-mounts",), ["./data:/data", "./more:/more"])
    c.set_shared(("x-both",), "image", "app:3")  # in place of what it merges
    expected = SECTIONS
    for old, new in (
        ("abc-dirty", '"0123456"'),  # a number for YAML, without quotes
        ("app:1", "app:2"),
        ("init: true", "init: false"),
        ("retries: 3", "retries: 4"),
        ("TZ=UTC", "TZ=Europe/Helsinki"),
        ("&command serve", "&command work"),
        ("  - ./data:/data\n", "  - ./data:/data\n  - ./more:/more\n"),
        ("  restart: always\n", '  restart: always\n  image: "app:3"\n'),
    ):
        assert old in expected
        expected = expected.replace(old, new)
    assert c.dump() == Compose(expected).dump()
    after = Compose(c.dump())
    assert after.service("web").image == "app:2" and after.service("worker").image == "app:3"
    assert after.service("web").command == "work"
    with pytest.raises(ComposeError, match="Change them in x-build / args"):
        c.set_build_arg("web", "APP_REF", "x")
    for path, key in ((("x-build",), "args"), (("x-app",), "a b"), ((), "command")):
        with pytest.raises(ComposeError):
            c.set_shared(path, key, "x")


def test_edit_shared_sections(client: TestClient, docker: FakeDocker) -> None:
    assert "x-" not in "".join(re.findall(r"<legend>.*?</legend>", _edit(client)))
    path = WHERE["path"]
    docker.files[path] = SECTIONS
    form = _edit(client)
    assert "x-build / args" in form and "Shared by web, worker." in form
    assert "abc-dirty" in form and "s3cr3t" not in form
    assert _save(client, x2=[["a b", "x"]])["errors"].keys() == {"x2.0"}
    assert docker.files[path] == SECTIONS
    body = _save(client, x2=[["APP_REF", "def"]], x4=[["TZ", "UTC"], ["DB_PASSWORD", None]])
    if body.get("ask"):
        fields = {"x2": [["APP_REF", "def"]], "x4": [["TZ", "UTC"], ["DB_PASSWORD", None]]}
        body = _save(client, **fields, confirmed="true")
    assert body["ok"], body
    assert docker.files[path] == SECTIONS.replace("abc-dirty", "def")
    # The versions of the services that use a section are compared too.
    asked = _save(client, x3=[["image", "app:2"], ["init", "true"], ["retries", "3"]])
    assert "app" in json.dumps(asked["ask"]) and "app:1" in docker.files[path]


def test_git_pull_for_a_project_that_builds(client: TestClient, docker: FakeDocker) -> None:
    _open_project(client)
    assert 'data-action="git_pull"' not in _panel(client, "project", **WHERE)
    assert _save(client, type="build")["ok"]  # set to it, though its file builds nothing
    shown = _panel(client, "project", **WHERE)
    button = re.search(r'<button[^>]*data-action="git_pull".*?</button>', shown, re.S)
    assert button and button[0].endswith("</svg>Pull</button>"), shown
    assert _save(client, type="release")["ok"]
    assert 'data-action="git_pull"' not in _panel(client, "project", **WHERE)

    docker.git = CommandResult(0, "Updating a1b2c3d..d4e5f6a\nFast-forward\n", "")
    body = _press(client, "project", "git_pull", **WHERE)
    assert body["ok"] and body["toast"]["job"]
    _settle(client)
    (command,) = docker.as_root
    assert command.startswith("cd /opt/web && ") and command.endswith(" pull --ff-only")

    def pull() -> Any:
        given = {"project": WHERE["path"]}
        return client.portal.call(_plugin(client).run_action, "git_pull", _t1(client), given)  # type: ignore[union-attr]

    assert "a1b2c3d to d4e5f6a" in pull().message
    docker.git = CommandResult(0, "Already up to date.\n", "")
    assert pull().message.endswith("is up to date.")
    # Why it failed, without the token in the address of the repository.
    said = "hint: x\nfatal: unable to access 'https://me:t0ken@git.example.com/x/': no\n"
    docker.git = CommandResult(128, "", said)
    failed = pull()
    assert not failed.ok and "https://git.example.com/x/" in failed.message
    assert "t0ken" not in failed.message + failed.output


def test_what_is_wrong_is_said_at_the_field(client: TestClient, docker: FakeDocker) -> None:
    body = _save(
        client,
        name="Not Valid",
        file0=[["TZ", "UTC"], ["TZ", "x"], ["1BAD", "x"], ["RENAMED_KEY", None]],
        s0_image="",
        s0_tag="1.27",
        s0_ports=[["8080:80"], ["nope"], ["8080:80"]],
        s1_env=[["", "x"]],
    )
    assert not body["ok"] and body["errors"].keys() == {
        *("name", "file0.1", "file0.2", "file0.3", "s0_image", "s0_ports.1", "s0_ports.2"),
        "s1_env.0",
    }
    assert docker.files[WHERE["path"]] == WEB
    docker.invalid = True
    body = _save(client, s0_mounts=[["./a:/a"]])
    assert not body["ok"] and "nothing was written" in body["message"]
    docker.invalid = False
    body = _send(client, "project", "edit", **WHERE, seen="0" * 64, name="shop")
    assert not body["ok"] and "changed on the host" in body["message"]
    assert docker.files[WHERE["path"]] == WEB


def test_save_and_recreate(client: TestClient, docker: FakeDocker) -> None:
    body = _save(client, "edit_up", s0_tag="1.28", s0_image="nginx")
    assert {"1.25", "1.28"} <= {x for c in body["ask"]["changes"] for x in c.values()}
    assert docker.files[WHERE["path"]] == WEB
    body = _save(client, "edit_up", s0_tag="1.28", s0_image="nginx", confirmed="true")
    assert body["ok"] and body["toast"]["job"]
    _settle(client)
    assert "nginx:1.28" in docker.files[WHERE["path"]]
    assert any("-p web up -d" in c for c in docker.ran)

    docker.ran.clear()
    ask = _save(client, "edit_up", name="shop")["ask"]
    assert "under that name" in ask["text"] and "new, empty volumes" in ask["text"]
    body = _save(client, "edit_up", name="shop", confirmed="true")
    assert body["ok"] and "project=shop" in body["href"]
    _settle(client)
    assert "\nname: shop\n" in docker.files[WHERE["path"]]
    # Down under its old name, and up without -p: compose takes the new one from the file.
    restart = "-p web down && docker compose -f /opt/web/compose.yaml up -d"
    assert any(restart in c for c in docker.ran)


NEW = {
    "host": "t1",
    "name": "wiki",
    "service": "app",
    "s0_image": "example/wiki",
    "s0_tag": "25.12",
    "s0_restart": "unless-stopped",
    "s0_ports": [["6875:80"]],
    "s0_mounts": [["./config:/config"], ["data:/data"]],
    "s0_env": [["DB_PASS", "${DB_PASS}"]],
    "file0": [["DB_PASS", "s3cr3t"]],
}


def test_add_a_project(client: TestClient, docker: FakeDocker) -> None:
    assert "Add Project" in client.get("/plugins/docker").text
    form = drawer_get(client, "/drawers/docker/add_project").text
    assert 'data-field="host"' in form and "Save and start" in form
    body = _send(client, "add_project", "create", **NEW, folder="/opt/stacks/wiki")
    assert body["ok"], body
    assert body["href"].startswith("/plugins/docker/pages/project?")
    assert (
        docker.files["/opt/stacks/wiki/compose.yaml"]
        == """name: wiki
services:
  app:
    image: example/wiki:25.12
    restart: unless-stopped
    ports:
      - "6875:80"
    volumes:
      - ./config:/config
      - data:/data
    environment:
      DB_PASS: "${DB_PASS}"
volumes:
  data:
"""
    )
    assert docker.files["/opt/stacks/wiki/.env"] == "DB_PASS=s3cr3t\n"
    # Not in a folder that is looked through: its path is remembered.
    added = client.portal.call(_plugin(client)._added)  # type: ignore[union-attr]
    assert added == {"t1": ["/opt/stacks/wiki/compose.yaml"]}

    body = _send(client, "add_project", "create_up", **{**NEW, "name": "more"})
    assert body["ok"] and body["toast"]["job"]
    assert "/opt/more/compose.yaml" in docker.files  # the first folder of the host
    _settle(client)
    assert any("docker compose -f /opt/more/compose.yaml up -d" in c for c in docker.ran)


def test_a_project_that_cannot_be_added(client: TestClient, docker: FakeDocker) -> None:
    files = dict(docker.files)
    for fields, wrong in (
        ({"name": "Not Valid"}, {"name"}),
        ({"service": "a b", "s0_image": ""}, {"service", "s0_image"}),
        ({"folder": "opt/x"}, {"folder"}),
        ({"folder": "/opt/../etc/x"}, {"folder"}),
        ({"folder": "/opt/web"}, {"folder"}),  # it has one
        ({"host": "nope"}, {"host"}),
        ({"s0_ports": [["x"]], "file0": [["1", "x"]]}, {"s0_ports.0", "file0.0"}),
    ):
        body = _send(client, "add_project", "create", **{**NEW, **fields})
        assert not body["ok"] and body["errors"].keys() == wrong, body
    docker.invalid = True
    body = _send(client, "add_project", "create", **NEW)
    assert not body["ok"] and "nothing was written" in body["message"]
    assert docker.ran[-1] == "rmdir /opt/wiki"  # which it made
    assert docker.files == files


def test_the_standard_layout_is_shown_first_and_applied_on_request(
    client: TestClient, docker: FakeDocker
) -> None:
    _open_project(client)
    body = _press(client, "lint", "layout", **WHERE)
    assert body["href"].startswith("/plugins/docker/pages/layout?")
    shown = _panel(client, "layout", **WHERE)
    assert "What changes" in shown and "Apply" in shown
    # Both files, whole, side by side, with what changes marked as a diff marks it.
    assert '<table class="diff">' in shown and ">Now<" in shown
    assert ">In the standard layout<" in shown
    assert '<tr class="removed">' in shown or '<tr class="changed">' in shown
    assert "unchanged line" not in shown and "hunter2" not in shown
    hash_ = re.search(r"&#34;hash&#34;: &#34;([0-9a-f]+)&#34;", shown)
    assert hash_, shown
    body = _press(client, "layout", "apply_layout", **WHERE, hash="0" * 16)
    assert not body["ok"] and "changed since" in body["toast"]["message"]
    body = _press(client, "layout", "apply_layout", **WHERE, hash=hash_[1])
    assert body["ok"], body
    assert docker.files["/opt/web/compose.yaml"].startswith("# The web stack\nname: web\n")


def test_buttons_start_jobs(client: TestClient, docker: FakeDocker) -> None:
    # A container of a project stops with compose, by its service; others with docker.
    body = _press(client, "containers", "stop", selected="web-web-1 on t1\nscratch on t1")
    assert body["ok"] and body["toast"]["job"]
    body = _press(client, "projects", "pull", **WHERE)
    assert body["ok"]
    _settle(client)
    given = {"project": WHERE["path"], "name": "shop", "recreate": True}  # as in a workflow
    assert client.portal.call(_plugin(client).run_action, "rename", _t1(client), given).ok  # type: ignore[union-attr]
    ran = "\n".join(docker.ran)
    assert "docker compose -f /opt/web/compose.yaml -p web stop web && docker stop scratch" in ran
    assert "docker stop web-web-1" not in ran
    assert "docker compose -f /opt/web/compose.yaml -p web pull" in ran
    # Up again without -p: compose takes the new name from the file, as at the host.
    assert "-p web down" in ran and "-f /opt/web/compose.yaml up -d" in ran
    assert "\nname: shop\n" in docker.files["/opt/web/compose.yaml"]
    # Always in the background; a restart creates the containers again.
    assert _press(client, "projects", "up", **WHERE)["ok"]
    assert _press(client, "project", "restart", **WHERE)["ok"]
    assert _press(client, "projects", "restart", **WHERE)["ok"]  # also in its row
    _settle(client)
    assert not any(c.endswith(" up 2>&1") for c in docker.ran)
    restart = "-p web down && docker compose -f /opt/web/compose.yaml up -d"
    assert any(restart in c for c in docker.ran)
    body = _press(client, "containers", "logs", selected="scratch on t1")
    assert body["ok"]
    body = _press(client, "containers", "remove", selected="x; rm -rf / on t1")
    assert not body["ok"]


def test_readers_see_the_pages_but_cannot_change_anything(
    client: TestClient, docker: FakeDocker
) -> None:
    from conftest import READER_PASSWORD, login

    client.post("/logout", data={"csrf": csrf_from(client, "/hosts")})
    login(client, "reader", READER_PASSWORD)
    assert "web-web-1" in _panel(client, "containers", only="")
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(WHERE)}
    r = client.post("/dashboard/panels/docker/projects/actions/up", data=data)
    assert r.status_code == 403
    assert "drawer" not in _panel(client, "projects") + _panel(client, "services", **WHERE)
    assert drawer_get(client, "/drawers/docker/add_project").status_code == 403


# ---------------------------------------------------------------------- CVEs
TRIVY_REPORT = json.dumps(
    {
        "SchemaVersion": 2,
        "Results": [
            {
                "Target": "nginx:1.25 (debian 12.5)",
                "Class": "os-pkgs",
                "Type": "debian",
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": "CVE-2024-0001",
                        "PkgName": "openssl",
                        "InstalledVersion": "3.0.11-1",
                        "FixedVersion": "3.0.13-1",
                        "Severity": "CRITICAL",
                        "SeveritySource": "debian",
                        "Title": "openssl: a hole",
                        "CVSS": {"nvd": {"V3Score": 9.8}},
                    },
                    {
                        "VulnerabilityID": "CVE-2024-0002",
                        "PkgName": "zlib",
                        "InstalledVersion": "1.2.13",
                        "Severity": "LOW",
                    },
                    # The same again, as from another layer: counted once.
                    {
                        "VulnerabilityID": "CVE-2024-0002",
                        "PkgName": "zlib",
                        "InstalledVersion": "1.2.13",
                        "Severity": "LOW",
                    },
                ],
            },
            {
                "Target": "app/requirements.txt",
                "Class": "lang-pkgs",
                "Type": "pip",
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": "GHSA-aaaa-bbbb-cccc",
                        "PkgName": "requests",
                        "InstalledVersion": "2.0.0",
                        "FixedVersion": "2.32.0",
                        "Severity": "HIGH",
                        "CVSS": {"ghsa": {"V3Score": 7.5}},
                    }
                ],
            },
            {"Target": "Node.js", "Class": "lang-pkgs", "Type": "node-pkg"},  # nothing found
        ],
    }
)


def test_exposed_ports_are_the_published_ones_by_protocol() -> None:
    ports = (
        "0.0.0.0:8443->443/tcp, :::8443->443/tcp, 0.0.0.0:80->80/tcp, [::]:80->80/tcp, "
        "127.0.0.1:5000-5002->5000-5002/tcp, 53/udp, 0.0.0.0:53->53/udp, 9000/tcp, 8080->80/tcp"
    )
    assert pages.exposed_ports(ports) == {"tcp": ["80", "5000-5002", "8080", "8443"], "udp": ["53"]}
    assert pages.exposed_ports("5432/tcp") == {}  # only to other containers
    assert pages.exposed_ports("") == {}
    many = pages._exposed(ports)
    assert isinstance(many, Links)  # the first, "4 more", and all on hover
    assert [link.text for link in many.links][:2] == ["80/tcp", "5000-5002/tcp"]
    assert many.shown == 1 and many.fit and many.sort == 80
    assert many.tooltip == "80/tcp, 5000-5002/tcp, 8080/tcp, 8443/tcp, 53/udp"
    two = pages._exposed("0.0.0.0:9301->9301/tcp, 0.0.0.0:1812->1812/udp")
    assert isinstance(two, Links) and two.fit and two.shown == 1  # all, while there is room
    assert [link.text for link in two.links] == ["9301/tcp", "1812/udp"]
    assert isinstance(pages._exposed("5432/tcp"), Cell)  # nothing published: empty


NEWER_REPORT = json.dumps(
    {
        "Results": [
            {
                "Type": "debian",
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": "CVE-2024-0002",
                        "PkgName": "zlib",
                        "InstalledVersion": "1.2.13",
                        "Severity": "LOW",
                    }
                ],
            }
        ]
    }
)


def test_the_newest_tag_in_the_same_line() -> None:
    tags = ["latest", "1.28.0", "1.27.4-alpine3.20", "1.27.4", "1.27.5-rc1", "2.0.0", "16", "16.4"]
    assert registry.newest_in_line("1.27.1-alpine3.19", tags) == "1.27.4-alpine3.20"
    assert registry.newest_in_line("1.27.1", tags) == "1.28.0"  # not 2.0.0, nor the rc
    assert registry.newest_in_line("1.28.0", tags) is None  # it is the newest
    assert registry.newest_in_line("latest", tags) is None  # it moves on itself
    assert registry.newest_in_line("16", tags) is None


def test_trivy_reports_are_read() -> None:
    scan = parse_scan("nginx:1.25", TRIVY_REPORT, datetime(2026, 12, 20, tzinfo=UTC))
    assert [(v.id, v.package, v.severity) for v in scan.found] == [
        ("CVE-2024-0001", "openssl", Severity.CRITICAL),
        ("CVE-2024-0002", "zlib", Severity.LOW),
        ("GHSA-aaaa-bbbb-cccc", "requests", Severity.HIGH),
    ]
    openssl, zlib, requests = scan.found
    assert openssl.score == 9.8 and openssl.fixed == "3.0.13-1" and openssl.kind == "debian"
    assert zlib.score is None and zlib.fixed == ""
    assert requests.score == 7.5 and requests.kind == "pip"  # a dependency, not of the OS
    assert scan.worst is Severity.CRITICAL
    assert parse_scan("x", json.dumps({"Results": None}), scan.at).worst is None
    with pytest.raises(ValueError):
        parse_scan("x", "FATAL no such image", scan.at)


def test_trivy_runs_on_the_host_with_the_docker_socket() -> None:
    command = scan_command("my app:1")
    assert command.startswith("docker run --rm -v /var/run/docker.sock:/var/run/docker.sock:ro")
    assert "-v majakka-trivy:/root/.cache/" in command and "aquasec/trivy:" in command
    assert "--format json --scanners vuln" in command and command.endswith("'my app:1'")


def test_settings_allow_and_schedule_scans() -> None:
    settings = check_settings("/opt", True, "")
    assert settings.scan and settings.schedule == "0 1 * * 0"  # Sundays at 01:00
    off = check_settings("/opt", True, "", scan=False, schedule=" 30  2 * * 6 ")
    assert not off.scan and off.schedule == "30 2 * * 6"
    with pytest.raises(ValueError, match="five fields"):
        check_settings("/opt", True, "", schedule="weekly")


def test_scans_find_cves_in_containers_and_projects(client: TestClient, docker: FakeDocker) -> None:
    plugin = _plugin(client)
    t1 = _t1(client)
    now = datetime.now(UTC)
    plugin._tags["docker.io/library/nginx"] = (["1.27", "1.25", "latest"], now)
    plugin._tags["docker.io/library/postgres"] = (["latest", "16"], now)
    # Not scanned yet: the column is empty, and the rings say so.
    assert "Not scanned yet" in _panel(client, "cves_by_project")
    result = client.portal.call(plugin.run_action, "scan", t1, {})
    assert result.ok, result.message
    # Three images: the older one by its id. alpine could not be scanned.
    scanned = [c for c in docker.ran if "aquasec/trivy" in c and "--image-src remote" not in c]
    assert len(scanned) == 3 and any(OLD in c for c in scanned)
    # And the image to move to, the newest of the same line, once, from its registry.
    newer = [c for c in docker.ran if "--image-src remote" in c]
    # postgres has no tag: latest, as it is now.
    assert [shlex.split(c)[-1] for c in newer] == ["nginx:1.27", "postgres:latest"]
    assert "3 CVE(s), 2 high or critical" in result.message and "alpine" in result.message
    containers = _panel(client, "containers")
    # CVEs that nginx:1.27 no longer has (openssl, requests) and the one it has too (zlib); how
    # severe, and what to do, in the tooltips.
    assert 'title="1 critical and 1 high CVEs. To fix them: move to nginx:1.27.">2<' in containers
    assert 'title="1 low CVEs. No newer image fixes these yet.">1<' in containers
    # Sev: a dot in the colour of the worst, first in the group.
    assert 'title="Worst: critical"' in containers
    assert re.search(r'data-group="CVEs" data-column="Sev".*?data-column="w/Fix"', containers)
    assert "Not scanned: FATAL" in containers
    # Two lines: the image is on the second, below the name; the CVE column left of Project.
    later = " and 1.27 is the latest version available"
    line = f'title="nginx:1.25{later}">nginx:<span class="cell-below-more">1.25</span>{later}'
    assert line in containers
    assert re.search(r'data-group="CVEs" data-column="w/Fix".*?>Project<', containers, re.S)
    assert ">Image<" not in containers
    # The rings: the CVEs of each project, and of each container, each CVE once.
    chart = re.search(r'data-chart="([^"]+)"', _panel(client, "cves_by_project"))
    assert chart
    ring = json.loads(unescape(chart[1]))
    assert ring["labels"] == ["web"] and ring["series"][0]["values"] == [3]
    assert ring["filter"] == "project"
    # Only those with a fix: openssl and requests, not zlib.
    fixable = re.search(r'data-chart="([^"]+)"', _panel(client, "fixable_by_project"))
    assert fixable
    assert json.loads(unescape(fixable[1]))["series"][0]["values"] == [2]
    by_container = _panel(client, "cves_by_container")
    assert "web-web-1" in by_container and "scratch" not in by_container
    # A click on a container in the ring shows only it.
    only = _panel(client, "containers", container="web-web-1 on t1")
    assert "web-web-1" in only and "web-db-1" not in only and "ring of CVEs" in only
    # The project page: how many are high or critical, and the list atop Best practice.
    _open_project(client)
    summary = _panel(client, "project", **WHERE)
    assert "high or critical" not in summary and "--per-row" not in summary
    assert _widget(client, "cves")["value"] == 3
    assert 0 < _widget(client, "fixable")["value"] < 3
    # At first only the CVEs that a newer image fixes: zlib is in nginx:1.27 too.
    fixable = _panel(client, "cves", **WHERE)
    assert "openssl" in fixable and "zlib" not in fixable
    assert 'data-choose="fix" value="fixable" aria-pressed="true">Fixable (' in fixable
    assert "including their dependencies" in fixable and " ago" in fixable
    assert "zlib" in _panel(client, "cves", **WHERE, fix="nofix")
    cves = _panel(client, "cves", **WHERE, fix="all")
    assert cves.index("openssl") < cves.index("requests") < cves.index("zlib")  # worst first
    assert "https://app.opencve.io/cve/CVE-2024-0001" in cves
    assert "https://github.com/advisories/GHSA-aaaa-bbbb-cccc" in cves
    # The version below the package, with its kind and where it is.
    assert "3.0.11-1 · " in cves and "pip · in" in cves
    # The versions that fix them, as links that fold with "N more"; or none yet.
    assert "3.0.13-1" in cves and "no fix yet" in cves
    # A CVE that the newer image no longer has, though no fixed version is listed: that image.
    for image in _plugin(client)._scans["t1"].images.values():
        for v in image.found:
            if v.package == "openssl":
                v.fixed = ""
    fixed_in = _panel(client, "cves", **WHERE)
    assert re.search(r">openssl<.*?>nginx:1\.27<", fixed_in, re.S), fixed_in
    assert not re.search(r">openssl<.*?no fix yet.*?>requests<", fixed_in, re.S)
    assert "nginx:1.25: move to nginx:1.27 to fix 2 of its 3 CVEs." in cves
    # A button beside the search scans again; Best practice is only about the file now.
    assert cves.index('title="Scan its images for CVEs now, with Trivy"') < cves.index("openssl")
    assert "openssl" not in _panel(client, "lint", **WHERE)
    # Services: as Containers, a row for each service; a click on one (its Host cell, which is
    # no link) shows only it in CVEs and Best practice, and a second click all again.
    services = _panel(client, "services", **WHERE)
    assert 'data-choose="of_service" value="web"' in services and "Volumes" not in services
    assert 'data-group="CVEs" data-column="Sev"' in services
    assert "pip · in db, web" in cves
    only_web = {**WHERE, "of_service": "web"}
    assert "Only web in CVEs and Best practice" in _panel(client, "services", **only_web)
    cves_web = _panel(client, "cves", **only_web)
    assert "pip · in web" in cves_web and "Only web: click it in Services" in cves_web
    lint_web = _panel(client, "lint", **only_web)
    assert ">db</a>" not in lint_web and "Only web: click it in Services" in lint_web
    assert ">db</a>" in _panel(client, "lint", **WHERE, of_service="gone")  # no such service
    assert _press(client, "services", "restart_container", selected="web-web-1 on t1")["ok"]
    # The table of projects counts the CVEs of each, and has a button to scan its images.
    projects = _panel(client, "projects")
    # In a group, CVEs: those with a fix (openssl, requests) and without one (zlib).
    assert re.search(
        r'data-group="CVEs" data-column="w/Fix".*?data-group="CVEs" data-column="No fix"', projects
    )
    assert re.search(
        r'title="1 critical and 1 high CVEs\. To.*?">2<.*?title="1 low CVEs\. No.*?">1<', projects
    )
    assert 'title="Scan its images for CVEs now, with Trivy"' in projects
    assert 'title="Worst: critical"' in projects
    hosts = _panel(client, "hosts")  # Sev there too, but hidden at first
    assert 'data-column="Sev"' in hosts and pages.SEV == "Sev"


def test_update_pulls_and_recreates_what_runs_on_a_host(
    client: TestClient, docker: FakeDocker
) -> None:
    started = _press(client, "hosts", "update", host="t1")
    assert started["ok"] and "Updating what runs on t1.example.lan" in started["toast"]["message"]
    _settle(client)
    result = client.portal.call(_plugin(client).run_action, "update", _t1(client), {})
    assert result.ok, result.message
    pulled = [c for c in docker.ran if " pull" in c]
    # The running project: pulled, and its changed containers recreated; the image of the
    # running container outside projects only pulled.
    assert any("docker compose" in c and "up -d" in c for c in pulled)
    assert any(c.startswith("docker pull ") for c in pulled)
    assert "1 project(s) updated" in result.message and "once created again" in result.message
    assert not _press(client, "hosts", "update", host="gone")["ok"]


def test_new_images_are_scanned_after_a_pull(client: TestClient, docker: FakeDocker) -> None:
    plugin, t1 = _plugin(client), _t1(client)

    def scans() -> list[str]:
        return [c for c in docker.ran if "aquasec/trivy" in c and "--image-src remote" not in c]

    # A project: pulled and created again, then its images scanned in a job of their own.
    result = client.portal.call(plugin.run_action, "pull", t1, {"project": WHERE["path"]})
    assert result.ok and "Scanning the new images for CVEs." in result.message, result.message
    _settle(client)
    assert scans()
    # The host: every running project updated, then the whole host scanned.
    docker.ran.clear()
    result = client.portal.call(plugin.run_action, "update", t1, {})
    assert result.ok and "Scanning the new images for CVEs." in result.message, result.message
    _settle(client)
    assert scans()
    # Not on a host whose scans are turned off.
    saved = _press(client, "host", "host_settings", host="t1", folders="/opt", scan="false")
    assert saved["ok"], saved
    docker.ran.clear()
    result = client.portal.call(plugin.run_action, "pull", t1, {"project": WHERE["path"]})
    assert result.ok and "Scanning" not in result.message
    _settle(client)
    assert not scans()


def test_scans_can_be_turned_off_and_started_now(client: TestClient, docker: FakeDocker) -> None:
    settings = _host_drawer(client)
    assert "Scan images for CVEs" in settings and "0 1 * * 0" in settings
    settings = _panel(client, "host_settings", host="t1")
    assert "Scan for CVEs now" in settings and re.search(
        r"Next: 20\d\d-\d\d-\d\d \d\d:\d\d:00 UTC", settings
    )
    started = _press(client, "host_settings", "scan", host="t1")
    assert started["ok"] and "Scanning" in started["toast"]["message"]
    _settle(client)
    saved = _press(client, "host", "host_settings", host="t1", folders="/opt", scan="false")
    assert saved["ok"], saved
    assert "Scan for CVEs now" not in _panel(client, "host_settings", host="t1")
    result = client.portal.call(_plugin(client).run_action, "scan", _t1(client), {})
    assert not result.ok and "turned off" in result.message
    _open_project(client)
    assert "Scanning is turned off" in _panel(client, "cves", **WHERE)


def test_scans_start_on_their_schedule(client: TestClient, docker: FakeDocker) -> None:
    plugin = _plugin(client)
    t1 = _t1(client)
    settings = HostSettings()
    due = plugin._next_scan(t1, settings)
    assert due is not None and due > plugin._started  # never scanned: at the next Sunday 01:00
    assert due.astimezone(UTC).weekday() == 6 and due.astimezone(UTC).hour == 1
    assert plugin._next_scan(t1, HostSettings(scan=False)) is None


def test_a_project_can_be_scanned_alone(client: TestClient, docker: FakeDocker) -> None:
    plugin = _plugin(client)
    t1 = _t1(client)
    plugin._tags["docker.io/library/nginx"] = (["1.25"], datetime.now(UTC))  # no newer one
    plugin._tags["docker.io/library/postgres"] = (["latest"], datetime.now(UTC))
    result = client.portal.call(plugin.run_action, "scan", t1, {"project": WHERE["path"]})
    assert result.ok, result.message
    newer = [shlex.split(c)[-1] for c in docker.ran if "--image-src remote" in c]
    assert newer == ["nginx:1.25", "postgres:latest"]  # the same tags, as they are now
    scanned = [c for c in docker.ran if "aquasec/trivy" in c and "--image-src remote" not in c]
    assert len(scanned) == 2 and not any("alpine" in c for c in scanned)  # scratch is in none
    scan = plugin._scans["t1"]
    assert scan.at is None  # the schedule of the host still counts from the last full scan
    assert set(scan.images) == {"nginx:1.25", OLD}
    # A button on the project's row starts it as a job.
    pressed = _press(client, "projects", "scan", **WHERE)
    assert pressed["ok"] and "Scanning web for CVEs" in pressed["toast"]["message"]
    _settle(client)
    # Then all of the host: it keeps only what it found then, and sets the time.
    assert client.portal.call(plugin.run_action, "scan", t1, {}).ok
    assert plugin._scans["t1"].at is not None and "alpine" in plugin._scans["t1"].images


def test_the_project_page_places_cves_and_best_practice() -> None:
    panels = {p.id: p for p in DockerPlugin.manifest.panels if p.page == "project"}
    assert all(p.usual for p in panels.values())
    order = [p.id for p in DockerPlugin.manifest.panels if p.page == "project"]
    assert order == ["project", "services", "cves", "file", "lint", "variables", "drift"]
    left, right = ("project", "cves", "lint"), ("services", "file")
    assert {panels[p].width for p in left} == {4} and {panels[p].width for p in right} == {8}
    # Both end at the same height, so that the last two are beside each other.
    heights = [sum(panels[p].height for p in side) for side in (left, right)]
    assert heights == pytest.approx([23, 23], abs=0.001)


def test_the_newest_version_of_an_image() -> None:
    from majakka.plugins.docker.pages import image_line
    from majakka.plugins.docker.registry import newest_version

    tags = ["2026.12.1", "2026.12", "2026.11", "2027.1-rc1", "latest", "16-alpine", "17.2-alpine"]
    assert newest_version("2026.11", tags) == "2026.12.1"
    assert newest_version("2026.12.1", tags) is None
    assert newest_version("16-alpine", tags) == "17.2-alpine"
    assert newest_version("latest", tags) is None
    line = image_line("ghcr.io/goauthentik/server:2026.11", lambda image: "2026.12.1")
    assert line == (
        "ghcr.io/goauthentik/server:",
        "2026.11",
        " and 2026.12.1 is the latest version available",
    )
    assert image_line("redis:alpine", lambda image: None) == ("redis:", "alpine", "")
    assert image_line("nginx@sha256:" + "a" * 64, lambda image: None)[1] == ""


def test_containers_say_when_their_tag_has_a_newer_image(
    client: TestClient, docker: FakeDocker
) -> None:
    plugin = _plugin(client)
    now = datetime.now(UTC)
    plugin._tags["docker.io/library/nginx"] = (["1.25"], now)
    plugin._digests["docker.io/library/nginx:1.25"] = (NGINX_DIGEST, now)
    assert "has a newer image" not in _panel(client, "containers")  # it is the same
    plugin._digests["docker.io/library/nginx:1.25"] = ("sha256:" + "9" * 64, now)
    containers = _panel(client, "containers")
    assert "nginx:1.25 has a newer image in its registry" in containers
    # Not for an image built for the project, which the containerd store gives a digest too.
    web = next(c for c in plugin._states["t1"].containers if c.name == "web-web-1")
    plugin._states["t1"].project("/opt/web/compose.yaml").builds = ["web"]  # type: ignore[union-attr]
    assert not plugin._newer_image(web)
    # Not for web-db-1, which already has a newer image here and says so itself.
    plugin._digests["docker.io/library/postgres:latest"] = ("sha256:" + "8" * 64, now)
    assert "postgres:latest has a newer image" not in _panel(client, "containers")


def test_scans_skip_the_registry_image_when_it_is_the_same(
    client: TestClient, docker: FakeDocker
) -> None:
    plugin = _plugin(client)
    now = datetime.now(UTC)
    plugin._tags["docker.io/library/nginx"] = (["1.25"], now)  # no newer tag: the same one
    plugin._tags["docker.io/library/postgres"] = (["latest"], now)
    plugin._digests["docker.io/library/nginx:1.25"] = (NGINX_DIGEST, now)
    plugin._digests["docker.io/library/postgres:latest"] = ("sha256:" + "8" * 64, now)
    result = client.portal.call(plugin.run_action, "scan", _t1(client), {})  # type: ignore[union-attr]
    assert result.ok, result.message
    # nginx:1.25 in the registry is the image that runs: it is not downloaded to be scanned.
    # postgres:latest has moved on, so that one is.
    remote = [shlex.split(c)[-1] for c in docker.ran if "--image-src remote" in c]
    assert remote == ["postgres:latest"]
    nginx = plugin._scans["t1"].images["nginx:1.25"]
    assert nginx.fix is not None and not nginx.fix.newer_tag
    assert nginx.fixable() == set()  # no newer image fixes any of them yet


def test_images_built_here_are_those_of_services_with_build() -> None:
    state = parse(READ, "192.0.2.1", NOW)
    project = state.project("/opt/web/compose.yaml")
    assert project is not None
    # The name of an image in the file can have variables: it is still pulled, not built.
    describe(project, WEB.replace("image: nginx:1.25", "image: nginx:${NGINX_TAG:-1.25}"))
    assert project.builds == [] and not DockerPlugin._built(state, "nginx:1.25")
    describe(project, WEB.replace("image: nginx:1.25", "image: nginx:1.25\n    build: ."))
    assert project.builds == ["web"] and DockerPlugin._built(state, "nginx:1.25")


def _ran(client: TestClient, docker: FakeDocker, action: str, **more: str) -> str:
    docker.ran.clear()
    assert _press(client, "project", action, **WHERE, **more)["ok"]
    _settle(client)
    return "\n".join(docker.ran)


def test_projects_that_build_their_images(client: TestClient, docker: FakeDocker) -> None:
    def ran(action: str, **more: str) -> str:
        return _ran(client, docker, action, **more)

    def read() -> None:
        assert client.portal.call(_plugin(client).run_action, "read", _t1(client), {}).ok  # type: ignore[union-attr]

    def options(action: str) -> list[str]:
        ask = _press_once(client, "project", action, **WHERE)["ask"]
        return [o["name"] for o in ask["options"]]

    path = WHERE["path"]
    _open_project(client)
    assert "Detect (released images)" in _edit(client)
    assert options("restart") == []
    assert "--build" not in ran("up") and "--force-recreate" not in ran("restart")
    # Detected from the file.
    docker.files[path] = docker.files[path].replace("image: nginx:1.25", "build: .\n    image: x")
    read()
    _open_project(client)
    assert "Detect (builds its images)" in _edit(client)
    for action in ("up", "restart", "pull"):
        assert options(action) == ["force_recreate"]
    assert "-p web up -d --build 2>&1" in ran("up", force_recreate="false")
    assert "up -d --build --force-recreate" in ran("up", force_recreate="true")
    assert "yaml up -d --build --force-recreate" in ran("restart", force_recreate="true")
    pulled = ran("pull", force_recreate="true")
    assert "-p web pull --ignore-buildable && " in pulled
    assert "up -d --build --force-recreate" in pulled
    assert "force" not in ran("down", force_recreate="true")
    docker.ran.clear()
    assert _press(client, "hosts", "update", host="t1")["ok"]
    _settle(client)
    assert "up -d --build 2>&1" in "\n".join(docker.ran)
    # What the user says goes before what the file says, also after it is read again.
    assert _save(client, type="release")["ok"]
    read()
    assert "--build" not in ran("up")
    assert not _save(client, type="x")["ok"]
    assert _save(client, type="")["ok"]
    assert "--build" in ran("up")


def test_version_changes_are_confirmed_first(
    client: TestClient, docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def changes(panel: str, action: str, **where: str) -> tuple[dict[str, tuple[str, str]], str]:
        docker.ran.clear()
        body = _press_once(client, panel, action, **where)
        assert body["ok"] and "toast" not in body
        _settle(client)
        assert not any(" up -d" in c or " pull" in c or " down" in c for c in docker.ran)
        ask = body["ask"]
        return {c["name"]: (c["before"], c["after"]) for c in ask["changes"]}, ask["note"]

    # The file now says 1.27, and postgres has a newer image on the host already.
    for panel, action in (("project", "restart"), ("projects", "up"), ("project", "pull")):
        found, note = changes(panel, action, **WHERE)
        assert found["web"] == ("1.25", "1.27")
        assert found["db"][0].startswith("latest") and "newer image" in found["db"][1]
        assert note == ""
    found, _ = changes("hosts", "update", host="t1")
    assert found["web / web"] == ("1.25", "1.27")

    # The same tag, but the registry has another image, or does not say.
    monkeypatch.setitem(CONFIG["services"]["web"], "image", "nginx:1.25")
    found, note = changes("project", "pull", **WHERE)
    assert "web" not in found and "newer image for web" in note
    other = "sha256:" + "9" * 64

    async def digest(_open: Any, image: str) -> str:
        return other if image.startswith("nginx") else POSTGRES_DIGEST

    monkeypatch.setattr(registry, "digest", digest)
    found, note = changes("project", "pull", **WHERE)
    mine = NGINX_DIGEST.removeprefix("sha256:")[:12]
    assert found["web"] == (f"1.25 ({mine})", f"1.25 ({'9' * 12})") and note == ""
    assert "web" not in changes("project", "restart", **WHERE)[0]  # it does not pull

    # With what the images say is their version: the digests are not needed then.
    async def version(_open: Any, image: str, digest: str) -> str:
        return {other: "1.25.9", NGINX_DIGEST: "1.25.3"}.get(digest, "")

    monkeypatch.setattr(registry, "version", version)
    assert changes("project", "pull", **WHERE)[0]["web"] == ("1.25 (1.25.3)", "1.25 (1.25.9)")
    # The label of the container comes before the registry. Of the same version, but built again.
    mine_too = {**INSPECT[0]["Config"]["Labels"], registry.VERSION: "1.25.9"}  # type: ignore[index]
    monkeypatch.setitem(INSPECT[0], "Id", "a" * 64)
    monkeypatch.setitem(INSPECT[0]["Config"], "Labels", mine_too)  # type: ignore[arg-type]
    assert changes("project", "pull", **WHERE)[0]["web"] == (
        f"1.25 (1.25.9, {mine})",
        f"1.25 (1.25.9, {'9' * 12})",
    )
    # Nothing changes: start does not ask, and the others say so.
    monkeypatch.delitem(CONFIG["services"], "db")
    assert "toast" in _press_once(client, "project", "up", **WHERE)
    ask = _press_once(client, "project", "restart", **WHERE)["ask"]
    assert ask["changes"] == [] and "No version changes." in ask["text"]
    _settle(client)


def test_versions_of_images_on_the_host() -> None:
    names = ["postgres", "missing:1"]
    assert "docker image inspect" in images_command(names)
    out = (
        '@@image postgres\n{"org.opencontainers.image.version":"19.0"}\n'
        f'["postgres@{POSTGRES_DIGEST}"]\n\n@@image missing:1\n'
    )
    assert parse_images(out) == {
        "postgres": ({"org.opencontainers.image.version": "19.0"}, POSTGRES_DIGEST)
    }
    assert parse_images("@@image x\nnull\nnull\n") == {"x": ({}, "")}


@pytest.mark.skipif(sys.platform != "linux", reason="needs a Linux shell with GNU tools")
def test_the_script_that_writes_files(
    client: TestClient, docker: FakeDocker, tmp_path: Path
) -> None:
    """In a real shell, with a docker that refuses files with "bad" in them."""
    tool = tmp_path / "bin" / "docker"
    tool.parent.mkdir()
    tool.write_text(
        '#!/bin/sh\nfor f in "$@"; do case "$f" in */.majakka-*) '
        'if grep -q bad "$f"; then echo no >&2; exit 1; fi;; esac; done\n'
    )
    tool.chmod(0o755)
    folder = tmp_path / "it's a folder"

    def shell(command: str) -> subprocess.CompletedProcess[str]:
        env = {"PATH": f"{tool.parent}:/usr/bin:/bin"}
        return subprocess.run(["sh", "-c", command], capture_output=True, text=True, env=env)

    class Real(FakeDocker):
        async def run(
            self, command: str, *, timeout: float = 300, sudo: bool = False
        ) -> CommandResult:
            done = shell(command)
            return CommandResult(done.returncode, done.stdout, done.stderr)

    def write(*texts: str) -> None:
        files = [(f"{folder}/{n}", t) for n, t in zip(("compose.yaml", ".env"), texts, strict=True)]
        project = Project(path=files[0][0], files=[files[0][0]])
        client.portal.call(plugin._write_all, Real(), _t1(client), files, project)  # type: ignore[union-attr]

    def make() -> str:
        return client.portal.call(Real().run, _make_folder(str(folder))).stdout  # type: ignore[union-attr,no-any-return]

    plugin = _plugin(client)
    assert make() == "@@made\n" and make() == ""  # there, but empty
    write("one\n", "A=1\n")
    assert (folder / ".env").stat().st_mode & 0o777 == 0o600
    assert make() == "@@taken\n"
    write("two\n", "A=2\n")
    with pytest.raises(ComposeError, match="nothing was written: no"):
        write("three\n", "A=bad\n")
    assert {f.name: f.read_text() for f in folder.iterdir()} == {
        "compose.yaml": "two\n",
        ".env": "A=2\n",
        "compose.yaml.majakka-backup": "one\n",
        ".env.majakka-backup": "A=1\n",
    }


@pytest.mark.parametrize(
    ("ports", "found"),
    [
        ("8080->80/tcp, 8443->443/tcp", (8080, 8443)),
        ("192.0.2.5:8000-8002->8000-8002/tcp", (8000, 8001, 8002)),
        ("80/tcp, 53->53/udp, 127.0.0.1:9000->9000/tcp, [::1]:9001->9001/tcp", ()),
        ("", ()),
    ],
)
def test_the_ports_that_lead_to_a_container(ports: str, found: tuple[int, ...]) -> None:
    box = Container(id="a", name="a", image="x", state="running", status="Up", ports=ports)
    assert box.published == found
