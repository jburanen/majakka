"""The Nginx UI plugin, against a small server that answers as the API of Nginx UI 3.4 does."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from, drawer_get
from majakka.core.plugins import Chart
from majakka.plugins.docker.state import Container, HostState
from majakka.plugins.nginx_ui import NginxUiPlugin, certs, passwords, rules
from majakka.plugins.nginx_ui.api import ApiError, parse_url
from majakka.plugins.nginx_ui.edit import seen
from majakka.plugins.nginx_ui.pages import _names, ring
from majakka.plugins.nginx_ui.state import Site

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
OFFICE = """# Managed by Nginx UI: access list "Office" (office).
allow 192.0.2.0/25; # here
# >>> Home (home)
allow 192.0.2.128/25;
allow 203.0.113.7;
# <<< Home (home)
deny all;
"""
FILES = ["internal-or-auth.conf"]


class FakeNginxUi:
    """Nginx UI and one node, each with its own files."""

    def __init__(self) -> None:
        self.files = {n: self._files() for n in (0, 7)}
        self.status = {"shop": "enabled", "wiki": "enabled", "old": "disabled"}
        self.asked: list[tuple[str, str, Any]] = []
        self.refuse = ""  # what nginx says about the next change
        self.down: set[int] = set()
        self.certs: dict[int, dict[int, dict[str, Any]]] = {0: {}, 7: {}}
        self.url = ""
        self.log = [
            "2026/01/02 03:04:05 [notice] 1#1: nginx/1.27.0\n",
            "2026/02/02 03:04:05 [notice] 1#1: nginx/1.29.4\nrest\n",
            '2026/02/03 03:04:05 [error] 7#7: *1 open() failed, request: "GET /nginx/9.9.9"\n',
        ]
        self.issues = ""  # what Let's Encrypt says in place of a certificate
        self.ordered: list[dict[str, Any]] = []

    def _files(self) -> dict[str, str]:
        return {
            "sites-available/shop": SHOP,
            "sites-available/wiki": WIKI % "include snippets/internal-or-auth.conf;",
            "sites-available/old": WIKI % "include /etc/nginx/nginx-ui/access/office.conf;",
            "snippets/internal-or-auth.conf": SNIPPET,
            "snippets/ssl.conf": "ssl_protocols TLSv1.3;\n",
            "nginx-ui/access/office.conf": OFFICE,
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
        if path == "/api/upgrade/current":
            return 200, {"version": "3.4.0", "build_id": 1}
        if path == "/api/nginx_log":
            if not body["path"]:
                return 500, {"error": "not a regular file"}
            page = int(query["page"]) or len(self.log)
            return 200, {"page": page, "content": self.log[page - 1] if self.log else ""}
        if path == "/api/dns_credentials":
            return 200, {"data": [{"id": 3, "name": "Our DNS", "provider": "x"}]}
        if path == "/api/templates/listen":
            return 200, {"http": ["80", "[::]:80"], "https": ["443 ssl"]}
        if path == "/api/templates/block/letsencrypt.conf":
            inside = [{"name": "proxy_pass", "params": "http://127.0.0.1:9180"}]
            text = "proxy_pass http://127.0.0.1:9180;"
            return 200, {"locations": [{"path": "~ /x", "content": text}], "x": inside}
        if path == "/api/nginx/reload":
            return 200, {"message": "ok"}
        if found := re.fullmatch(r"/api/certs(?:/(\d+))?", path):
            return self._certs(method, int(found[1] or 0), query, body, node)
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
        if found := re.fullmatch(r"/api/sites/([\w.-]+)(?:/(\w+))?", path):
            name, verb = found[1], found[2]
            if verb == "enable" and self.refuse:
                return 500, {"message": self.refuse}
            if method == "DELETE":
                del self.status[name], files[f"sites-available/{name}"]
                return 200, {"message": "ok"}
            if verb:
                self.status[name] = verb if verb == "maintenance" else f"{verb}d"
                return 200, {"message": "ok"}
            if method == "GET":
                more = {"description": "Ours", "namespace_id": 4, "dns_domain_id": 5}
                more["dns_records"] = [{"id": "r1"}]  # type: ignore[assignment]
                return 200, {"config": files[f"sites-available/{name}"], "name": name} | more
            if name not in self.status:
                files[f"sites-available/{name}"] = body["content"]
                self.status[name] = "disabled"
                return 200, {"message": "ok"}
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

    def cert(self, node: int = 0, **more: Any) -> int:
        id_ = max([*self.certs[0], *self.certs[7], 0]) + 1
        row = {
            "id": id_,
            "name": f"cert {id_}",
            "auto_cert": -1,
            "challenge_method": "",
            "renewal_method": "upload",
            "state": "valid",
            "ssl_certificate_path": f"/etc/nginx/ssl/{id_}/fullchain.cer",
            "ssl_certificate_key_path": f"/etc/nginx/ssl/{id_}/private.key",
            "certificate_info": {
                "subject_alt_names": ["*.example.lan"],
                "issuer_organization": "Our CA",
                "not_after": "2099-01-02T03:04:05Z",
            },
        }
        self.certs[node][id_] = row | more
        return id_

    def _certs(self, method: str, id_: int, query: Any, body: Any, node: int) -> Any:
        mine = self.certs[node]
        if method == "GET":  # one on each page
            rows, page = list(mine.values()), int(query["page"])
            more = {"total": len(rows), "current_page": page, "total_pages": len(rows)}
            return 200, {"data": rows[page - 1 : page], "pagination": more}
        if method == "DELETE":
            del mine[id_]
            return 204, None
        made = id_ or self.cert(node)
        mine[made] |= {k: body[k] for k in body if k == "name" or k.endswith("_path")}
        if body.get("ssl_certificate"):
            if self.refuse:
                return 500, {"message": self.refuse}
            pair = certs.read_upload(
                [body["ssl_certificate"].encode(), body["ssl_certificate_key"].encode()]
            )
            mine[made]["certificate_info"] = {
                "subject_alt_names": pair.names,
                "not_after": pair.expires.isoformat(),
            }
            for kind in ("ssl_certificate", "ssl_certificate_key"):
                path = body[f"{kind}_path"].removeprefix("/etc/nginx/")
                self.files[node][path] = body[kind]
        return 200, mine[made]

    def issue(self, name: str, order: dict[str, Any], node: int) -> list[dict[str, Any]]:
        """What Nginx UI says over the WebSocket."""
        self.ordered.append(order | {"site": name})
        said = [{"message": "Getting it for %{name}", "args": {"name": name}}]
        if self.issues:
            hint = {"message": "Look at port %{port}", "args": {"port": "80"}}
            return [*said, {"status": "error", "message": self.issues, "hint": hint}]
        folder = f"/etc/nginx/ssl/{name}_2048"
        info = {"subject_alt_names": order["server_name"], "not_after": "2099-01-01T00:00:00Z"}
        paths = {
            "ssl_certificate_path": f"{folder}/fullchain.cer",
            "ssl_certificate_key_path": f"{folder}/private.key",
        }
        how = order["challenge_method"]
        self.cert(
            node, name=name, auto_cert=1, challenge_method=how, certificate_info=info, **paths
        )
        done = {k.removesuffix("_path"): v for k, v in paths.items()}
        return [*said, {"status": "success", "message": "Done"} | done]

    def _save(self, files: dict[str, str], name: str, content: str) -> Any:
        if self.refuse:
            return 500, {"message": self.refuse}
        files[name] = content
        return 200, {"message": "ok"}


@pytest.fixture
def web(client: TestClient) -> Iterator[FakeNginxUi]:
    fake = FakeNginxUi()

    class Handler(BaseHTTPRequestHandler):
        def _socket(self, name: str) -> None:
            """As much of a WebSocket as it takes: a short message in, and some out."""
            key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            self.protocol_version = "HTTP/1.1"
            good = self.headers.get("Authorization") == f"Bearer {TOKEN}"
            if not good or self.headers.get("Origin") != fake.url:
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            accept = base64.b64encode(hashlib.sha1(key.encode()).digest())
            self.send_header("Sec-WebSocket-Accept", accept.decode())
            self.end_headers()
            size = self.rfile.read(2)[1] & 127
            if size == 126:
                size = int.from_bytes(self.rfile.read(2), "big")
            mask, data = self.rfile.read(4), self.rfile.read(size)
            order = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
            for one in fake.issue(name, order, int(self.headers.get("X-Node-ID") or 0)):
                out = json.dumps(one).encode()
                self.wfile.write(b"\x81\x7e" + len(out).to_bytes(2, "big") + out)
            self.wfile.write(b"\x88\x02\x03\xe8")
            self.close_connection = True

        def _do(self) -> None:
            at = urlsplit(self.path)
            if found := re.fullmatch(r"/api/domain/([^/]+)/cert", at.path):
                self._socket(unquote(found[1]))
                return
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
            if said is not None:
                self.wfile.write(json.dumps(said).encode())

        do_GET = do_POST = do_DELETE = _do

        def log_message(self, *_: Any) -> None: ...

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{http.server_port}"
    _set(client, url=fake.url, plain=True)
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


def _drawer(client: TestClient, drawer: str, status: int = 200, **view: str) -> str:
    r = drawer_get(client, f"/drawers/nginx_ui/{drawer}?{urlencode(view)}")
    assert r.status_code == status, r.text
    return r.text


def _press(
    client: TestClient,
    panel: str,
    action: str,
    files: Sequence[bytes] = (),
    at: str = "dashboard/panels",
    **params: str,
) -> dict[str, Any]:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    given = [("files", (f"{i}.pem", f)) for i, f in enumerate(files)]
    address = f"/{at}/nginx_ui/{panel}/actions/{action}"
    r = client.post(address, data=data, files=given or None)
    assert r.status_code == 200, r.text
    engine = client.app.state.runtime.jobs  # type: ignore[attr-defined]

    async def settle() -> None:
        for task in list(engine._tasks):
            await task

    client.portal.call(settle)  # type: ignore[union-attr]
    return dict(r.json())


def _save(
    client: TestClient, drawer: str, action: str, files: Sequence[bytes] = (), **params: str
) -> dict[str, Any]:
    """A button of a drawer."""
    return _press(client, drawer, action, files, at="drawers", **params)


def _edit_site(
    client: TestClient, site: str, files: Sequence[bytes] = (), **params: str
) -> dict[str, Any]:
    """Save in the drawer of a site, as it is now."""
    state = _plugin(client)._last
    assert state
    found = state.site(site)
    assert found
    return _save(client, "site", "edit_site", files, site=site, seen=seen(found), **params)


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


@pytest.mark.parametrize(
    ("to", "same"),
    [
        ("https://$host$request_uri", True),
        ("https://$server_name$request_uri", True),
        ("https://shop.example.com/", True),
        ("https://$host:443$request_uri", True),
        ("https://$host:8443$request_uri", False),
        ("https://www.example.org$request_uri", False),
        ("https://shop.example.com.example.org/", False),
        ("http://$host/", False),
    ],
)
def test_tells_a_redirect_to_https_from_others(to: str, same: bool) -> None:
    text = SHOP.replace("https://$host$request_uri", to)
    inside = text.replace(f"return 301 {to};", f"location / {{ return 301 {to}; }}")
    for one in (text, inside):
        first = rules.parts(one, FILES)[0]
        assert first.redirect and first.to_https is same


def test_rules_of_only_networks_or_only_a_password() -> None:
    nets = rules.Rule(kind="networks", networks=rules.networks("192.0.2.0/24 # office"))
    auth = rules.Rule(kind="password", realm="Staff", file="/etc/nginx/x.htpasswd")
    for rule, absent in ((nets, "auth_basic"), (auth, "allow")):
        text = rules.new_rule(rule)
        assert rules.read_rule(text) == rule and absent not in text and "satisfy" not in text
        assert rules.change_rule(text, rule) == text
        with pytest.raises(ValueError, match="another type"):
            rules.change_rule(SNIPPET, rule)
    more = nets.model_copy(update={"networks": rules.networks("198.51.100.1")})
    changed = rules.change_rule(rules.new_rule(nets), more)
    assert rules.read_rule(changed) == more
    assert rules.read_rule("auth_basic off; auth_basic_user_file /x.htpasswd;") is None
    assert rules.read_rule("allow all; deny all;") is None and rules.read_rule("deny all;") is None
    # Let's Encrypt gets in with each type, also after another one takes the place of the first.
    files = [*FILES, "auth.conf"]
    first, _ = rules.protect(SHOP, FILES[0], files)
    second, _ = rules.protect(first, "auth.conf", files, kind="password")
    assert "auth_basic off; # access-gate:acme" in second and "allow all" not in second
    assert rules.protect(second, FILES[0], files)[0] == first
    assert rules.unprotect(second, files) == SHOP


def test_a_rule_of_networks_replaces_an_access_list() -> None:
    files = [*FILES, "lan.conf"]
    text = SHOP.replace("# the shop\n", "# the shop\n    include nginx-ui/access/office.conf;\n")
    text = text.replace(
        "acme-challenge {\n",
        "acme-challenge {\n        # nginx-ui: keep the ACME challenge reachable\n"
        "        allow all;\n",
    )
    assert rules.protect(text, FILES[0], files)[0] == text  # another type leaves it alone
    new, notes = rules.protect(text, "lan.conf", files, kind="networks")
    # As if the list had never been there.
    assert not notes and new == rules.protect(SHOP, "lan.conf", files, kind="networks")[0]
    assert rules.unprotect(new, files) == SHOP
    # Next to rules of its own, nothing changes.
    own = text.replace("listen 443 ssl;", "listen 443 ssl;\n    deny 192.0.2.9;")
    assert rules.protect(own, "lan.conf", files, kind="networks")[0] == own


def test_compares_networks() -> None:
    def rule(text: str) -> rules.Rule:
        return rules.Rule(kind="networks", networks=rules.networks(text))

    halves, whole = rule("192.0.2.0/25 192.0.2.128/25"), rule("192.0.2.0/24")
    assert not rules.only_in(halves, whole) and not rules.only_in(whole, halves)
    more = rule("192.0.2.0/24 2001:db8::1 198.51.100.4")
    assert rules.only_in(more, whole) == ["198.51.100.4", "2001:db8::1"]
    assert not rules.only_in(whole, more)
    assert rules.only_in(whole, rule("192.0.2.0/25")) == ["192.0.2.0/24"]


@pytest.mark.parametrize(
    ("inside", "kind"),
    [
        ("root /var/www; location /api { proxy_pass http://192.0.2.1; }", "proxy"),
        ("root /var/www; location ~ x { fastcgi_pass unix:/x; }", "app"),
        ("location / { alias /srv; }", "files"),
        ("location / { return 302 /x; }", "redirect"),
        ("return https://example.com;", "redirect"),
        ("rewrite ^ /x permanent;", "redirect"),
        ("return 404;", "other"),
        ("location /.well-known/acme-challenge { root /x; } return 301 /y;", "redirect"),
    ],
)
def test_what_a_site_serves(inside: str, kind: str) -> None:
    assert rules.serves(f"server {{ listen 80; {inside} }}") == kind


def test_one_line_servers_stay_valid() -> None:
    text = "server { listen 80; server_name a.example.com; "
    text += "location /.well-known/acme-challenge { root /x; } }"
    new, _ = rules.protect(text, FILES[0], FILES)
    found = rules.parts(new, FILES)
    assert found[0].rule == FILES[0] and "allow all; # access-gate:acme\n" in new
    assert found[1].name == rules.ACME


@pytest.mark.parametrize(
    ("listens", "name", "address"),
    [
        (["80", "443 ssl", "443 quic"], "a.example.com", "https://a.example.com"),
        (["[::]:80"], "a.example.com", "http://a.example.com"),
        (["192.0.2.1:8443 ssl http2"], "a.example.com", "https://a.example.com:8443"),
        (["192.0.2.1"], "a.example.com", "http://a.example.com"),
        (["[2001:db8::5]:8080"], "a.example.com", "http://a.example.com:8080"),
        (["127.0.0.1:80"], "a.example.com", None),
        (["80"], "*.example.com", None),
        (["80"], "_", None),
        (["80"], r"~^x\.example\.com$", None),
        ([], "a.example.com", "http://a.example.com"),
    ],
)
def test_the_address_of_a_name(listens: list[str], name: str, address: str | None) -> None:
    listen = "".join(f"listen {x}; " for x in listens)
    text = f"server {{ {listen} server_name {name}; }}"
    site = Site(server="main", name="a", status="enabled", parts=rules.parts(text, []))
    assert [(x.text, x.open) for x in _names(site).links] == [(name, address)]
    site.status = "disabled"
    assert _names(site).links[0].open is None


def test_a_name_on_two_servers_opens_with_https() -> None:
    site = Site(server="main", name="shop", status="enabled", parts=rules.parts(SHOP, []))
    found = [(x.text, x.open) for x in _names(site).links]
    assert found == [("shop.example.com", "https://shop.example.com")]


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
def test_rules_are_a_list_for_workflows(client: TestClient, web: FakeNginxUi) -> None:
    variable = {"name": "access", "type": "select", "source": "nginx_ui.rules"}
    steps = [{"plugin": "nginx_ui", "action": "protect"}]
    steps[0] |= {"inputs": {"sites": "shop", "rule": "{{access}}"}}  # type: ignore[dict-item]

    def save(value: str) -> str:
        given = {"name": value, "steps": steps, "variables": [variable | {"value": value}]}
        return str(client.post("/api/workflows", json=given).text)

    assert "not available now" in save("internal-or-auth")  # not read yet
    assert _run(client, "list").ok
    assert "is not in the list" in save("nope")
    assert '"source":"nginx_ui.rules"' in save("internal-or-auth")


def test_reads_sites_of_all_servers(client: TestClient, web: FakeNginxUi) -> None:
    assert "were not read yet" in _panel(client, "sites")
    result = _run(client, "list")
    assert result.ok and result.message == "6 sites, 2 of which are public."
    page = _panel(client, "sites")
    assert page.count(">shop<") == 2 and "edge" in page and "Office" in page
    link = re.search(r'<a class="[^"]*open-link"[^>]*>', page)
    assert link and 'target="_blank"' in link[0] and "data-window" not in link[0]
    assert 'href="https://shop.example.com"' in link[0]
    public = _panel(client, "sites", show="public")
    assert ">wiki<" not in public
    assert re.search(r'<span class="status themed"><svg.*?</svg>Public</span>', public)
    assert ">shop<" not in _panel(client, "sites", show="rule")
    assert "internal-or-auth" in _panel(client, "rules")
    page = _drawer(client, "site", site="main/shop")
    assert "only sends visitors on" in page and "No rule" in page and "As the server" in page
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
    assert "Left alone: it only redirects" in json.dumps(asked)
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
    assert _edit_site(client, "main/shop", access_1="", confirmed="true")["ok"]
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


def test_maintenance(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    chosen = {"selected": "main/shop"}
    asked = _press(client, "sites", "maintenance", **chosen)
    assert "maintenance page" in json.dumps(asked) and web.status["shop"] == "enabled"
    assert _press(client, "sites", "maintenance", **chosen, confirmed="true")["ok"]
    assert web.status["shop"] == "maintenance"
    assert "In maintenance" in _panel(client, "sites")
    assert "is in maintenance" in _drawer(client, "site", site="main/shop")
    assert _press(client, "sites", "enable", **chosen)["ok"] and web.status["shop"] == "enabled"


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
        _drawer(client, "rule", rule="internal-or-auth"),
    )
    assert box and box[1] == "192.0.2.0/24  # office\n172.16.0.0/12\n127.0.0.1"
    given = {"networks": "198.51.100.0/24 # vpn", "file": "/etc/nginx/.htpasswd", "realm": "Hi"}
    on = {"on_0": "true", "on_7": "true"}
    assert _save(client, "add_rule", "add_rule", name="vpn", **given, **on)["ok"]
    assert "allow 198.51.100.0/24;  # vpn" in web.files[7]["snippets/vpn.conf"]
    assert not _save(client, "add_rule", "add_rule", name="vpn", **given, **on)["ok"]
    assert not _save(client, "add_rule", "add_rule", name="../x", **given, **on)["ok"]
    outside = given | {"file": "/etc/passwd"}
    assert not _save(client, "add_rule", "add_rule", name="x", **outside, **on)["ok"]
    changed = given | {"networks": "198.51.100.0/24 # vpn\n172.16.0.0/12"}
    said = _save(client, "rule", "save_rule", rule="vpn.conf", name="vpn", **changed, **on)
    assert said["ok"] and "Docker" in json.dumps(said)
    assert "Docker" in _drawer(client, "rule", rule="vpn")
    # Nginx UI keeps copying the file to where it did.
    sent = [b for m, p, b in web.asked if (m, p) == ("POST", "/api/config")][-1]
    assert sent["sync_node_ids"] == [3] and sent["sync_overwrite"] is True
    assert not _press(client, "rules", "delete_rule", rule=FILES[0])["ok"]  # sites use it
    assert _press(client, "rules", "delete_rule", rule="vpn.conf")["ok"]
    assert "snippets/vpn.conf" not in web.files[0]


def test_adds_rules_of_each_type(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    form = _drawer(client, "add_rule")
    assert 'data-field="networks_networks"' in form and 'data-field="file_password"' in form
    on = {"on_0": "true", "on_7": "true"}
    only = {"kind": "networks", "networks_networks": "192.0.2.0/24"}
    assert _save(client, "add_rule", "add_rule", name="lan", **only, **on)["ok"]
    assert "auth_basic" not in web.files[0]["snippets/lan.conf"]
    who = {"kind": "password", "file_password": "/etc/nginx/.htpasswd", "realm_password": "Hi"}
    assert _save(client, "add_rule", "add_rule", name="staff", **who, **on)["ok"]
    assert "allow" not in web.files[0]["snippets/staff.conf"]
    assert not _save(client, "add_rule", "add_rule", name="x", kind="none", **on)["ok"]
    page = _panel(client, "rules")
    assert "Only networks" in page and "Only password" in page
    assert 'data-rows="users"' not in _drawer(client, "rule", rule="lan")
    assert 'value="ann"' in _drawer(client, "rule", rule="staff")
    # The type stays, whatever the browser sends.
    sent = {
        "rule": "lan.conf",
        "name": "lan",
        "kind": "any",
        "networks_networks": "198.51.100.0/24",
        "users": '[["eve", "not for this type"]]',
    }
    assert _save(client, "rule", "save_rule", **sent, **on)["ok"]
    assert "allow 198.51.100.0/24;" in web.files[7]["snippets/lan.conf"]
    assert "eve" not in web.files[0][".htpasswd"]
    # Let's Encrypt has to get in without the password, in the site of each server.
    assert _run(client, "protect", sites="shop", rule="staff").ok
    assert "auth_basic off; # access-gate:acme" in web.files[7]["sites-available/shop"]
    assert ">shop<" in _panel(client, "sites", show="password")


def test_replaces_an_access_list_with_a_warning(client: TestClient, web: FakeNginxUi) -> None:

    same = "192.0.2.0/24\n203.0.113.7"
    for name, nets in (("same", same), ("other", "192.0.2.0/24\n198.51.100.0/24")):
        web.files[0][f"snippets/{name}.conf"] = web.files[7][f"snippets/{name}.conf"] = (
            rules.new_rule(rules.Rule(kind="networks", networks=rules.networks(nets)))
        )
    _run(client, "list")
    chosen = {"selected": "main/old"}
    asked = json.dumps(_press(client, "sites", "protect", **chosen, rule="same.conf"))
    assert "Access list Office" in asked and "Warning" not in asked
    asked = json.dumps(_press(client, "sites", "protect", **chosen, rule="other.conf"))
    assert "Warning: Office and other differ: 203.0.113.7 no longer gets in" in asked
    assert "198.51.100.0/24 now gets in too" in asked
    asked = json.dumps(_press(client, "sites", "protect", **chosen, rule=FILES[0]))
    assert "Left alone" in asked and "Warning" not in asked
    result = _run(client, "protect", sites="main/old", rule="other")
    assert result.ok and "replaces the access list Office. Warning" in result.message
    site = web.files[0]["sites-available/old"]
    assert "include snippets/other.conf;" in site and "office" not in site
    # A list with more than networks cannot be compared.
    web.files[7]["nginx-ui/access/office.conf"] = "deny 192.0.2.1;\nallow all;\n"
    _run(client, "list")
    asked = _press(client, "sites", "protect", selected="edge/old", rule="same.conf")
    assert "could not be compared" in json.dumps(asked)


def test_renames_a_rule(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    wiki = web.files[0]["sites-available/wiki"]
    web.files[7]["sites-available/wiki"] = wiki.replace("snippets/", "/etc/nginx/snippets/")
    on = {"on_0": "true", "on_7": "true"}
    nets = "192.0.2.0/24 # office\n172.16.0.0/12\n127.0.0.1"
    same = {"networks": nets, "file": "/etc/nginx/.htpasswd", "realm": "Restricted"}
    given = {"rule": FILES[0], "name": "office"} | same | on
    # What is wrong is said before the question about the name.
    wrong = _save(client, "rule", "save_rule", **(given | {"networks": "nonsense"}))
    assert "networks" in wrong["errors"]
    asked = json.dumps(_save(client, "rule", "save_rule", **given))
    assert "main/wiki" in asked and "snippets/office.conf" not in web.files[0]
    web.asked.clear()
    assert _save(client, "rule", "save_rule", **given, confirmed="true")["ok"]
    for node, start in ((0, ""), (7, "/etc/nginx/")):
        files = web.files[node]
        assert files["snippets/office.conf"] == SNIPPET and f"snippets/{FILES[0]}" not in files
        assert f"include {start}snippets/office.conf;" in files["sites-available/wiki"]
    # The old one goes last, on each server.
    done = [(m, p) for m, p, _ in web.asked if m != "GET" and p != "/api/nginx_log"]
    assert [m for m, _ in done[-2:]].count("DELETE") >= 1
    first = next(i for i, x in enumerate(done) if x[0] == "DELETE")
    assert first > max(i for i, x in enumerate(done) if x[1] == "/api/sites/wiki")
    for name in ("../x", "Office", ""):
        said = _save(client, "rule", "save_rule", **(given | {"rule": "office.conf", "name": name}))
        assert "name" in said["errors"], name


def test_a_rename_that_stops_leaves_the_sites_protected(
    client: TestClient, web: FakeNginxUi
) -> None:
    _run(client, "list")
    web.files[0]["snippets/taken.conf"] = "gzip on;\n"
    result = _run(client, "rename", rule=FILES[0], name="taken")
    assert not result.ok and "already" in result.message
    assert f"snippets/{FILES[0]}" in web.files[0]
    web.refuse = "nginx: [emerg] no"
    assert not _run(client, "rename", rule=FILES[0], name="office").ok
    assert f"include snippets/{FILES[0]};" in web.files[0]["sites-available/wiki"]
    assert f"snippets/{FILES[0]}" in web.files[0]
    web.refuse = ""
    assert _run(client, "rename", rule=FILES[0], name="office").ok


def test_the_ring_has_each_site_once(client: TestClient, web: FakeNginxUi) -> None:
    web.down = {7}
    for name, line in {
        "own": "auth_basic Hi; auth_basic_user_file /etc/nginx/own.htpasswd;",
        "other": "include auth.inc;",
        "here": "deny 192.0.2.9;",
        "moved": "return 301 https://example.com;",
    }.items():
        web.files[0][f"sites-available/{name}"] = WIKI % line
        web.status[name] = "enabled"
    text = web.files[0]["sites-available/moved"].replace("location / { }", "")
    web.files[0]["sites-available/moved"] = text
    web.files[0]["auth.inc"] = "auth_basic Hi;\nauth_basic_user_file /etc/nginx/own.htpasswd;\n"
    _run(client, "list")
    state = _plugin(client)._last
    assert state
    chart = ring(state, "access", {}).blocks[0]
    assert isinstance(chart, Chart)
    assert dict(zip(chart.labels, chart.series[0].values, strict=True)) == {
        "/etc/nginx/own.htpasswd": 2,
        "internal-or-auth": 1,
        "Office (access list)": 1,
        "Public": 1,
        "Rules of their own": 1,
        "Nothing to protect": 1,
    }
    assert "internal-or-auth" in _panel(client, "access")
    page = _panel(client, "sites", access="file /etc/nginx/own.htpasswd")
    assert ">own<" in page and ">other<" in page and ">shop<" not in page
    assert ">shop<" in _panel(client, "sites", access="gone")
    # The rings follow each other, and the table follows both.
    kinds = ring(state, "types", {"access": "public"}).blocks[0]
    assert isinstance(kinds, Chart) and kinds.labels == ["Reverse proxy"]
    page = _panel(client, "sites", types="redirect")
    assert ">moved<" in page and ">shop<" not in page
    assert ">moved<" not in _panel(client, "sites", types="redirect", access="public")


def test_users(client: TestClient, web: FakeNginxUi) -> None:
    """They are in the drawer of the rule, with one Save for all of it."""
    _run(client, "list")
    page = _drawer(client, "rule", rule="internal-or-auth")
    assert 'value="ann"' in page and "weak way" in page and "$apr1$" not in page
    assert 'type="password"' in page and "Not shown" in page
    nets = "192.0.2.0/24 # office\n172.16.0.0/12\n127.0.0.1"
    rule = {"rule": FILES[0], "name": "internal-or-auth", "networks": nets, "had": "ann"}
    rule |= {"file": "/etc/nginx/.htpasswd", "realm": "Restricted", "on_0": "true", "on_7": "true"}

    def save(users: list[list[str | None]], **more: str) -> dict[str, Any]:
        return _save(client, "rule", "save_rule", **(rule | {"users": json.dumps(users)} | more))

    password = "hunter2 is long"
    said = save([["ann", None], ["bob", password]])
    assert said["ok"] and "hunter2" not in json.dumps(said) and "bob" in json.dumps(said)
    first, second = web.files[0][".htpasswd"], web.files[7][".htpasswd"]
    hash_ = passwords.users(first)["bob"]
    assert first == second and passwords.sha512_crypt(password, hash_.split("$")[2]) == hash_
    assert first.startswith("# staff\nann:$apr1$x$y:her remark\n")
    assert web.files[0][f"snippets/{FILES[0]}"] == SNIPPET
    # What is wrong is said at the row.
    for users, at in (
        ([["ann", None], ["new", None]], "users.1"),
        ([["a b", "x"]], "users.0"),
        ([["ann", None], ["ann", "x"]], "users.1"),
        ([["eve", ""]], "users.0"),
    ):
        assert at in save(users)["errors"], users
    assert "file" in save([["ann", "x"]], file="/etc/nginx/new.htpasswd")["errors"]
    # Someone who is on one server only.
    web.files[7][".htpasswd"] = "eve:$6$a$b\n"
    page = _drawer(client, "rule", rule="internal-or-auth")
    assert "ann is not on edge" in page and "eve is not on main" in page
    # Removing asks first, and leaves alone who came after the drawer was opened.
    asked = save([], had="ann")
    assert "Remove ann?" in asked["ask"]["text"] and "ann" in web.files[0][".htpasswd"]
    assert save([], had="ann", confirmed="true")["ok"]
    assert "ann" not in web.files[0][".htpasswd"] and "bob" in web.files[0][".htpasswd"]
    assert web.files[7][".htpasswd"] == "eve:$6$a$b\n"
    # Without the file, the first user makes it.
    del web.files[0][".htpasswd"]
    assert "is not there on main" in _drawer(client, "rule", rule="internal-or-auth")
    assert save([["bob", password]], had="")["ok"]
    assert web.files[0][".htpasswd"].startswith("bob:$6$")
    # A rule can be saved while its users cannot be read.
    web.down = {7}
    page = _drawer(client, "rule", rule="internal-or-auth")
    assert "cannot be read" in page and 'data-rows="users"' not in page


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


def test_shows_the_versions(client: TestClient, web: FakeNginxUi) -> None:
    assert _run(client, "list").ok
    page = _panel(client, "overview")
    assert "Nginx UI on main" in page and "nginx on edge" in page
    assert page.count("<strong>3.4.0</strong>") == page.count("<strong>1.29.4</strong>") == 2
    assert 'data-action="list"' in page and "Certificates" not in page
    # The line is gone from the log: it is still the one that was found.
    web.log = []
    assert _run(client, "list").ok
    assert page.count("1.29.4") == _panel(client, "overview").count("1.29.4")
    _plugin(client)._last = None
    assert _run(client, "list").ok
    assert "Not known" in _panel(client, "overview")


def test_counts_enabled_and_public_sites_in_the_title_bar(
    client: TestClient, web: FakeNginxUi
) -> None:
    assert client.get("/dashboard/widgets/nginx_ui/sites").status_code != 200  # not read yet
    assert _run(client, "list").ok
    state = _plugin(client)._last

    def count(widget: str) -> int:
        return client.get(f"/dashboard/widgets/nginx_ui/{widget}").json()["value"]

    enabled = [s for s in state.sites if s.status == "enabled"]
    opened = [s for s in enabled if s.open_servers()]
    assert opened and count("sites") == len(enabled) and count("public") == len(opened)
    for status in ("disabled", "maintenance"):  # neither counts
        opened[0].status = status
        assert count("sites") == len(enabled) - 1 and count("public") == len(opened) - 1
    page = client.get("/plugins/nginx_ui").text
    assert 'data-widget="nginx_ui/sites"' in page and 'data-widget="nginx_ui/public"' in page


def test_edits_a_site_with_one_save(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    before = web.files[0]["sites-available/shop"]
    page = _drawer(client, "site", site="main/shop")
    assert 'data-field="access_1"' in page and 'data-field="https"' in page
    assert "Change that in Nginx UI" in page  # a location with rules of its own
    assert "drawers%2Fnginx_ui%2Fsite%3F" in _panel(client, "sites")
    # Nothing is different.
    assert "Nothing was changed" in _edit_site(client, "main/shop")["toast"]["message"]
    asked = _edit_site(client, "main/shop", access_1=FILES[0])["ask"]
    assert asked["changes"][0]["after"] == "internal-or-auth"
    assert web.files[0]["sites-available/shop"] == before
    # The rule and the certificate go into one job, and the new server has both.
    info = {"subject_alt_names": ["wiki.example.com"], "not_after": "2099-01-02T03:04:05Z"}
    web.cert(name="Shop", certificate_info=info)
    _run(client, "list")
    given = {"access_0": "", "https": "have:1", "confirmed": "true"}
    assert _edit_site(client, "main/wiki", **given)["ok"]
    text = web.files[0]["sites-available/wiki"]
    assert "internal-or-auth" not in text and "ssl/1/fullchain.cer" in text
    assert "As it is: Shop" in _drawer(client, "site", site="main/wiki")
    # Someone else changed it since the drawer was opened.
    said = _save(client, "site", "edit_site", site="main/shop", seen="old", access_1=FILES[0])
    assert not said["ok"] and "meanwhile" in said["message"]
    _drawer(client, "site", 404, site="main/gone")


def test_a_site_that_changed_under_the_job_is_left_alone(
    client: TestClient, web: FakeNginxUi
) -> None:
    _run(client, "list")
    text = WIKI.replace("wiki.example.com", "other.example.com") % ""
    web.files[0]["sites-available/wiki"] = text
    result = _run(client, "edit_site", site="main/wiki", access='[["0", "wiki.example.com", ""]]')
    assert not result.ok and "meanwhile" in result.message
    assert web.files[0]["sites-available/wiki"] == text


def test_an_access_list_only_gives_way_to_networks(client: TestClient, web: FakeNginxUi) -> None:
    _run(client, "list")
    said = _edit_site(client, "main/old", access_0=FILES[0])
    assert "access list" in said["errors"]["access_0"]


# ------------------------------------------------------------------ where it runs
def _docker(client: TestClient, port: int) -> None:
    """Docker on t1, which has the address of this machine, with Nginx UI in a container."""
    rt: Any = client.app.state.runtime  # type: ignore[attr-defined]
    client.portal.call(rt.host_use.save_tag, "docker", "apt")  # type: ignore[union-attr]
    old = rt.inventory._discovered["t1"]
    here = old.connection.model_copy(update={"address": "127.0.0.1"})
    rt.inventory._discovered["t1"] = old.model_copy(update={"connection": here})

    def box(name: str, ports: str = "") -> Container:
        return Container(id=name, name=name, image="x", state="running", status="Up", ports=ports)

    rt.plugins.get("docker")._states["t1"] = HostState(
        address="127.0.0.1",
        read_at=datetime.now(UTC),
        containers=[box("proxy", f"{port}->443/tcp"), box("nginx-ui", "80/tcp")],
    )


def test_is_in_its_container_with_its_sites(client: TestClient, web: FakeNginxUi) -> None:
    assert _run(client, "list").ok
    assert "Host of main" not in _panel(client, "overview")  # no host has the address
    _docker(client, int(web.url.rpartition(":")[2]))

    def inside() -> list[str]:
        found = client.get("/api/hosts/t1/impact").json()["items"]
        return [f"{'  ' * i['depth']}{i['name']}" for i in found]

    sites = ["    shop", "    wiki"]  # not "old", which is off, nor those of the node
    assert inside() == ["nginx-ui", "proxy", "  Nginx UI", *sites]
    # That is another proxy: the user says so.
    _set(client, container="nginx-ui")
    assert inside() == ["nginx-ui", "  Nginx UI", *sites, "proxy"]
    page = _panel(client, "overview")
    assert "Docker container of main" in page and "t1.example.lan" in page
    assert "/hosts/t1/details" in page
    details = drawer_get(client, "/hosts/t1/details").text
    assert "Nginx UI site" in details and "drawer=" in details
    _set(client, container="gone", host="t1")
    assert "There is no container gone on t1.example.lan" in _panel(client, "overview")
    assert inside() == ["nginx-ui", "proxy", "Nginx UI", "  shop", "  wiki"]


def test_is_read_after_its_host_changed(
    client: TestClient, web: FakeNginxUi, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(client, "list").ok
    rt: Any = client.app.state.runtime  # type: ignore[attr-defined]
    started = []

    async def start(plugin: str, action: str, hosts: Any = (), **_: str) -> str:
        started.append((plugin, action, list(hosts)))
        return "job"

    monkeypatch.setattr(rt.jobs, "start_action", start)

    def change() -> None:
        started.clear()
        hosts = [rt.inventory.get("t1")]
        call = client.portal.call  # type: ignore[union-attr]
        call(rt.plugin_refresh.after_change, hosts, (), "After: x")

    change()
    assert "nginx_ui" not in [p for p, *_ in started]
    _docker(client, int(web.url.rpartition(":")[2]))
    change()
    assert ("nginx_ui", "list", []) in started
