"""The nginx plugin with real nginx containers, which Majakka only reaches through their host.

Only with MAJAKKA_TEST_NGINX_DOCKER=1, as root on a machine to throw away that runs Docker and has
curl and openssl. Or give it the command that runs a script, in base64, on such a machine. All that
the tests make is in one folder, and in containers with a label of their own.
"""

from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from, drawer_get
from majakka.core.plugins import UploadedFile
from majakka.core.transport.base import CommandResult
from majakka.plugins.nginx import files, model, state
from majakka.plugins.nginx.model import Access, Site
from majakka.plugins.nginx.state import State

_HOW = os.environ.get("MAJAKKA_TEST_NGINX_DOCKER", "")
pytestmark = pytest.mark.skipif(not _HOW, reason="needs a machine to throw away, with Docker")
_HERE = ["sh", "-c", 'exec sh -c "$(printf %s "$1" | base64 -d)"', "sh"]
DIR, LABEL = "/srv/majakka-test", "majakka-test"
SMALL, DEBIAN = "nginx:alpine", "nginx:1.28"
PLAIN = "nginxinc/nginx-unprivileged:alpine"  # it does not run as root
LOGIN = "anna:correct horse"


def sh(script: str, stdin: bytes = b"") -> str:
    command = _HERE if _HOW == "1" else shlex.split(_HOW)
    given = base64.b64encode(script.encode()).decode()
    done = subprocess.run([*command, given], input=stdin, capture_output=True, timeout=60)
    return (done.stdout + done.stderr).decode()


def start(name: str, image: str, options: str = "", command: str = "") -> str:
    """Returns its address. Only the host has it: Majakka never uses it."""
    out = sh(
        f"docker run -d --name {name} --label {LABEL} {options} {image} {command} >/dev/null; "
        "sleep 1; docker inspect -f "
        f"'{{{{range .NetworkSettings.Networks}}}}{{{{.IPAddress}}}}{{{{end}}}}' {name}"
    )
    return out.strip()


def read() -> dict[str, State]:
    return state.parse_host(sh(state.READ_COMMAND), "", datetime.now(UTC)).places


def visit(address: str, host: str, source: str = "", login: str = "") -> tuple[int, str]:
    who = f"-u {shlex.quote(login)}" if login else ""
    way = f"--interface {source}" if source else ""
    out = sh(f"curl -s -m 5 {way} {who} -H 'Host: {host}' -w '\\n%{{http_code}}' http://{address}/")
    body, _, code = out.rpartition("\n")
    return int(code), body


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    remove = (
        f"docker ps -aq --filter label={LABEL} | xargs -r docker rm -f >/dev/null; rm -rf {DIR}; "
    )
    # A second address of the host in the network of Docker: the first is the gateway.
    sh(
        f"{remove} mkdir -p {DIR}/conf.d {DIR}/html; "
        "ip address add 172.17.0.99/16 dev docker0 2>/dev/null"
    )
    yield
    sh(remove + "ip address del 172.17.0.99/16 dev docker0")


class Shell:
    async def __aenter__(self) -> Shell:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(
        self,
        command: str,
        *,
        timeout: float = 300,
        sudo: bool = False,
        stdin: bytes | None = None,
    ) -> CommandResult:
        return CommandResult(0, sh(command, stdin or b""), "")


@pytest.mark.parametrize(
    ("image", "options", "port"),
    [
        (SMALL, f"-p 8080:80 -v {DIR}/conf.d:/etc/nginx/conf.d:ro -v {DIR}/html:/var/www:ro", 80),
        (DEBIAN, f"-v {DIR}/etc:/etc/nginx -v {DIR}/html:/var/www", 80),
        (PLAIN, f"-v {DIR}/conf.d:/etc/nginx/conf.d -v {DIR}/html:/usr/share/nginx/html", 8080),
    ],
    ids=["small-read-only", "debian-all-of-etc", "not-root"],
)
def test_from_the_pages(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, image: str, options: str, port: int
) -> None:
    sh(
        f"docker run --rm --label {LABEL} --entrypoint tar {image} -c -C /etc nginx "
        f"| tar -x -C {DIR} && mv {DIR}/nginx {DIR}/etc"
    )
    if image == PLAIN:
        sh(f"cp {DIR}/etc/conf.d/default.conf {DIR}/conf.d/")
    at = start("majakka-test-web", image, options)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    plugin, host = runtime.plugins.get("nginx"), runtime.inventory.get("t1")
    call = client.portal.call  # type: ignore[union-attr]
    here = "t1/majakka-test-web"

    async def open_(_: Any) -> Shell:
        return Shell()

    monkeypatch.setattr(plugin.ctx, "hosts", lambda: [host])
    monkeypatch.setattr(plugin.ctx.transports, "open", open_)

    def look() -> State:
        call(plugin.run_action, "list", host, {})
        found = plugin._states["t1"].places["majakka-test-web"]
        assert isinstance(found, State) and found.ok and found.running, found
        return found

    csrf = csrf_from(client, "/hosts")

    def press(panel: str, action: str, *uploads: tuple[str, bytes], **params: str) -> Any:
        at = (
            "drawers"
            if panel in ("access", "upload") or panel.startswith("add_")
            else "dashboard/panels"
        )
        r = client.post(
            f"/{at}/nginx/{panel}/actions/{action}",
            data={"csrf": csrf, "params": json.dumps({"host": here} | params)},
            files=[("files", x) for x in uploads] or None,
        ).json()
        sh("sleep 0.3")
        return r

    now = look()
    assert now.version and now.www
    done = press(
        "add_component",
        "add_component",
        kind="access",
        name="office",
        access_satisfy="any",
        access_sources="172.17.0.96/28",
        access_username="anna",
        access_password="correct horse",
    )
    assert done["ok"], done
    given = {"name": "web", "domains": "w.example.com", "access": "office", "port": str(port)}
    done = press("add_site", "add_site", **given)
    if image == PLAIN:  # its usual site shows all of the folder, to everyone: that must not be
        assert "the same access list" in str(done), done
        sh(f"rm {DIR}/conf.d/default.conf")
        look()
        done = press("add_site", "add_site", **given)
    assert done["ok"], done
    path = f"{state.CONF_D}/web.conf"
    where = {"path": path, "root": f"{now.www}/web"}
    done = press("upload", "upload", ("index.html", b"from a container"), **where)
    assert done["ok"], done

    def works(address: str) -> None:
        to = f"{address}:{port}"
        assert visit(to, "w.example.com", "172.17.0.99") == (200, "from a container")
        assert visit(to, "w.example.com")[0] == 401
        assert visit(to, "w.example.com", login=LOGIN) == (200, "from a container")
        assert visit(to, "w.example.com", login="anna:wrong")[0] == 401

    works(at)
    page = client.get("/dashboard/panels/nginx/files", params={"host": here} | where).text
    assert "index.html" in page
    for panel in ("hosts", "sites", "components"):
        assert "majakka-test-web" in client.get(f"/dashboard/panels/nginx/{panel}").text

    # Refused: all goes back.
    listing = f"find {DIR} -type f | sort | xargs sha256sum"
    before = sh(listing)
    text = sh(state.read_file_command(now, path)).strip()
    sum_ = model.digest(base64.b64decode(text))
    given = {"address": "/new/", "does": "proxy", "upstream": "http://not-there.invalid"}
    done = press("add_location", "add_location", path=path, at="0", sum=sum_, **given)
    assert not done["ok"] and "host not found" in str(done) and sh(listing) == before
    works(at)

    # All of it is on the host: a new container has it too. What was read is of the old one.
    sh("docker rm -f majakka-test-web")
    at = start("majakka-test-web", image, options)
    works(at)
    docker = {"list": "office", "satisfy": "any", "had": "anna", "users": '[["anna", null]]'}
    docker["sources"] = "172.17.0.96/28\n172.17.0.1"
    assert "changed meanwhile" in str(press("access", "save_list", **docker))
    done = press("access", "save_list", **docker)
    assert done["ok"], done
    assert visit(f"{at}:{port}", "w.example.com")[0] == 200
    page = drawer_get(client, "/drawers/nginx/access?host=t1%2Fmajakka-test-web&list=office").text
    assert "172.17.0.1 is Docker itself" in page

    assert press("sites", "disable", path=path)["ok"]
    assert visit(f"{at}:{port}", "w.example.com")[1] != "from a container"
    assert press("sites", "enable", path=path + state.OFF)["ok"]
    assert call(plugin.run_action, "reload", host, {"container": "majakka-test-web"}).ok
    done = press("structure", "delete", path=path, confirmed="true", with_files="true")
    assert done["ok"], done
    assert look().site(path) is None and sh(f"ls {DIR}/html/web 2>/dev/null") == ""


def test_which_containers() -> None:
    """Those that are nginx, and not those that only have it in them, or are called so."""
    ports = "-p 8091:80 -p 8443:443"
    start("majakka-test-a", SMALL, f"-v {DIR}/html:/usr/share/nginx/html {ports}")
    # Another name for the image, so that only its process says what it is.
    sh(f"docker tag {SMALL} majakka-test-image")
    start("majakka-test-b", "majakka-test-image")
    start("majakka-test-idle", "majakka-test-image", "--entrypoint sleep", "60")
    start("majakka-test-idle-nginx", SMALL, "--entrypoint sleep", "60")
    found = read()
    assert not {"majakka-test-idle", "majakka-test-idle-nginx"} & found.keys()
    a, b = found["majakka-test-a"], found["majakka-test-b"]
    assert a.outside(80) == 8091 and a.outside(443) == 8443
    # Nothing from the host in it: only to look at.
    [site] = b.sites
    assert site.only_inside and not site.can_toggle and not site.roots and not b.base
    with pytest.raises(ValueError, match=r"/etc/nginx/conf\.d to the container first"):
        state.change_command(b, [state.Write(f"{state.CONF_D}/x.conf", "")])
    assert a.sites[0].roots == ["/usr/share/nginx/html"] and a.sites[0].only_inside
    assert a.is_mount("/usr/share/nginx/html")
    sh("docker stop -t 1 majakka-test-a")
    assert read()["majakka-test-a"].problem == "The container is stopped."


def test_a_single_file_from_the_host() -> None:
    text = "server { listen 80; server_name one.example.com; root /usr/share/nginx/html; }\n"
    sh(f"cat > {DIR}/one.conf", text.encode())
    name, path = "majakka-test-one", f"{state.CONF_D}/default.conf"
    at = start(name, SMALL, f"-v {DIR}/one.conf:{path}")
    now = read()[name]
    site = now.site(path)
    assert site and not site.can_toggle and not site.only_inside
    # It can be written, and stays the same file for the container, also when it goes back.
    wrong = sh(*state.change_command(now, [state.Write(path, "server { x; }\n", site.sum)]))
    assert "@@refused" in wrong and sh(f"cat {DIR}/one.conf") == text
    new = text.replace("root", "return 418; root")
    assert "@@done" in sh(*state.change_command(now, [state.Write(path, new, site.sum)]))
    sh("sleep 0.3")
    assert visit(at, "one.example.com")[0] == 418


def test_a_container_cannot_lead_majakka_astray() -> None:
    """Majakka is root on the host, so links that a container puts in its folders are not followed.
    Here they only lead to a folder of this test."""
    name, victim = "majakka-test-bad", f"{DIR}/victim"
    start(name, SMALL, f"-v {DIR}/conf.d:/etc/nginx/conf.d -v {DIR}/html:/var/www")
    sh(f"mkdir -p {victim}/sub; echo safe > {victim}/x.conf")
    now = read()[name]
    assert now.base == model.CONF_D_BASE

    def bad(script: str) -> None:
        sh(f"docker exec {name} sh -c {shlex.quote(script)}")

    def safe() -> bool:
        return sh(f"cd {victim}; ls -A; cat x.conf") == "sub\nx.conf\nsafe\n"

    text = model.render_access(Access(name="x", sources=["192.0.2.1"]), False, now.base)
    write = [state.Write(model.access_file("x", now.base), text)]
    bad(f"mkdir -p {now.base}; ln -s {victim} {now.base}/access")
    assert "@@unsafe" in sh(*state.change_command(now, write)) and safe()
    bad(f"rm {now.base}/access; rmdir {now.base}; ln -s {victim} {now.base}")
    assert "@@unsafe" in sh(*state.change_command(now, write)) and safe()
    bad(f"rm {now.base}; ln -s {victim}/x.conf {state.CONF_D}/x.conf")
    old = model.digest(b"safe\n")
    over = [state.Write(f"{state.CONF_D}/x.conf", "bad", old)]
    assert "@@unsafe" in sh(*state.change_command(now, over)) and safe()

    bad(f"ln -s {victim} /var/www/site")
    archive, _ = files.pack([UploadedFile("x.conf", b"bad")], unpack=True, top=True)
    for root in ("/var/www/site", "/var/www/site/sub"):
        spot = now.spot(root)
        for replace in (True, False):
            said = sh(files.upload_command(spot, "", replace), archive)
            assert files.failure(said, "failed") and safe()
        assert files.parse_list(sh(files.list_command(spot, ""))) is None
        assert "@@gone" in sh(files.remove_root_command(spot)) and safe()


def test_https_with_a_certificate_of_the_host() -> None:
    """The folder of certbot is one of this test, but has the path of the real one inside."""
    folder, name = f"{DIR}/le/live/h", "majakka-test-tls"
    sh(
        f"mkdir -p {folder}; openssl req -x509 -newkey rsa:2048 -nodes -days 9 -subj /CN=h "
        f"-addext 'subjectAltName=DNS:h.example.com' -keyout {folder}/privkey.pem "
        f"-out {folder}/fullchain.pem; cat {folder}/privkey.pem >> {folder}/fullchain.pem"
    )
    options = f"-v {DIR}/conf.d:/etc/nginx/conf.d -v {DIR}/html:/var/www -p 8443:443 -p 8080:80"
    at = start(name, SMALL, f"{options} -v {DIR}/le:{state.LETSENCRYPT}:ro")
    now = read()[name]
    [cert] = now.certificates
    assert cert.lineage == "h" and cert.names == ["h.example.com"] and cert.expires
    assert not now.certbot  # that of the host has its certificates elsewhere
    said = state.parse_host(sh(state.READ_COMMAND), "", datetime.now(UTC)).model_dump_json()
    assert "PRIVATE" not in said
    site = Site(name="h", domains=["h.example.com"], root="/var/www/h", certificate="h")
    path = f"{state.CONF_D}/h.conf"
    text = model.render_site(site, now.traits)
    out = sh(*state.change_command(now, [state.Write(path, text)], site.root))
    assert "@@done" in out, out
    sh(f"printf tls > {DIR}/html/h/index.html; sleep 0.3")
    got = sh("curl -sk --resolve h.example.com:8443:127.0.0.1 https://h.example.com:8443/")
    assert got == "tls"
    # Sent on to the port that visitors use.
    assert "https://h.example.com:8443/" in sh(f"curl -si -H 'Host: h.example.com' http://{at}/")
    # certbot is on the host, and its answers are where nginx in the container finds them.
    fake = (
        'certbot() { while [ "$1" != -w ]; do shift; done; '
        'mkdir -p "$2/.well-known/acme-challenge"; '
        'echo token > "$2/.well-known/acme-challenge/t"; }; '
    )
    sh(fake + state.certificate_command(now, "h", ["h.example.com"], "a@example.com", False))
    url = "http://127.0.0.1:8080/.well-known/acme-challenge/t"
    assert sh(f"curl -s -H 'Host: h.example.com' {url}") == "token\n"
