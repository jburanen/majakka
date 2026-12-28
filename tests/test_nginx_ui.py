"""The Nginx UI plugin, against a small server that answers as the API of Nginx UI 3.4 does."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.plugins.nginx_ui import NginxUiPlugin, passwords, rules
from majakka.plugins.nginx_ui.api import ApiError, parse_url

TOKEN = "write-token"
SNIPPET = """# Listed networks get in without a password, everyone else must log in.
satisfy any;

allow 192.0.2.0/24;  # office
allow 172.16.0.0/12;
allow 127.0.0.1;
deny  all;

auth_basic           "Restricted";
auth_basic_user_file /etc/nginx/.htpasswd;
"""
SHOP = """server {
    listen 80;
    server_name shop.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name shop.example.com;  # the shop

    location /.well-known/acme-challenge {
        root /var/www;
    }
    location / {
        proxy_pass http://192.0.2.50;
    }
    location /api {
        auth_basic off;
        proxy_pass http://192.0.2.51;
    }
}
"""
WIKI = (
    "server {\n    listen 80;\n    server_name wiki.example.com;\n    %s\n    location / { }\n}\n"
)
FILES = ["internal-or-auth.conf"]


class FakeNginxUi:
    """Nginx UI and one node, each with its own files."""

    def __init__(self) -> None:
        self.files = {n: self._files() for n in (0, 7)}
        self.status = {"shop": "enabled", "wiki": "enabled", "old": "disabled"}
        self.asked: list[tuple[str, str, Any]] = []
        self.refuse = ""  # what nginx says about the next change
        self.down: set[int] = set()

    def _files(self) -> dict[str, str]:
        return {
            "sites-available/shop": SHOP,
            "sites-available/wiki": WIKI % "include snippets/internal-or-auth.conf;",
            "sites-available/old": WIKI % "include /etc/nginx/nginx-ui/access/office.conf;",
            "snippets/internal-or-auth.conf": SNIPPET,
            "snippets/ssl.conf": "ssl_protocols TLSv1.3;\n",
            ".htpasswd": "# staff\nann:$apr1$x$y:her remark\n",
        }

    def answer(self, method: str, path: str, query: dict[str, str], body: Any, node: int) -> Any:
        if node in self.down:
            return 503, {"message": "node is offline"}
        files = self.files[node]
        self.asked.append((method, path, body))
        if path == "/api/nodes":
            return 200, {"data": [{"id": 7, "name": "edge", "enabled": True}, {"id": 8}][:1]}
        if path == "/api/access_lists":
            return 200, {"data": [{"slug": "office", "name": "Office"}]}
        if path == "/api/config_base_path":
            return 200, {"base_path": "/etc/nginx"}
        if path == "/api/configs" and method == "GET":
            start = query["dir"].strip("/")
            start += "/" if start else ""
            inside = [f.removeprefix(start) for f in files if f.startswith(start)]
            if not inside:
                return 500, {"code": 500, "message": "Server Error"}
            names = {n.partition("/")[0]: "/" in n for n in inside}
            return 200, {"data": [{"name": n, "is_dir": d} for n, d in names.items()]}
        if path == "/api/config" and method == "GET":
            name = query["path"].removeprefix("/etc/nginx/")
            if name not in files:
                return 500, {"code": 500, "message": "Server Error"}  # it does not say why
            return 200, {"content": files[name], "sync_node_ids": [3], "sync_overwrite": True}
        if path == "/api/sites":
            return 200, {"data": [{"name": n, "status": s} for n, s in self.status.items()]}
        if found := re.fullmatch(r"/api/sites/(\w+)(?:/(\w+))?", path):
            name, verb = found[1], found[2]
            if verb:
                self.status[name] = f"{verb}d"
                return 200, {"message": "ok"}
            if method == "GET":
                more = {"description": "Ours", "namespace_id": 4, "dns_domain_id": 5}
                more["dns_records"] = [{"id": "r1"}]  # type: ignore[assignment]
                return 200, {"config": files[f"sites-available/{name}"], "name": name} | more
            return self._save(files, f"sites-available/{name}", body["content"])
        if path == "/api/config":
            return self._save(files, body["path"].removeprefix("/etc/nginx/"), body["content"])
        if path == "/api/configs":
            name = "/".join(filter(None, (body["base_dir"], body["name"])))
            if name in files:
                return 406, {"message": "File exists"}
            return self._save(files, name, body["content"])
        if path.startswith("/api/snippets/") and method == "DELETE":
            del files[f"snippets/{path.rpartition('/')[2]}"]
            return 200, {"message": "ok"}
        return 404, {"message": "not found"}

    def _save(self, files: dict[str, str], name: str, content: str) -> Any:
        if self.refuse:
            return 500, {"message": self.refuse}
        files[name] = content
        return 200, {"message": "ok"}


@pytest.fixture
def web(client: TestClient) -> Iterator[FakeNginxUi]:
    fake = FakeNginxUi()

    class Handler(BaseHTTPRequestHandler):
        def _do(self) -> None:
            at = urlsplit(self.path)
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            given = self.headers.get("Authorization")
            if given == "Bearer read-token" and self.command != "GET":
                status, said = 403, {"message": "Authorization failed"}
            elif given not in (f"Bearer {TOKEN}", "Bearer read-token"):
                status, said = 403, {"message": "Authorization failed"}
            else:
                query = {k: v[0] for k, v in parse_qs(at.query).items()}
                node = int(self.headers.get("X-Node-ID") or 0)
                status, said = fake.answer(self.command, unquote(at.path), query, body, node)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(said).encode())

        do_GET = do_POST = do_DELETE = _do

        def log_message(self, *_: Any) -> None: ...

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    _set(client, url=f"http://127.0.0.1:{http.server_port}", plain=True)
    _token(client, TOKEN)
    yield fake
    http.shutdown()
    http.server_close()


def _plugin(client: TestClient) -> NginxUiPlugin:
    plugin = client.app.state.runtime.plugins.get("nginx_ui")  # type: ignore[attr-defined]
    assert isinstance(plugin, NginxUiPlugin)
    return plugin


def _set(client: TestClient, **settings: Any) -> None:
    client.portal.call(_plugin(client).ctx.save_settings, settings)  # type: ignore[union-attr]


def _token(client: TestClient, token: str) -> None:
    save = _plugin(client).ctx.save_setting_secret
    client.portal.call(save, "token", token)  # type: ignore[union-attr]


def _run(client: TestClient, action: str, **inputs: Any) -> Any:
    return client.portal.call(  # type: ignore[union-attr]
        _plugin(client).run_action, action, None, inputs
    )


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/nginx_ui/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _press(client: TestClient, panel: str, action: str, **params: str) -> dict[str, Any]:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    r = client.post(f"/dashboard/panels/nginx_ui/{panel}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]

    async def settle() -> None:
        for task in list(engine._tasks):
            await task

    client.portal.call(settle)  # type: ignore[union-attr]
    return dict(r.json())


# ------------------------------------------------------------------ files
def test_a_rule_is_read_and_only_what_differs_is_changed() -> None:
    rule = rules.read_rule(SNIPPET)
    assert rule and [n.value for n in rule.networks] == [
        "192.0.2.0/24",
        "172.16.0.0/12",
        "127.0.0.1",
    ]
    assert rule.networks[0].note == "office" and rule.docker
    assert rules.change_rule(SNIPPET, rule) == SNIPPET
    rule.networks = rules.networks("192.0.2.0/24 # office\n2001:db8::/32  # v6\n127.0.0.1")
    rule.file = "/etc/nginx/staff.htpasswd"
    assert not rule.docker
    new = rules.change_rule(SNIPPET, rule)
    assert new == SNIPPET.replace("allow 172.16.0.0/12;\n", "").replace(
        "deny  all;", "allow 2001:db8::/32;  # v6\ndeny  all;"
    ).replace("/.htpasswd", "/staff.htpasswd")
    again = rules.read_rule(new)
    assert again and sorted(n.value for n in again.networks) == [
        "127.0.0.1",
        "192.0.2.0/24",
        "2001:db8::/32",
    ]
    made = rules.new_rule(rule)
    assert rules.read_rule(made) == rule


@pytest.mark.parametrize(
    "text",
    [
        SNIPPET.replace("deny  all;", ""),  # everyone gets in
        SNIPPET.replace("allow 127.0.0.1;", "allow all;"),
        SNIPPET.replace("allow 127.0.0.1;", "allow 0.0.0.0/0;"),
        SNIPPET.replace("satisfy any", "satisfy all"),
        SNIPPET.replace('"Restricted"', "off"),
        SNIPPET + "add_header X-A b;\n",
        SNIPPET.replace("deny  all;", "deny all; allow 198.51.100.1;"),
        "satisfy any;",
        "satisfy any",
    ],
)
def test_other_snippets_are_not_rules(text: str) -> None:
    assert rules.read_rule(text) is None
    with pytest.raises(ValueError):
        rules.change_rule(text, rules.Rule())


@pytest.mark.parametrize("text", ["", "office", "0.0.0.0/0", "::/0", "192.0.2.1; return 200"])
def test_networks_that_are_refused(text: str) -> None:
    with pytest.raises(ValueError):
        rules.networks(text)


def test_protects_the_servers_of_a_site_and_undoes_it() -> None:
    new, notes = rules.protect(SHOP, FILES[0], FILES)
    line = "include snippets/internal-or-auth.conf;"
    assert not notes and new.count(line) == 1  # not where it only sends visitors on
    assert f"server_name shop.example.com;  # the shop\n    {line}\n" in new
    assert "acme-challenge {\n        allow all; # access-gate:acme\n" in new
    assert rules.protect(new, FILES[0], FILES) == (new, [])
    assert rules.unprotect(new, FILES) == SHOP
    # One location.
    one, _ = rules.protect(SHOP, FILES[0], FILES, "1.1")
    assert f"location / {{\n        {line}\n" in one and "allow all" not in one
    assert [p.rule for p in rules.parts(one, FILES)] == ["", "", "", FILES[0], ""]
    assert rules.unprotect(one, FILES, "1.1") == SHOP
    # Another rule takes the place of the first.
    other, _ = rules.protect(new, "vpn.conf", [*FILES, "vpn.conf"])
    assert other == new.replace("internal-or-auth", "vpn")
    # It would mix with rules that are there.
    own = SHOP.replace("listen 443 ssl;", "listen 443 ssl;\n    deny 192.0.2.9;")
    same, notes = rules.protect(own, FILES[0], FILES)
    assert same == own and "rules of its own" in notes[0]
    with pytest.raises(ValueError, match="no longer there"):
        rules.protect(SHOP, FILES[0], FILES, "4")


def test_one_line_servers_stay_valid() -> None:
    text = "server { listen 80; server_name a.example.com; "
    text += "location /.well-known/acme-challenge { root /x; } }"
    new, _ = rules.protect(text, FILES[0], FILES)
    found = rules.parts(new, FILES)
    assert found[0].rule == FILES[0] and "allow all; # access-gate:acme\n" in new
    assert found[1].name == rules.ACME


def test_what_only_this_machine_reaches_is_not_public() -> None:
    here = ("127.0.0.1:80", "[::1]:80", "unix:/x", "localhost")
    for listen in (*here, "80", "[::]:80", "192.0.2.1:80"):
        local = listen in here
        text = f"server {{ listen {listen}; }}"
        assert rules.parts(text, [])[0].local is local, listen


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")
@pytest.mark.parametrize("password", ["a", "correct horse battery staple", "ä" * 40, "x" * 128])
def test_hashes_are_those_of_crypt(password: str) -> None:
    order = ["openssl", "passwd", "-6", "-salt", "saltsaltsaltsalt", "-stdin"]
    done = subprocess.run(order, input=password.encode(), capture_output=True, check=True)
    assert passwords.sha512_crypt(password, "saltsaltsaltsalt") == done.stdout.decode().strip()


def test_password_files_keep_their_other_lines() -> None:
    text = "# staff\nann:$apr1$x$y:her remark\nbob:{SHA}z\n"
    assert passwords.users(text) == {"ann": "$apr1$x$y", "bob": "{SHA}z"}
    assert passwords.put(text, "ann", "$6$n") == text.replace("$apr1$x$y", "$6$n")
    assert passwords.put(text, "eve", "$6$n") == text + "eve:$6$n\n"
    assert passwords.drop(text, {"bob"}) == "# staff\nann:$apr1$x$y:her remark\n"
    for name in ("", "a:b", "a\nb", "#a", "x" * 65):
        with pytest.raises(ValueError):
            passwords.check_user(name)


def test_addresses() -> None:
    at = parse_url("https://nginx-ui.example.lan/ui/")
    assert (at.host, at.port, at.prefix, at.tls) == ("nginx-ui.example.lan", 443, "/ui", True)
    for url in ("nginx-ui.example.lan", "ftp://x", "https://a:b@x", "https://x?y=1"):
        with pytest.raises(ApiError):
            parse_url(url)


# ------------------------------------------------------------------ with Nginx UI
def test_reads_sites_of_all_servers(client: TestClient, web: FakeNginxUi) -> None:
    assert "were not read yet" in _panel(client, "sites")
    result = _run(client, "list")
    assert result.ok and result.message == "6 sites, 2 of which are public."
    page = _panel(client, "sites")
    assert page.count(">shop<") == 2 and "edge" in page and "Office" in page
    assert ">wiki<" not in _panel(client, "sites", show="public")
    assert ">shop<" not in _panel(client, "sites", show="rule")
    assert "internal-or-auth" in _panel(client, "rules")
    page = _panel(client, "site", site="main/shop")
    assert "Only sends visitors on" in page and "Public" in page and "As the server" in page
    assert "Asks for no password" in page
    # Nothing of the files is kept.
    state = _plugin(client)._last
    assert state and "proxy_pass" not in state.model_dump_json()
    assert "$apr1$" not in state.model_dump_json()


def test_a_node_that_is_off_does_not_hide_the_others(client: TestClient, web: FakeNginxUi) -> None:
    web.down = {7}
    assert _run(client, "list").ok
    assert "edge: Nginx UI answered 503: node is offline" in _panel(client, "overview")


def test_a_server_without_snippets(client: TestClient, web: FakeNginxUi) -> None:
    for name in [f for f in web.files[7] if f.startswith("snippets/")]:
        del web.files[7][name]
    assert _run(client, "list").ok
    state = _plugin(client)._last
    assert state and {r.server for r in state.rules} == {"main"}
    assert not any(s.problem for s in state.servers)


def test_protects_after_a_question(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    before = web.files[0]["sites-available/shop"]
    asked = _press(client, "sites", "protect", selected="main/shop", rule=FILES[0])
    assert "Left alone: it only sends visitors on" in json.dumps(asked)
    assert "may stay open" in json.dumps(asked)
    assert web.files[0]["sites-available/shop"] == before
    params = {"selected": "main/shop\nedge/shop", "rule": FILES[0], "confirmed": "true"}
    assert _press(client, "sites", "protect", **params)["ok"]
    for node in (0, 7):
        assert "include snippets/internal-or-auth.conf;" in web.files[node]["sites-available/shop"]
    # What Nginx UI has for the site goes back unchanged.
    sent = next(b for m, p, b in web.asked if m == "POST" and p == "/api/sites/shop")
    assert (sent["description"], sent["namespace_id"], sent["dns_domain_id"]) == ("Ours", 4, 5)
    assert sent["dns_records"] == [{"id": "r1"}] and sent["post_action"] == "reload_nginx"
    assert "Protected" in _panel(client, "sites", show="rule")
    params = {"site": "main/shop", "selected": "1", "confirmed": "true"}
    assert _press(client, "site", "unprotect", **params)["ok"]
    assert web.files[0]["sites-available/shop"] == before
    assert web.files[7]["sites-available/shop"] != before


def test_workflows_name_sites(client: TestClient, web: FakeNginxUi) -> None:
    result = _run(client, "protect", sites="edge/shop", rule="internal-or-auth")
    assert result.ok and "protected by internal-or-auth" in result.message
    assert web.files[0]["sites-available/shop"] == SHOP
    assert not _run(client, "protect", sites="shop", rule="nothing").ok
    assert not _run(client, "protect", sites="gone", rule="internal-or-auth").ok
    result = _run(client, "protect", sites="main/old", rule="internal-or-auth")
    assert not result.ok and "rules of its own" in result.message
    assert _run(client, "disable", sites="main/shop").ok and web.status["shop"] == "disabled"


def test_a_change_that_nginx_refuses(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    web.refuse = "nginx: [emerg] unknown directive"
    result = _run(client, "protect", sites="main/shop", rule="internal-or-auth")
    assert not result.ok and "unknown directive" in result.message


def test_adds_changes_and_deletes_a_rule(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    # One network on each line, or a remark would swallow the next one.
    box = re.search(
        r'<textarea data-field="networks"[^>]*>([^<]*)<',
        _panel(client, "rule", rule="internal-or-auth"),
    )
    assert box and box[1] == "192.0.2.0/24  # office\n172.16.0.0/12\n127.0.0.1"
    given = {"networks": "198.51.100.0/24 # vpn", "file": "/etc/nginx/.htpasswd", "realm": "Hi"}
    on = {"on_0": "true", "on_7": "true"}
    assert _press(client, "add_rule", "add_rule", name="vpn", **given, **on)["ok"]
    assert "allow 198.51.100.0/24;  # vpn" in web.files[7]["snippets/vpn.conf"]
    assert not _press(client, "add_rule", "add_rule", name="vpn", **given, **on)["ok"]
    assert not _press(client, "add_rule", "add_rule", name="../x", **given, **on)["ok"]
    outside = given | {"file": "/etc/passwd"}
    assert not _press(client, "add_rule", "add_rule", name="x", **outside, **on)["ok"]
    changed = given | {"networks": "198.51.100.0/24 # vpn\n172.16.0.0/12"}
    said = _press(client, "rule", "save_rule", rule="vpn.conf", **changed, **on)
    assert said["ok"] and "Docker" in json.dumps(said)
    assert "Docker" in _panel(client, "rule", rule="vpn")
    # Nginx UI keeps copying the file to where it did.
    sent = [b for m, p, b in web.asked if (m, p) == ("POST", "/api/config")][-1]
    assert sent["sync_node_ids"] == [3] and sent["sync_overwrite"] is True
    assert not _press(client, "rules", "delete_rule", rule=FILES[0])["ok"]  # sites use it
    assert _press(client, "rules", "delete_rule", rule="vpn.conf")["ok"]
    assert "snippets/vpn.conf" not in web.files[0]


def test_users(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    view = {"rule": "internal-or-auth"}
    page = _panel(client, "users", **view)
    assert "ann" in page and "MD5" in page and "$apr1$" not in page
    who = {"rule": FILES[0], "user": "bob", "password": "hunter2 is long"}
    said = _press(client, "users", "set_user", **who)
    assert said["ok"] and "hunter2" not in json.dumps(said)
    first, second = web.files[0][".htpasswd"], web.files[7][".htpasswd"]
    hash_ = passwords.users(first)["bob"]
    assert first == second and passwords.sha512_crypt(who["password"], hash_.split("$")[2]) == hash_
    assert first.startswith("# staff\nann:$apr1$x$y:her remark\n")
    web.files[7][".htpasswd"] = "eve:$6$a$b\n"
    page = _panel(client, "users", **view)
    assert "Not on edge" in page and "Not on main" in page
    assert _press(client, "users", "remove_users", rule=FILES[0], selected="ann\neve")["ok"]
    assert "ann" not in web.files[0][".htpasswd"] and web.files[7][".htpasswd"] == ""
    # Without the file, the first user makes it.
    del web.files[0][".htpasswd"]
    assert "is not there on main" in _panel(client, "users", **view)
    assert _press(client, "users", "set_user", **who)["ok"]
    assert web.files[0][".htpasswd"].startswith("bob:$6$")


def test_tokens_and_plain_http(client: TestClient, web: FakeNginxUi) -> None:
    _token(client, "wrong")
    assert "does not accept the access token" in _run(client, "list").message
    _token(client, "read-token")
    assert _run(client, "list").ok
    result = _run(client, "protect", sites="main/shop", rule="internal-or-auth")
    assert "needs the scope api:write" in result.message
    _set(client, plain=False)
    asked = len(web.asked)
    assert "anyone on the way could read" in _run(client, "list").message
    assert len(web.asked) == asked


def test_without_settings(client: TestClient) -> None:
    assert "Enter the address" in _panel(client, "sites")
    assert not _plugin(client).can_refresh()
    assert not _run(client, "list").ok
