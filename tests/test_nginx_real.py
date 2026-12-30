"""The nginx plugin with a real nginx: what its access lists let in, and what its scripts do.

Only with MAJAKKA_TEST_NGINX=1, as root in a throwaway container with nginx, curl and openssl: see
scripts/deploy-dev.sh nginx. Or give it the command that runs a script, in base64, elsewhere.
"""

from __future__ import annotations

import base64
import html
import io
import json
import os
import shlex
import subprocess
import tarfile
import zipfile
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.plugins import UploadedFile
from majakka.core.transport.base import CommandResult
from majakka.plugins.nginx import components, edit, entities, files, letsencrypt, model, state
from majakka.plugins.nginx.model import Access, Site
from majakka.plugins.nginx.state import Change, State
from majakka.plugins.nginx_ui import rules, sites

_HOW = os.environ.get("MAJAKKA_TEST_NGINX", "")
pytestmark = pytest.mark.skipif(not _HOW, reason="needs a machine to throw away")
_HERE = ["sh", "-c", 'exec sh -c "$(printf %s "$1" | base64 -d)"', "sh"]


def run(script: str, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    command = _HERE if _HOW == "1" else shlex.split(_HOW)
    given = base64.b64encode(script.encode()).decode()
    return subprocess.run([*command, given], input=stdin, capture_output=True, timeout=150)


def sh(script: str, stdin: bytes = b"") -> str:
    done = run(script, stdin)
    return (done.stdout + done.stderr).decode()


def read() -> State:
    return state.parse_host(sh(state.READ_COMMAND), "", datetime.now(UTC)).places[""]


def change(*changes: Change, folder: str = "") -> str:
    out = sh(*state.change_command(read(), list(changes), folder))
    sh("sleep 0.3")  # until the new workers of nginx answer
    return out


def visit(
    host: str, path: str = "/", source: str = "127.0.0.1", login: str = ""
) -> tuple[int, str]:
    who = f"-u {shlex.quote(login)}" if login else ""
    out = sh(
        f"curl -s -m 5 --interface {source} {who} -H 'Host: {host}' -w '\\n%{{http_code}}' "
        f"http://127.0.0.1{path}"
    )
    body, _, code = out.rpartition("\n")
    return int(code), body


def add(site: Site, text: str = "") -> str:
    path = f"{state.SITES}/{site.name}.conf"
    return change(
        state.Write(path, text or model.render_site(site, read().traits)),
        state.LinkTo(f"{state.ENABLED}/{site.name}.conf", path),
        folder=site.root,
    )


def put_list(access: Access, *users: tuple[str, str]) -> str:
    path = model.access_file(access.name)
    old = read().list_(access.name)
    text = model.render_access(access, bool(users) or bool(old and old.users))
    given = [state.SetUser(model.users_file(access.name), u, p) for u, p in users]
    return change(*given, state.Write(path, text, old.sum if old else ""))


def upload(root: str, folder: str, replace: bool, **contents: str) -> str:
    given = [UploadedFile(k.replace("_", "."), v.encode()) for k, v in contents.items()]
    archive, _ = files.pack(given, unpack=True, top=not folder)
    return files.failure(sh(files.upload_command(root, folder, replace), archive), "failed")


@pytest.fixture(autouse=True)
def clean() -> None:
    sh(
        f"rm -rf {model.BASE} {state.SITES}/t-* {state.ENABLED}/t-* /var/www/t-* /tmp/t-*; "
        "pgrep -x nginx >/dev/null || nginx; nginx -s reload; sleep 0.3"
    )


def test_match_any() -> None:
    """From an allowed address without a password, and from anywhere else with one."""
    access = Access(name="t-any", sources=["127.0.0.8/30", "192.0.2.0/24"])
    assert "@@done" in put_list(access, ("anna", "correct horse $1 'x"))
    site = Site(name="t-a", domains=["a.example.com"], root="/var/www/t-a", access="t-any")
    assert "@@done" in add(site)
    assert upload(site.root, "", False, index_html="hello") == ""

    assert visit("a.example.com", source="127.0.0.9") == (200, "hello")
    good = "anna:correct horse $1 'x"
    assert visit("a.example.com", source="127.0.0.1", login=good) == (200, "hello")
    assert visit("a.example.com", source="127.0.0.1")[0] == 401
    assert visit("a.example.com", source="127.0.0.1", login="anna:wrong")[0] == 401
    assert visit("a.example.com", source="127.0.0.1", login="eve:x")[0] == 401
    # What is hidden stays so, for everyone.
    sh("echo secret > /var/www/t-a/.env")
    assert visit("a.example.com", "/.env", "127.0.0.9")[0] == 404
    assert visit("a.example.com", "/.env", "127.0.0.1", good)[0] == 404
    # Let's Encrypt gets in without either.
    folder = f"{model.ACME}/.well-known/acme-challenge"
    sh(f"mkdir -p {folder}; echo token > {folder}/t-1")
    assert visit("a.example.com", "/.well-known/acme-challenge/t-1") == (200, "token\n")

    now = read()
    assert now.ok and now.running and now.layout == "sites"
    found = now.list_("t-any")
    assert found and found.users == ["anna"] and not found.edited
    assert [s.name for s in now.uses("t-any")] == ["t-a"]
    # Others on the host cannot read the hashes.
    assert sh(f"stat -c %a {model.users_file('t-any')}").strip() == "640"


def test_a_placeholder_page_of_nginx_ui() -> None:
    """The largest one that is allowed fits in one argument, and nginx looks at the rule first."""
    title = "Costs $5 & \\n more"
    words = {"page_title": title, "page_text": "x" * 1900 + "\n\n" + 'say "hi" ${host}'}
    spec = sites.check({"domains": "page.example.com", "kind": "page", "rule": "t-page"} | words)
    spec.rule = "t-page.conf"
    rule = rules.Rule(kind="networks", networks=[rules.Network(value="127.0.0.9")])
    sh("mkdir -p /etc/nginx/snippets; cat > /etc/nginx/snippets/t-page.conf", _utf8(rule))
    site = Site(name="t-page", domains=["page.example.com"])
    assert "@@done" in add(site, sites.render(spec, ["80"], rule))
    code, body = visit("page.example.com", "/any/thing", source="127.0.0.9")
    assert code == 200 and html.escape(title.replace("\\", "")[:5]).replace("$", "&#36;") in body
    assert "&#36;{host}" in body and body.endswith("</html>")
    head = "curl -s -o /dev/null -D - --interface 127.0.0.9 -H 'Host: page.example.com' 127.0.0.1"
    assert "Content-Type: text/html; charset=utf-8" in sh(head)
    assert visit("page.example.com", source="127.0.0.1")[0] == 403


def _utf8(rule: rules.Rule) -> bytes:
    return rules.new_rule(rule).encode()


def test_the_other_kinds_of_lists() -> None:
    page = "/var/www/t-b"
    lists = {
        "t-all": (Access(name="t-all", satisfy="all", sources=["127.0.0.8/30"]), True),
        "t-place": (Access(name="t-place", sources=["127.0.0.8/30"]), False),
        "t-login": (Access(name="t-login"), True),
    }
    for name, (access, user) in lists.items():
        assert "@@done" in put_list(access, *([("bob", "password1")] if user else []))
        site = Site(name=name, domains=[f"{name}.example.com"], root=page, access=name)
        assert "@@done" in add(site)
    upload(page, "", False, index_html="hi")

    def codes(name: str) -> list[int]:
        """Allowed address, the same with a password, another address, that with a password."""
        host = f"{name}.example.com"
        return [
            visit(host, source=s, login=x)[0]
            for s in ("127.0.0.9", "127.0.0.1")
            for x in ("", "bob:password1")
        ]

    assert codes("t-all") == [401, 200, 403, 403]
    assert codes("t-place") == [200, 200, 403, 403]
    assert codes("t-login") == [401, 200, 401, 200]


def test_users_change_without_the_others() -> None:
    access, path = Access(name="t-u"), model.users_file("t-u")
    put_list(access, ("bob", "password1"), ("b.b", "password2"))
    add(Site(name="t-u", domains=["u.example.com"], root="/var/www/t-u", access="t-u"))
    upload("/var/www/t-u", "", False, index_html="u")
    assert "@@done" in change(state.SetUser(path, "bob", "password3"))
    assert visit("u.example.com", login="bob:password1")[0] == 401
    assert visit("u.example.com", login="bob:password3")[0] == 200
    assert "@@done" in change(state.RemoveUser(path, "bob"))
    assert visit("u.example.com", login="bob:password3")[0] == 401
    assert visit("u.example.com", login="b.b:password2")[0] == 200


def test_a_site_from_elsewhere_gets_a_list() -> None:
    text = (
        "# mine\nserver {\n    listen 80;\n    server_name c.example.com; # name\n"
        "    root /var/www/t-c;\n}\nserver { listen 81; return 301 http://c.example.com/; }\n"
    )
    add(Site(name="t-c", domains=[], root="/var/www/t-c"), text)
    upload("/var/www/t-c", "", False, index_html="c")
    assert visit("c.example.com")[0] == 200
    put_list(Access(name="t-p", sources=["127.0.0.8/30"]))
    path = f"{state.SITES}/t-c.conf"
    now, use = read(), {"use_access": "t-p"}
    new = text
    for at in ("0", "1"):
        new = entities.save_components(new, at, use, now)
    assert "@@done" in change(state.Write(path, new, model.digest(text.encode())))
    assert visit("c.example.com")[0] == 403
    assert visit("c.example.com", source="127.0.0.9")[0] == 200
    site = read().site(path)
    assert site and site.access == ["t-p"] and not site.made
    for at in ("0", "1"):
        new = entities.save_components(new, at, {"use_access": ""}, now)
    assert new == text.replace("example.com/; }", "example.com/;\n}")


def test_every_component_and_location() -> None:
    """nginx takes all that the forms can write, and does it."""
    given = {
        "redirect": {"to": "https://new.example.com", "code": "308", "keep_path": "true"},
        "body_size": {"size": "1"},
        "headers": {"hsts": "365", "nosniff": "true", "frames": "DENY", "referrer": "same-origin"},
        "proxy": {"timeout": "30", "websockets": "true"},
    }
    for id_, values in given.items():
        kind = components.KINDS[id_]
        assert kind.check
        lines = "\n".join(kind.lines(kind.check(values))) + "\n"
        text = model.component_text(kind.check(values), lines)
        path = model.component_file(id_, "t-all", read().base)
        assert "@@done" in change(state.Write(path, text))
    text = "server {\n    listen 80;\n    server_name l.example.com;\n    root /var/www/t-l;\n}\n"
    add(Site(name="t-l", domains=[], root="/var/www/t-l"), text)
    upload("/var/www/t-l", "", False, index_html="top")
    now, new = read(), text
    assert now.component("body_size", "t-all")
    use = {"use_headers": "t-all", "use_body_size": "t-all"}
    new = entities.save_components(new, "0", use, now)
    for n, values in enumerate(
        (
            {"address": "/old", "does": "answer", "answer": "410"},
            {"address": "/away/", "does": "static", "missing": "404"},
            {"address": "/api/", "does": "proxy", "upstream": "http://127.0.0.1:80/"},
            {"match": "~*", "address": r"\.(gif|x{2})$", "does": "answer", "answer": "403"},
            {"address": "/files/", "does": "static", "folder": "/var/www/t-l", "missing": "404"}
            | {"folder_is": "alias"},
            {"match": "=", "address": "/go", "does": "redirect", "to": "https://x.example.com"}
            | {"code": "302"},
        )
    ):
        new = edit.add_location(new, "0", entities.location_args(values))
        new = entities.save_location(new, f"0.{n}", values)
    new = entities.save_components(new, "0.1", {"use_redirect": "t-all"}, now)
    new = entities.save_components(new, "0.2", {"use_proxy": "t-all"}, now)
    path = f"{state.SITES}/t-l.conf"
    out = change(state.Write(path, new, model.digest(text.encode())))
    assert "@@done" in out, state.refusal(out) + new
    host = "l.example.com"
    assert visit(host) == (200, "top")
    codes = {
        "/old": 410,
        "/away/a": 308,
        "/a.XX": 403,
        "/files/index.html": 200,
        "/files../": 404,
        "/go": 302,
        "/none": 404,
    }
    assert {x: visit(host, x)[0] for x in codes} == codes
    head = sh(f"curl -sI -H 'Host: {host}' http://127.0.0.1/").lower()
    assert "strict-transport" in head and "nosniff" in head
    big = f"head -c 2000000 /dev/zero | curl -s -o /dev/null -w '%{{http_code}}' -H 'Host: {host}'"
    assert sh(f"{big} --data-binary @- http://127.0.0.1/") == "413"
    site = read().site(path)
    assert site and "redirect/t-all" in site.uses and "body_size/t-all" in site.uses


def test_https_for_a_site_from_elsewhere() -> None:
    folder = f"{model.CERTS}/t-s"
    sh(
        f"mkdir -p {folder}; openssl req -x509 -newkey rsa:2048 -nodes -days 40 -subj /CN=s "
        f"-addext subjectAltName=DNS:s.example.com -keyout {folder}/privkey.pem "
        f"-out {folder}/fullchain.pem"
    )
    text = "server {\n    listen 80;\n    server_name s.example.com;\n    root /var/www/t-s;\n}\n"
    add(Site(name="t-s", domains=[], root="/var/www/t-s"), text)
    upload("/var/www/t-s", "", False, index_html="secure")
    now, path = read(), f"{state.SITES}/t-s.conf"
    ready = entities.answer_certbot(text, entities.plain_server(text, "0", "80"), now.traits)
    assert "@@done" in change(state.Write(path, ready, model.digest(text.encode())))
    token = f"{model.ACME}/.well-known/acme-challenge"
    sh(f"mkdir -p {token}; echo hello > {token}/t-s; chmod -R a+rX {model.ACME}")
    asked = "/.well-known/acme-challenge/t-s"
    assert visit("s.example.com", asked) == (200, "hello\n")
    done = entities.turn_on_https(ready, "0", "t-s", now.traits)
    out = change(state.Write(path, done, model.digest(ready.encode())))
    assert "@@done" in out, state.refusal(out) + done
    assert visit("s.example.com")[0] == 301
    assert visit("s.example.com", asked) == (200, "hello\n")
    to = "--resolve s.example.com:443:127.0.0.1 https://s.example.com/"
    assert sh(f"curl -sk {to}") == "secure"


def test_a_refused_change_is_put_back() -> None:
    site = Site(name="t-d", domains=["d.example.com"], root="/var/www/t-d")
    add(site)
    upload(site.root, "", False, index_html="d")
    before = read()
    old = before.site(f"{state.SITES}/t-d.conf")
    assert old
    out = change(
        state.SetUser(model.users_file("t-new"), "bob", "password1"),
        state.Write(old.path, "server { nonsense on; }\n", old.sum),
        state.Write(f"{state.SITES}/t-e.conf", "# new\n"),
        state.LinkTo(f"{state.ENABLED}/t-e.conf", f"{state.SITES}/t-e.conf"),
        folder="/var/www/t-e",
    )
    assert "@@refused" in out and 'unknown directive "nonsense"' in state.refusal(out)
    after = read()
    assert [s.model_dump() for s in after.sites] == [s.model_dump() for s in before.sites]
    left = sh(f"ls {state.ENABLED} {state.SITES} {model.ACCESS} /var/www")
    assert "t-e" not in left and "t-new" not in left
    assert visit("d.example.com") == (200, "d")
    # Nor does it overwrite what someone else changed meanwhile.
    assert "@@changed" in change(state.Write(old.path, "# x\n", "0" * 64))
    assert "@@changed" in change(state.Write(old.path, "# x\n"))


def test_off_and_on() -> None:
    site = Site(name="t-f", domains=["f.example.com"], root="/var/www/t-f")
    add(site)
    path = f"{state.SITES}/t-f.conf"
    found = read().site(path)
    assert found and found.enabled and found.links == [f"{state.ENABLED}/t-f.conf"]
    assert "@@done" in change(*[state.Remove(x) for x in found.links])
    off = read().site(path)
    assert off and not off.enabled
    assert "@@done" in change(state.LinkTo(found.links[0], path))
    # The same in conf.d, by name.
    one = f"{state.CONF_D}/t-g.conf"
    change(state.Write(one, "server { listen 82; }\n"))
    assert "@@done" in change(state.Move(one, one + state.OFF))
    moved = read().site(one + state.OFF)
    assert moved and not moved.enabled
    change(state.Remove(one + state.OFF))


def test_https_and_proxy() -> None:
    folder = f"{model.CERTS}/t-h"
    sh(
        f"mkdir -p {folder}; openssl req -x509 -newkey rsa:2048 -nodes -days 9 -subj /CN=h "
        f"-addext 'subjectAltName=DNS:h.example.com' -keyout {folder}/privkey.pem "
        f"-out {folder}/fullchain.pem"
    )
    add(Site(name="t-back", domains=["back.example.com"], root="/var/www/t-back", port=8081))
    upload("/var/www/t-back", "", False, index_html="behind")
    site = Site(name="t-h", domains=["h.example.com"], kind="proxy", certificate="t-h")
    site.upstream = "http://127.0.0.1:8081"
    out = add(site)
    assert "@@done" in out, out
    assert visit("h.example.com")[0] == 301
    got = sh("curl -sk --resolve h.example.com:443:127.0.0.1 https://h.example.com/")
    assert got == "behind"
    cert = next(c for c in read().certificates if c.lineage == "t-h")
    assert cert.names == ["h.example.com"] and cert.expires
    assert 7 <= (cert.expires - datetime.now(UTC)).days <= 9
    sh(f"rm -rf {folder}")


def test_files() -> None:
    root = "/var/www/t-w"
    sh(f"mkdir -p {root}/keep {root}/sub; echo old > {root}/index.html; chown -R 33:33 {root}")
    owner = sh(f"stat -c %u {root}").strip()  # not 33 in a user namespace
    sh(f"echo out > /tmp/t-out; ln -s /tmp {root}/away; echo k > {root}/keep/k.txt")
    assert upload(root, "", False, index_html="new", b_txt="b") == ""
    assert sh(f"cat {root}/index.html {root}/keep/k.txt") == "newk\n"
    assert sh(f"stat -c '%u %a' {root}/b.txt").strip() == f"{owner} 644"
    names = [e.name for e in files.parse_list(sh(files.list_command(root, ""))) or []]
    assert names == ["keep", "sub", "away", "b.txt", "index.html"]

    # A link that leads out is never followed.
    assert "leads out" in upload(root, "away", False, x_txt="x")
    assert files.parse_list(sh(files.list_command(root, "away"))) is None
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as t:
        info = tarfile.TarInfo("away/t-out")
        info.size = 1
        t.addfile(info, io.BytesIO(b"x"))
    archive, _ = files.pack([UploadedFile("a.tar", out.getvalue())], unpack=True, top=True)
    said = files.failure(sh(files.upload_command(root, "", False), archive), "failed")
    assert "away is there already" in said and sh("cat /tmp/t-out") == "out\n"

    assert "@@done" in sh(files.folder_command(root, "sub", "it's new"))
    assert "the name is taken" in sh(files.folder_command(root, "sub", "it's new"))
    assert "@@done" in sh(files.rename_command(root, "", "b.txt", "c.txt"))
    assert "the name is taken" in sh(files.rename_command(root, "", "c.txt", "index.html"))
    assert "@@done" in sh(files.delete_command(root, "", ["c.txt", "away"]))
    assert sh("cat /tmp/t-out") == "out\n"

    # In place of everything.
    assert upload(root, "", True, index_html="only") == ""
    assert sh(f"ls -A {root}").split() == ["index.html"]
    # A damaged archive changes nothing.
    assert "failed" in files.failure(sh(files.upload_command(root, "", True), b"no"), "failed")
    assert sh(f"cat {root}/index.html; ls -A {root}") == "onlyindex.html\n"
    sh(files.remove_root_command(root))
    assert files.parse_list(sh(files.list_command(root, ""))) is None


def test_a_failed_replacement_goes_back() -> None:
    """Something in the folder cannot be moved: here, because it is a mount."""
    root = "/var/www/t-m"
    sh(f"mkdir -p {root}/disk {root}/a; echo a > {root}/a/a; mount -t tmpfs none {root}/disk")
    if "tmpfs" not in sh(f"grep {root}/disk /proc/mounts"):
        pytest.skip("cannot mount here")
    sh(f"echo d > {root}/disk/d")
    try:
        assert "nothing was changed" in upload(root, "", True, index_html="new")
        assert sh(f"cat {root}/a/a {root}/disk/d; ls -A {root}") == "a\nd\na\ndisk\n"
    finally:
        sh(f"umount {root}/disk")


class Shell:
    """The host, for the plugin as users have it."""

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
        done = run(command, stdin or b"")
        return CommandResult(done.returncode, done.stdout.decode(), done.stderr.decode())


@pytest.mark.skipif(
    not os.environ.get("MAJAKKA_TEST_PEBBLE"),
    reason="needs certbot that asks Pebble, the test server of Let's Encrypt",
)
def test_certificates_from_a_real_authority(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With certbot, and Pebble as the authority: with a visit, and with a DNS record. Its DNS,
    pebble-challtestsrv, says 127.0.0.1 for every name, and takes TXT records on port 8055. Pebble
    visits port 80, and has PEBBLE_AUTHZREUSE=0."""
    assert "localhost:14000" in sh("cat /etc/letsencrypt/cli.ini")  # never the real one
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    plugin, host = runtime.plugins.get("nginx"), runtime.inventory.get("t1")
    call = client.portal.call  # type: ignore[union-attr]

    async def open_(_: Any) -> Shell:
        return Shell()

    monkeypatch.setattr(plugin.ctx, "hosts", lambda: [host])
    monkeypatch.setattr(plugin.ctx.transports, "open", open_)
    call(plugin.ctx.save_settings, {"email": "admin@example.com", "agreed": True})
    call(plugin.run_action, "list", host, {})
    csrf = csrf_from(client, "/hosts")

    def add_site(name: str, domains: str, https: str) -> dict[str, str]:
        given = {"host": "t1", "name": name, "domains": domains, "https": https}
        r = client.post(
            "/dashboard/panels/nginx/new/actions/save",
            data={"csrf": csrf, "params": json.dumps(given)},
        ).json()
        assert r["ok"] and f"how={https}" in r["href"], r
        upload(f"/var/www/{name}", "", False, index_html=name)
        return {"path": f"{state.SITES}/{name}.conf", "at": "0"}

    def secure(domain: str) -> str:
        to = f"--resolve {domain}:443:127.0.0.1 https://{domain}/"
        return sh(f"curl -sk {to}; echo; curl -skv {to} 2>&1 | grep -i issuer")

    site = add_site("t-v", "v.example.com, www.v.example.com", "http")
    done = call(plugin.run_action, "certificate", host, site | {"dry_run": True})
    assert "listen 443" not in sh(f"cat {site['path']}"), done
    done = call(plugin.run_action, "get_certificate", host, {"domains": "www.v.example.com"})
    assert done.ok, done
    sh("sleep 1")
    assert "Pebble" in secure("www.v.example.com") and "t-v" in secure("v.example.com")
    assert visit("v.example.com")[0] == 301
    done = call(plugin.run_action, "renew", host, {"name": "t-v"})
    assert done.ok and "not due" in done.message, done

    # With DNS records, also for a wildcard: two for the same name.
    site = add_site("t-w", "*.w.example.com, w.example.com", "dns")
    done = call(plugin.run_action, "dns_start", host, site)
    assert done.ok and "2 TXT records" in done.message, done
    again = call(plugin.run_action, "dns_start", host, site)  # the same run, and not another
    assert again.output == done.output
    wanted = [line.split("  TXT  ") for line in done.output.splitlines()]
    assert {n for n, _ in wanted} == {"_acme-challenge.w.example.com"}
    for name, value in wanted:
        body = json.dumps({"host": f"{name}.", "value": value})
        sh(f"curl -s -d {shlex.quote(body)} http://127.0.0.1:8055/set-txt")
    done = call(plugin.run_action, "dns_finish", host, site)
    assert done.ok, done
    sh("sleep 1")
    assert "Pebble" in secure("any.w.example.com") and "t-w" in secure("w.example.com")
    cert = next(c for c in read().certificates if c.lineage == "t-w")
    assert cert.manual and sorted(cert.names) == ["*.w.example.com", "w.example.com"]
    assert "t-w" not in sh("ls /var/lib/majakka/dns")
    # The timer of certbot does not wait for records that nobody adds.
    renew = "certbot renew --no-random-sleep-on-renew --cert-name t-w --force-renewal"
    out = sh(f"timeout 30 {renew} 2>&1; echo $?")
    assert out.strip().splitlines()[-1] != "124", out

    # Wrong records: it says so, and the site stays as it was. And it can be stopped.
    site = add_site("t-x", "x.example.com", "dns")
    before = sh(f"cat {site['path']}")
    assert call(plugin.run_action, "dns_start", host, site).ok
    done = call(plugin.run_action, "dns_finish", host, site)
    assert not done.ok and done.output and sh(f"cat {site['path']}") == before
    assert call(plugin.run_action, "dns_start", host, site).ok
    sh(letsencrypt.stop_command("t-x"))
    assert sh("sleep 1; pgrep -c certbot").strip() == "0"


def test_from_the_pages_of_majakka(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    plugin, host = runtime.plugins.get("nginx"), runtime.inventory.get("t1")

    async def open_(_: Any) -> Shell:
        return Shell()

    monkeypatch.setattr(plugin.ctx, "hosts", lambda: [host])
    monkeypatch.setattr(plugin.ctx.transports, "open", open_)
    client.portal.call(plugin.run_action, "list", host, {})  # type: ignore[union-attr]
    csrf = csrf_from(client, "/hosts")

    def press(panel: str, action: str, *uploads: tuple[str, bytes], **params: str) -> Any:
        at = (
            "drawers"
            if panel in ("access", "upload") or panel.startswith("add_")
            else "dashboard/panels"
        )
        r = client.post(
            f"/{at}/nginx/{panel}/actions/{action}",
            data={"csrf": csrf, "params": json.dumps({"host": "t1"} | params)},
            files=[("files", x) for x in uploads] or None,
        ).json()
        assert r["ok"], r
        sh("sleep 0.3")
        return r

    press(
        "add_component",
        "add_component",
        kind="access",
        name="t-web",
        access_satisfy="any",
        access_sources="127.0.0.8/30",
        access_username="anna",
        access_password="correct horse",
    )
    press("add_site", "add_site", name="t-web", domains="w.example.com", access="t-web")
    where = {"path": f"{state.SITES}/t-web.conf", "root": "/var/www/t-web"}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("dist/index.html", "from a zip")
        z.writestr("dist/css/a.css", "css")
    press("upload", "upload", ("site.zip", out.getvalue()), unpack="true", replace="true", **where)
    assert visit("w.example.com", source="127.0.0.9") == (200, "from a zip")
    assert visit("w.example.com", "/css/a.css", login="anna:correct horse") == (200, "css")
    assert visit("w.example.com")[0] == 401
    press(
        "access",
        "save_list",
        list="t-web",
        satisfy="any",
        sources="127.0.0.8/30\n127.0.0.1",
        had="anna",
        users='[["anna", null]]',
    )
    assert visit("w.example.com")[0] == 200
    page = client.get(
        "/dashboard/panels/nginx/files", params={"host": "t1", "path": where["path"]}
    ).text
    assert "index.html" in page and "css" in page
    press("structure", "delete", path=where["path"], confirmed="true", with_files="true")
    assert sh("ls -d /var/www/t-web 2>/dev/null; true") == ""
