"""The nginx plugin: what it takes from users, what it writes, and its pages, with a host that is
only a few files in memory. What nginx makes of it is in test_nginx_real.py."""

from __future__ import annotations

import base64
import html
import io
import json
import tarfile
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import csrf_from
from majakka.core.models import Host
from majakka.core.plugins import UploadedFile
from majakka.core.transport.base import CommandResult
from majakka.plugins.nginx import (
    NginxPlugin,
    edit,
    entities,
    files,
    letsencrypt,
    model,
    pages,
    state,
)
from majakka.plugins.nginx.components import KINDS
from majakka.plugins.nginx.conf import ConfError, parse, servers, word, words
from majakka.plugins.nginx.model import Access, Site

OTHER = """# by hand
server {
    listen 80 default_server;
    server_name old.example.com;
    root /var/www/old;
    location /admin { allow 192.0.2.1; deny all; }
}
"""


# ------------------------------------------------------------------ the parser
def test_parser() -> None:
    text = (
        'a "x;\\" y" \'{\'; # } no\nhttp { map $a ${b}c { ~^/x\\{2\\}$ 1; } server { root /x; } }'
    )
    found = parse(text)
    assert [d.name for d in found] == ["a", "http"]
    assert found[0].args == ['x;" y', "{"]
    block = servers(found)[0]
    assert block.first("root") == "/x" and text[block.start : block.end] == "server { root /x; }"
    for wrong in ("a", "a {", "}", "{ a; }", ";", 'a "b;', "a } ", "a ${b;", "x_by_lua_block { }"):
        with pytest.raises(ConfError):
            parse(wrong)


MIXED = r"""# top
server {
    listen 80; # main
    server_name a.example.com;   # names
    # keep me
    location / {
        root /var/www/a;
    }
    location ~ \.php$ { return 404; }
}
server { listen 81; }
"""


def test_words() -> None:
    for value in (
        "a b",
        "",
        'x"y',
        r"\.php$",
        "a{2}",
        "${x}y",
        r"a\\b",
        "$host",
        "#x",
        "a;b",
        "\\",
    ):
        assert parse(f"d {word(value)};")[0].args == [value]
    assert words('a "b c"') == ["a", "b c"]
    for wrong in ("a; b", "{", "a # b", '"a'):
        with pytest.raises(ConfError):
            words(wrong)


def test_a_change_leaves_the_rest() -> None:
    new = edit.put(MIXED, "0", "listen", [["80"], ["443", "ssl"]])
    assert new == MIXED.replace("# main\n", "# main\n    listen 443 ssl;\n")
    assert edit.put(new, "0", "listen", [["80"]]) == MIXED
    new = edit.insert(MIXED, "0", ["x on;"])
    assert new == MIXED.replace("   # names\n", "   # names\n    x on;\n")
    assert edit.remove(new, "0", lambda d: d.name == "x") == MIXED
    new = edit.add_location(MIXED, "0", ["~", "a{2}"], ["deny all;"])
    assert '    location ~ "a{2}" {\n        deny all;\n    }\n}\nserver' in new
    assert edit.remove_block(new, "0.2") == MIXED
    new = edit.put_args(MIXED, "0.0", ["^~", "/a b"])
    assert new == MIXED.replace("location / {", 'location ^~ "/a b" {')
    # On one line, and one more or less.
    one = edit.insert("server { listen 81; }\n", "0", ["include /x;  # from Majakka"])
    assert one == "server { listen 81;\n    include /x;  # from Majakka\n}\n"
    one = edit.add_location(edit.insert(MIXED, "1", ["root /x;"]), "1", ["/y"])
    assert [d.name for d in servers(parse(one))[1].block] == ["listen", "root", "location"]
    more = edit.add_server(edit.add_server(MIXED, ["listen 82;"]), ["listen 79;"], before="0")
    assert [d.first("listen") for d in servers(parse(more))] == ["79", "80", "81", "82"]
    for wrong in ("2", "0.9", "x", "", "0..1", "-1"):
        with pytest.raises(ValueError):
            edit.find(MIXED, wrong)


def test_secrets_are_not_shown() -> None:
    text = """proxy_set_header Authorization "Basic s3cret"; proxy_set_header X-A $token;
    # proxy_set_header X-Api-Key s3cret;
    set $api_token s3cret; proxy_pass http://u:s3cret@h/; if ($http_x_token != "s3cret") { }
    listen 80; # password s3cret
    auth_basic "Restricted"; auth_basic_user_file /x; ssl_password_file /y;"""
    shown = edit.shown(text)
    assert "s3cret" not in shown and shown.count(edit.HIDDEN) == 6
    for kept in ("Restricted", "$token", "/x;", "/y;", "listen 80;"):
        assert kept in shown
    assert "s3cret" not in edit.shown("server { " + text)  # it cannot be read as a configuration


def test_an_alias_does_not_lead_out() -> None:
    """With "location /i" and "alias /x/;", "/i../" would be the folder above."""
    text = "server { location /i/ { alias /var/www/x/; } }"
    given = {"address": "/i", "does": "static", "folder": "/var/www/x/", "folder_is": "alias"}
    new = entities.save_location(text, "0.0", given | {"missing": entities.OWN})
    assert "alias /var/www/x;" in new
    new = entities.save_location(new, "0.0", given | {"address": "/i/", "missing": entities.OWN})
    assert "alias /var/www/x/;" in new


def test_https_for_any_server() -> None:
    text = "# mine\nserver {\n    listen 80 default_server;\n    server_name a.example.com;\n"
    text += "    root /x/y;\n}\n"
    host = model.Host(version=(1, 26), ports={443: 8443})
    assert entities.plain_server(text, "0", "80") == "0"
    ready = entities.answer_certbot(text, "0", host)
    assert "location ^~ /.well-known/acme-challenge/ {" in ready
    assert entities.answer_certbot(ready, "0", host) == ready
    done = entities.turn_on_https(ready, "0", "a", host)
    plain, tls = servers(parse(done))
    assert plain.first("listen") == "80" and "default_server" in plain.all("listen")[0].args
    assert "return 301 https://$host:8443$request_uri;" in done and "# mine" in done
    assert entities.listens(tls) == "443 ssl" and tls.first("root") == "/x/y"
    assert entities.certificate(tls) == "a" and len(edit.locations(tls)) == 0
    # Later, for the server with HTTPS, the other one answers.
    assert entities.plain_server(done, "1", "80") == "0"
    again = entities.turn_on_https(done, "1", "b", host)
    assert len(servers(parse(again))) == 2 and "/live/b/privkey.pem" in again
    for wrong in (
        "server { listen 80; }",
        "server { listen 8080; server_name a.example.com; }",
        "server { listen 443 ssl; server_name a.example.com; }",
        "server { listen 80; server_name a.example.com; return 301 https://$host; }",
    ):
        with pytest.raises(ValueError):
            entities.plain_server(wrong, "0", "80")


# ------------------------------------------------------------------ what users enter
@pytest.mark.parametrize(
    ("check", "wrong"),
    [
        (model.check_name, ["", "../x", "a b", "a;b", "-a", "a/b", "a..b"]),
        (model.check_domains, ["", "a b;}", "x{", "$host", "~^a", "a..b", "-a.b", "a/b", "é.fi"]),
        (
            model.check_root,
            [
                "",
                "/",
                "/etc",
                "/etc/nginx",
                "/var/www",
                "/var/lib",
                "/home/anna",
                "/root/x",
                "/var/www/../../etc",
                "/var/www/a b",
                "/var/www/a;",
                "www/a",
                "/usr/bin",
                "/proc/1/x",
                "/var/lib/majakka/x",
                "/var/www//a",
                "/usr/share",
                "/var/run/x",
                "/srv",
                "/data",
            ],
        ),
        (
            model.check_upstream,
            [
                "",
                "ftp://a",
                "http://u:p@a",
                "http://a/b",
                "a;b",
                "http://a?x",
                "http://a:99999",
                "http://$host",
                "http://a b",
            ],
        ),
        (model.check_sources, ["x", "0.0.0.0/0", "::/0", "192.0.2.0/33", "a, b"]),
        (model.check_user, ["", "a:b", "a b", "a\nb", "$x", "'"]),
        (model.check_password, ["", "short", "with\nline1", "x" * 201]),
    ],
)
def test_refuses(check: Callable[[str], Any], wrong: list[str]) -> None:
    for value in wrong:
        with pytest.raises(ValueError):
            check(value)


def test_takes() -> None:
    assert model.check_domains("A.example.com, *.b.example.com a.example.com") == [
        "a.example.com",
        "*.b.example.com",
    ]
    assert model.check_sources("192.0.2.7/24 2001:DB8::1, 192.0.2.0/24\n198.51.100.4/32") == [
        "192.0.2.0/24",
        "2001:db8::1",
        "198.51.100.4",
    ]
    assert model.check_upstream("192.0.2.10:8080") == "http://192.0.2.10:8080"
    assert model.check_upstream("https://[2001:db8::1]:8443/") == "https://[2001:db8::1]:8443"
    for path in ("/var/www/a", "/srv/web", "/usr/share/nginx/html", "/home/anna/site", "/data/x"):
        assert model.check_root(path + "/") == path


def test_an_access_list_never_opens_by_itself() -> None:
    def lines(access: Access, users: bool) -> list[str]:
        text = model.render_access(access, users)
        return [x for x in text.splitlines() if x and not x.startswith("#")]

    office = Access(name="office", sources=["192.0.2.0/24", "2001:db8::/32"])
    login = ['auth_basic "Restricted";', f"auth_basic_user_file {model.users_file('office')};"]
    places = ["allow 192.0.2.0/24;", "allow 2001:db8::/32;", "deny all;"]
    assert lines(office, True) == ["satisfy any;", *places, *login]
    assert lines(office, False) == ["satisfy any;", *places]
    assert lines(Access(name="office"), True) == ["satisfy any;", "deny all;", *login]
    both = office.model_copy(update={"satisfy": "all"})
    assert lines(both, True) == ["satisfy all;", *places, *login]
    # To take away one half of "all" would let more people in.
    for wrong, users in ((Access(name="a"), False), (both, False)):
        with pytest.raises(ValueError):
            model.render_access(wrong, users)
    with pytest.raises(ValueError):
        model.render_access(Access(name="a", satisfy="all"), True)


def test_a_change_by_hand_shows() -> None:
    """Of a component: those are only made here. The file of a site can be changed anywhere."""
    text = model.render_access(Access(name="a", sources=["192.0.2.1"]), False)
    assert model.read_spec(Access, text) == (Access(name="a", sources=["192.0.2.1"]), False)
    assert model.read_spec(Access, text + "allow all;\n")[1] is True
    assert model.read_spec(Access, OTHER) == (None, False)
    # As 0.3.19 wrote a site.
    old = model.component_text(Site(name="w", domains=["w"]), "server { }\n")
    assert model.is_made(old) and model.tidy(old) == f"{model.MADE}\n\nserver {{ }}\n"
    assert model.tidy(OTHER) == OTHER


def test_what_older_versions_kept_is_read_again() -> None:
    kept = {"address": "192.0.2.1", "read_at": "2026-01-01T00:00:00Z", "places": {}}
    with pytest.raises(ValidationError):
        state.Found.model_validate(kept)


def test_sites_by_version() -> None:
    site = Site(name="w", domains=["w.example.com"], kind="proxy", upstream="http://192.0.2.9")
    site.certificate, site.https_port = "w", 8443
    old = model.render_site(site, model.Host(version=(1, 18, 0), ipv6=True))
    assert "listen [::]:8443 ssl http2;" in old and "http2 on;" not in old
    assert "return 301 https://$host:8443$request_uri;" in old
    new = model.render_site(site, model.Host(version=(1, 26, 0)))
    assert "listen 8443 ssl;\n    http2 on;" in new and "[::]" not in new
    assert "Authorization" not in new
    site.pass_login = False
    assert 'proxy_set_header Authorization "";' in model.render_site(site, model.Host())


# ------------------------------------------------------------------ uploads
def _zip(contents: dict[str, bytes], link: str = "") -> UploadedFile:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in contents.items():
            z.writestr(name, data)
        if link:
            info = zipfile.ZipInfo(link)
            info.external_attr = 0o120777 << 16
            z.writestr(info, "/etc/passwd")
    return UploadedFile("site.zip", out.getvalue())


def _packed(*given: UploadedFile, unpack: bool = True, top: bool = True) -> dict[str, bytes]:
    data, count = files.pack(given, unpack=unpack, top=top)
    with tarfile.open(fileobj=io.BytesIO(data)) as t:
        found = {i.name: t.extractfile(i).read() for i in t if i.isreg()}  # type: ignore[union-attr]
        assert all(i.isreg() or i.isdir() for i in t.getmembers()) and len(found) == count
    return found


def test_archives(monkeypatch: pytest.MonkeyPatch) -> None:
    given = {"dist/index.html": b"1", "dist/css/a.css": b"2", "__MACOSX/x": b"3"}
    assert _packed(_zip(given)) == {"index.html": b"1", "css/a.css": b"2"}
    assert set(_packed(_zip(given), top=False)) == {"dist/index.html", "dist/css/a.css"}
    assert set(_packed(_zip(given), unpack=False)) == {"site.zip"}
    assert set(_packed(UploadedFile("C:\\x\\a.txt", b"a"), _zip({"b\\c.txt": b""}))) == {
        "a.txt",
        "b/c.txt",
    }
    for wrong in ("../x", "/../x", "a/../../x", "a/./x", ".majakka-new-1/x", "a\nb"):
        with pytest.raises(ValueError):
            _packed(_zip({wrong: b""}))
    with pytest.raises(ValueError, match="is a link"):
        _packed(_zip({"a": b""}, link="b"))
    with pytest.raises(ValueError, match="both a file and a folder"):
        _packed(_zip({"a": b"", "a/b": b""}))
    for name in ("x.zip", "x.tar.gz", "x.tar.xz"):
        with pytest.raises(ValueError, match="not an archive"):
            _packed(UploadedFile(name, b"nothing"))
    with pytest.raises(ValueError, match="no files"):
        _packed(_zip({}))
    # However small the archive is.
    monkeypatch.setattr(files, "MAX_UNPACKED", 100_000)
    with pytest.raises(ValueError, match="larger than"):
        _packed(_zip({"a": b"0" * 60_000, "b": b"0" * 60_000}))


# ------------------------------------------------------------------ the pages
class Machine:
    """A host with nginx. It does the changes that the plugin asks for, in memory."""

    def __init__(self) -> None:
        self.files = {f"{state.SITES}/old": OTHER}
        self.links = {f"{state.ENABLED}/old": f"{state.SITES}/old"}
        self.users: dict[str, dict[str, str]] = {}
        self.certs: dict[str, tuple[list[str], int]] = {}
        self.refuses, self.certbot, self.manual = "", False, ""
        self.dns: dict[str, list[list[Any]]] = {}  # "name type": what the resolver answers
        self.run_: dict[str, Any] = {}  # certbot, while it waits for DNS records
        self.asked: list[list[str]] = []
        self.ran: list[tuple[str, bytes | None]] = []
        self.folders: list[str] = []

    async def __aenter__(self) -> Machine:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    def read(self) -> str:
        out = "@@host\n" + (f"certbot{self.manual}\n" if self.certbot else "")
        out += "@@version\nnginx version: nginx/1.26.0\n@@running\nyes\n@@test\n"
        out += (
            "nginx: configuration file /etc/nginx/nginx.conf test is successful\n@@layout\nsites\n"
        )
        out += "@@links\n"
        out += "".join(f"{a}\t{b}\n" for a, b in self.links.items())
        for path, text in self.files.items():
            out += f"@@file {path}\n{base64.b64encode(text.encode()).decode()}\n"
        for path, users in self.users.items():
            out += f"@@users {path}\n" + "".join(f"{u}\n" for u in users)
        for path, (names, days) in self.certs.items():
            until = datetime.now(UTC) + timedelta(days=days, hours=1)
            said = ", ".join(f"DNS:{n}" for n in names)
            out += f"@@cert {path}\nnotAfter={until:%b %d %H:%M:%S %Y} GMT\n    {said}\n"
        return out + "@@end\n@@all\n"

    def change(
        self, now: state.State, changes: list[state.Change], folder: str = ""
    ) -> tuple[str, bytes]:
        script, given = state_change(now, changes, folder)
        for c in changes:
            if isinstance(c, state.SetUser):  # never where others on the host can see it
                assert c.password not in script and c.password.encode() not in given
        self.todo, self.folder = changes, folder
        return "CHANGE", given

    def apply(self) -> str:
        if self.refuses:
            return f"@@refused\nnginx: [emerg] {self.refuses}\nnginx: configuration test failed\n"
        for c in self.todo:
            if isinstance(c, state.Write):
                old = self.files.get(c.path)
                if (model.digest(old.encode()) if old is not None else "") != c.was:
                    return "@@changed\n"
        self.folders += [self.folder] if self.folder else []
        for c in self.todo:
            if isinstance(c, state.Write):
                self.files[c.path] = c.text
            elif isinstance(c, state.Remove):
                for there in (self.files, self.links, self.users):
                    there.pop(c.path, None)
            elif isinstance(c, state.LinkTo):
                self.links[c.path] = c.target
            elif isinstance(c, state.SetUser):
                self.users.setdefault(c.path, {})[c.user] = c.password
            elif isinstance(c, state.RemoveUser):
                del self.users[c.path][c.user]
        return "@@done\n"

    def with_dns(self, command: str) -> str:
        if "rm -rf" in command:
            self.run_ = {}
            return "@@done\n"
        if "certbot certonly" in command:
            self.run_ = {"waits": True, "wanted": "_acme-challenge.web.example.com\tabc\n"}
        elif "touch go" in command:
            self.run_ |= {"waits": False, "exit": 0}
            names = ["web.example.com"]
            self.certs[f"{model.CERTS}/web/fullchain.pem"] = (names, 89)
            self.manual = " manual:web"
        if not self.run_:
            return ""
        out = "@@runs\n@@waits\n" if self.run_["waits"] else f"@@exit {self.run_['exit']}\n"
        return f"{out}@@wanted\n{self.run_['wanted']}@@log\nsaid\n@@end\n"

    async def run(
        self,
        command: str,
        *,
        timeout: float = 300,
        sudo: bool = False,
        stdin: bytes | None = None,
    ) -> CommandResult:
        self.ran.append((command, stdin))
        if command == letsencrypt.LOOKUP_COMMAND:
            asked = json.loads(stdin or b"")
            self.asked += asked
            said = [[n, t, self.dns.get(f"{n} {t}", [])] for n, t in asked]
            line = json.dumps({"ip4": "198.51.100.7", "ip6": "", "answers": said})
            return CommandResult(0, f"@@dns {line}\n", "")
        assert sudo
        if letsencrypt.FOLDER in command:
            return CommandResult(0, self.with_dns(command), "")
        if command == state.READ_COMMAND:
            return CommandResult(0, self.read(), "")
        if command == "CHANGE":
            return CommandResult(0, self.apply(), "")
        for path, text in self.files.items():
            if command == state.read_file_command(state.State(), path):
                return CommandResult(0, base64.b64encode(text.encode()).decode(), "")
        if "@@text" in command:
            data = base64.b64encode(b"<h1>Hello</h1>").decode()
            return CommandResult(0, f"@@text\n{data}\n@@done\n", "")
        if "certbot certonly" in command:
            if "--dry-run" not in command:
                self.certs[f"{model.CERTS}/web/fullchain.pem"] = (["web.example.com"], 89)
            return CommandResult(0, "Successfully received certificate.", "")
        if "@@files" in command:
            item = b"f\t2048\t1700000000.5\tindex.html\0d\t0\t1700000000.0\tcss\0"
            return CommandResult(0, f"@@files\n{base64.b64encode(item).decode()}\n@@done\n", "")
        return CommandResult(0, "@@done\n", "")


state_change = state.change_command


def _plugin(client: TestClient) -> NginxPlugin:
    plugin = client.app.state.runtime.plugins.get("nginx")  # type: ignore[attr-defined]
    assert isinstance(plugin, NginxPlugin)
    return plugin


@pytest.fixture
def machine(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Machine:
    machine, plugin = Machine(), _plugin(client)
    host = client.app.state.runtime.inventory.get("t1")  # type: ignore[attr-defined]

    async def open_(_: Any) -> Machine:
        return machine

    monkeypatch.setattr(plugin.ctx, "hosts", lambda: [host])
    monkeypatch.setattr(plugin.ctx.transports, "open", open_)
    monkeypatch.setattr(state, "change_command", machine.change)
    client.portal.call(plugin.run_action, "list", host, {})  # type: ignore[union-attr]
    return machine


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/nginx/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return html.unescape(r.text)


def _press(
    client: TestClient,
    panel: str,
    action: str,
    uploads: list[tuple[str, bytes]] | None = None,
    **params: str,
) -> dict[str, Any]:
    data = {
        "csrf": csrf_from(client, "/hosts"),
        "params": json.dumps({"host": "t1"} | params),
    }
    given = [("files", x) for x in uploads or []]
    r = client.post(
        f"/dashboard/panels/nginx/{panel}/actions/{action}", data=data, files=given or None
    )
    assert r.status_code == 200, r.text
    return dict(r.json())


NEW = {
    "name": "web",
    "kind": "static",
    "domains": "web.example.com",
    "access": "",
    "certificate": "",
    "redirect": "true",
}
WEB = f"{state.SITES}/web.conf"


def test_the_overview(client: TestClient, machine: Machine) -> None:
    page = _panel(client, "sites")
    assert "old.example.com" in page and "/var/www/old" in page and "Its own rules" in page
    assert "1.26.0" in _panel(client, "hosts")
    assert "No components yet" in _panel(client, "components")
    for path in (
        "/plugins/nginx",
        "/plugins/nginx/pages/new",
        "/plugins/nginx/pages/new_component",
    ):
        assert client.get(path).status_code == 200


OLD = f"{state.SITES}/old"
NONE = {f"use_{kind}": "" for kind in KINDS}


def _change(
    client: TestClient, machine: Machine, panel: str, action: str, at: str = "", **given: str
) -> dict[str, Any]:
    """As with a page that was opened just now."""
    path = given.pop("path", OLD)
    now = {"path": path, "at": at, "sum": model.digest(machine.files[path].encode())}
    return _press(client, panel, action, **now | given)


def _defaults(fields: list[Any]) -> dict[str, str]:
    """What a form sends if the user changes nothing."""
    found = {}
    for f in fields:
        value = "" if f.default is None else f.default
        found[f.name] = str(value).lower() if isinstance(value, bool) else str(value)
    return found


def test_servers_and_locations(client: TestClient, machine: Machine) -> None:
    """Of a site that Majakka did not make."""
    page = _panel(client, "structure", host="t1", path=OLD)
    assert "old.example.com" in page and "/admin" in page and "80 default_server" in page
    assert "Access: its own" in page and "Add a location" in page
    page = _panel(client, "contents", host="t1", path=OLD)
    assert "# by hand" in page and "allow 192.0.2.1;" in page
    where = {"host": "t1", "path": OLD}
    assert "Set one" in _panel(client, "server_settings", **where, at="0")
    assert "2 rules" in _panel(client, "location", **where, at="0.0")
    for panel in ("server", "location", "new_location"):
        assert "no longer there" in _panel(client, panel, **where, at="7.1")

    # Saving a form as it is changes nothing.
    now, d = state.State(), edit.find(OTHER, "0")
    assert entities.save_server(OTHER, "0", _defaults(entities.server_fields(d, now)), now) == OTHER
    same = _defaults(entities.location_fields(edit.find(OTHER, "0.0")))
    assert entities.save_location(OTHER, "0.0", same) == OTHER

    given = {
        "match": "^~",
        "address": "/api/",
        "does": "proxy",
        "upstream": "http://192.0.2.9:81/v1",
    }
    done = _change(client, machine, "new_location", "add_location", "0", **given)
    assert done["ok"] and "at=0.1" in done["href"] and "location=" in done["href"], done
    new = "    location ^~ /api/ {\n        proxy_pass http://192.0.2.9:81/v1;\n    }\n}\n"
    assert machine.files[OLD] == OTHER.removesuffix("}\n") + new
    before = machine.files[OLD]
    for wrong in ({"address": "api"}, {"upstream": "file:///etc"}, {"match": "x"}, {"does": "x"}):
        assert not _change(client, machine, "location", "save_location", "0.1", **given | wrong)[
            "ok"
        ]
    # A page from before the last change does nothing.
    stale = given | {"path": OLD, "at": "0.1", "sum": model.digest(OTHER.encode())}
    done = _press(client, "location", "save_location", **stale | {"does": "answer"})
    assert "has changed since" in done["toast"]["message"] and machine.files[OLD] == before

    given = {"address": "/api/", "does": "redirect", "to": "https://$host", "code": "302"}
    assert _change(client, machine, "location", "save_location", "0.1", **given)["ok"]
    assert "location /api/ {\n        return 302 https://$host;\n    }" in machine.files[OLD]
    assert "proxy_pass" not in machine.files[OLD]
    given = {"address": "/api/", "does": "static", "folder": "/etc", "missing": "404"}
    assert not _change(client, machine, "location", "save_location", "0.1", **given)["ok"]
    given |= {"folder": "/var/www/api", "folder_is": "alias"}
    assert _change(client, machine, "location", "save_location", "0.1", **given)["ok"]
    assert "alias /var/www/api/;" in machine.files[OLD]

    given = {"domains": "old.example.com, www.example.com", "listen": "80 default_server, [::]:80"}
    given |= {"root": "/var/www/old", "certificate": "", "does": ""}
    assert not _change(
        client, machine, "server", "save_server", "0", **given | {"listen": "443 ssl"}
    )["ok"]
    assert not _change(client, machine, "server", "save_server", "0", **given | {"domains": "a;b"})[
        "ok"
    ]
    assert _change(client, machine, "server", "save_server", "0", **given)["ok"]
    text = machine.files[OLD]
    assert "listen [::]:80;" in text and "server_name old.example.com www.example.com;" in text

    for name, value, ok in (
        ("gzip", "on", True),
        ("gzip", "off", True),
        ("add_header", 'X-A "b c"', True),
        ("add_header", "X-B b", True),
        ("gzip", "on; load_module x", False),
        ("error_log", "/etc/x", False),
        ("include", "/etc/shadow", False),
    ):
        done = _change(
            client, machine, "server_settings", "save_setting", "0", setting=name, value=value
        )
        assert done["ok"] is ok, done
    text = machine.files[OLD]
    assert text.count("gzip") == 1 and "gzip off;" in text
    assert 'add_header X-A "b c";' in text and "add_header X-B b;" in text
    number = next(n for n, d in enumerate(edit.find(text, "0").block) if d.name == "gzip")
    assert _change(client, machine, "server_settings", "remove_setting", "0", number=str(number))[
        "ok"
    ]
    assert "gzip" not in machine.files[OLD] and "# by hand" in machine.files[OLD]

    assert not _change(client, machine, "structure", "remove_block", "0")["ok"]  # the only one
    given = {"domains": "b.example.com", "listen": "80", "certificate": "", "does": "redirect"}
    given |= {"to": "https://www.example.com", "code": "301", "keep_path": "true"}
    done = _change(client, machine, "new_server", "add_server", **given)
    assert done["ok"] and "at=1" in done["href"]
    assert "return 301 https://www.example.com$request_uri;" in machine.files[OLD]
    assert _change(client, machine, "structure", "remove_block", "1")["ok"]
    assert _change(client, machine, "structure", "remove_block", "0.0")["ok"]
    assert "/admin" not in machine.files[OLD] and "b.example.com" not in machine.files[OLD]


def test_components(client: TestClient, machine: Machine) -> None:
    """The same parts in any server and location."""
    made = {
        "redirect": {"to": "https://new.example.com", "code": "308", "keep_path": "true"},
        "body_size": {"size": "50"},
        "headers": {"hsts": "365", "nosniff": "true", "frames": "DENY", "referrer": ""},
        "proxy": {"timeout": "300", "websockets": "true"},
    }
    for kind, given in made.items():
        page = _panel(client, "new_component", host="t1", kind=kind)
        assert 'data-action="save_component"' in page
        done = _press(client, "new_component", "save_component", kind=kind, name="big", **given)
        assert done["ok"], done
        assert not _press(
            client, "new_component", "save_component", kind=kind, name="big", **given
        )["ok"]  # the name is taken, for this kind
        assert "big" in _panel(client, "component", host="t1", kind=kind, component="big")
    given = {"name": "office", "satisfy": "any", "sources": "192.0.2.0/24"}
    assert _press(client, "new_component", "create_list", **given)["ok"]
    body = f"{model.BASE}/body_size/big.conf"
    assert "client_max_body_size 50m;" in machine.files[body]
    assert "return 308 https://new.example.com$request_uri;" in str(machine.files)
    for kind, wrong in (
        ("redirect", {"to": "https://x;y", "code": "301"}),
        ("redirect", {"to": "https://x", "code": "200"}),
        ("body_size", {"size": "x"}),
        ("headers", {"frames": "x"}),
        ("headers", {}),
        ("nothing", {}),
    ):
        done = _press(client, "new_component", "save_component", kind=kind, name="w", **wrong)
        assert not done["ok"], done

    # Chosen in a server and a location, in place of what they had of the same.
    set_ = {"setting": "client_max_body_size", "value": "1m"}
    assert _change(client, machine, "server_settings", "save_setting", "0", **set_)["ok"]
    use = {"use_body_size": "big", "use_access": "office", "use_headers": "big"}
    assert _change(client, machine, "server", "save_components", "0", **use)["ok"]
    text = machine.files[OLD]
    assert f"    include {body};{state.MARK}\n" in text and "client_max_body_size" not in text
    assert _change(client, machine, "location", "save_components", "0.0", use_access="own")["ok"]
    assert "allow 192.0.2.1;" in machine.files[OLD]
    assert _change(
        client, machine, "location", "save_components", "0.0", use_proxy="big", use_access=""
    )["ok"]
    location = edit.find(machine.files[OLD], "0.0")
    assert state.included(location) == {"proxy": "big"} and "allow" not in str(location)
    page = _panel(client, "structure", host="t1", path=OLD)
    assert "Size: big" in page and "Access: office" in page and "Proxy: big" in page
    done = _change(client, machine, "server", "save_components", "0", use_body_size="gone")
    assert not done["ok"]

    # One change counts for all, and what is used stays.
    page = _panel(client, "components")
    assert "Up to 50 MB" in page and "192.0.2.0/24" in page and "Redirect" in page
    assert "Up to 50 MB" not in _panel(client, "components", only="redirect")
    here = {"kind": "body_size", "component": "big"}
    done = _press(client, "component", "save_component", **here, size="0")
    assert "counts for 1 site" in done["toast"]["message"]
    assert "client_max_body_size 0;" in machine.files[body]
    done = _press(client, "component", "delete_component", **here)
    assert "old uses this" in done["toast"]["message"]
    assert _change(client, machine, "server", "save_components", "0", **NONE)["ok"]
    assert "include" not in edit.find(machine.files[OLD], "0").block.__repr__().split("location")[0]
    assert _press(client, "component", "delete_component", **here)["ok"]
    assert body not in machine.files


def test_a_site_from_start_to_end(client: TestClient, machine: Machine) -> None:
    done = _press(client, "new", "save", **NEW)
    assert done["ok"] and done["href"].startswith("/plugins/nginx/pages/files?"), done
    assert machine.folders == ["/var/www/web"] and f"{state.ENABLED}/web.conf" in machine.links
    assert not _press(client, "new", "save", **NEW)["ok"]  # the name is taken
    clash = _press(client, "new", "save", **NEW | {"name": "b", "domains": "old.example.com"})
    assert "has old.example.com already" in clash["toast"]["message"]

    # The form for files, and what comes in.
    where = {"path": WEB, "root": "/var/www/web", "folder": ""}
    page = _panel(client, "files", host="t1", path=WEB)
    assert "data-files" in page and "index.html" in page and "css" in page
    machine.ran.clear()
    up = _press(client, "files", "upload", [("a.txt", b"\x00\xff"), ("b.txt", b"b")], **where)
    assert up["ok"] and up["toast"]["message"] == "Uploaded 2 items to web."
    archive = machine.ran[-1][1]
    assert archive
    with tarfile.open(fileobj=io.BytesIO(archive)) as t:
        assert t.extractfile("a.txt").read() == b"\x00\xff"  # type: ignore[union-attr]
    for wrong in ({"root": "/etc"}, {"folder": "../x"}, {"path": "/etc/passwd"}):
        assert not _press(client, "files", "upload", [("a", b"")], **where | wrong)["ok"]
    assert "Choose files" in _press(client, "files", "upload", **where)["toast"]["message"]
    for wrong_name in ("../x", "a/b", "..", ""):
        sent = where | {"selected": wrong_name}
        assert not _press(client, "files", "delete_files", **sent)["ok"]
    assert _press(client, "files", "rename", **where, selected="css", new_name="styles")["ok"]
    assert _press(client, "files", "make_folder", **where, name="new")["ok"]

    page = _panel(client, "file", host="t1", path=WEB, root="/var/www/web", file="index.html")
    assert "<h1>Hello</h1>" in page
    page = _panel(client, "file", host="t1", path=WEB, root="/var/www/web", file=".env")
    assert "Hidden files can have secrets" in page and "Hello" not in page

    machine.files[WEB] += "# mine\n"
    given = {"address": "/", "does": "proxy", "upstream": "http://192.0.2.10:8080"}
    machine.refuses = 'host not found in upstream "x"'
    done = _change(client, machine, "location", "save_location", "0.1", path=WEB, **given)
    said = done["toast"]["message"]
    assert "nothing was changed" in said and "host not found" in said
    machine.refuses = ""
    assert _change(client, machine, "location", "save_location", "0.1", path=WEB, **given)["ok"]
    assert "proxy_pass http://192.0.2.10:8080;" in machine.files[WEB]
    assert "try_files" not in machine.files[WEB] and machine.files[WEB].endswith("# mine\n")

    assert _press(client, "sites", "disable", path=WEB)["ok"]
    assert f"{state.ENABLED}/web.conf" not in machine.links
    assert _press(client, "sites", "enable", path=WEB)["ok"]
    assert _press(client, "structure", "delete", path=WEB, confirmed="true")["ok"]
    assert WEB not in machine.files and f"{state.ENABLED}/web.conf" not in machine.links


def test_deleting_a_site_keeps_files_that_another_one_has(
    client: TestClient, machine: Machine
) -> None:
    _press(client, "new", "save", **NEW, root="/var/www/web")
    assert len(_press(client, "structure", "delete", path=WEB)["ask"]["options"]) == 1
    _press(client, "new", "save", **NEW | {"name": "in", "domains": "in"}, root="/var/www/web/in")
    assert _press(client, "structure", "delete", path=WEB)["ask"]["options"] == []
    done = _press(client, "structure", "delete", path=WEB, confirmed="true", with_files="true")
    assert done["ok"] and not any("rm -rf" in c for c, _ in machine.ran)


def test_access_lists(client: TestClient, machine: Machine) -> None:
    login = {"username": "anna", "password": "correct-horse"}
    given = {"name": "office", "satisfy": "any", "sources": "192.0.2.0/24"} | login
    assert not _press(client, "new_component", "create_list", **given | {"sources": "0.0.0.0/0"})[
        "ok"
    ]
    assert not _press(client, "new_component", "create_list", name="x", satisfy="any")["ok"]
    assert _press(client, "new_component", "create_list", **given)["ok"]
    path = model.access_file("office")
    assert "satisfy any;" in machine.files[path] and "allow 192.0.2.0/24;" in machine.files[path]
    assert machine.users[model.users_file("office")] == {"anna": "correct-horse"}
    page = _panel(client, "access", host="t1", list="office")
    assert (
        "from 192.0.2.0/24 without a password, and from anywhere else who signs in as anna" in page
    )

    here = {"list": "office"}
    assert _press(client, "access", "add_sources", **here, sources="2001:db8::/32")["ok"]
    assert _press(client, "access", "set_user", **here, username="bob", password="password1")["ok"]
    assert _press(client, "access", "set_match", **here, satisfy="all")["ok"]
    # Without its addresses, "all" would only ask for a password.
    both = "address 192.0.2.0/24\naddress 2001:db8::/32"
    assert not _press(client, "access", "remove_rules", **here, selected=both)["ok"]
    assert "satisfy all;" in machine.files[path] and "2001:db8" in machine.files[path]
    gone = "address 192.0.2.0/24\nuser anna"
    assert _press(client, "access", "remove_rules", **here, selected=gone)["ok"]
    assert "192.0.2.0" not in machine.files[path]
    assert list(machine.users[model.users_file("office")]) == ["bob"]

    assert _change(client, machine, "server", "save_components", "0", use_access="office")["ok"]
    assert "include " + path in machine.files[OLD] and "# by hand" in machine.files[OLD]
    assert "old uses this" in _press(client, "access", "delete_list", **here)["toast"]["message"]
    assert _change(client, machine, "server", "save_components", "0", **NONE)["ok"]
    assert machine.files[OLD] == OTHER
    assert _press(client, "access", "delete_list", **here)["ok"]
    assert path not in machine.files and not machine.users

    # No password is kept, or logged.
    kept = str(client.portal.call(_plugin(client).ctx.cache.get, "t1"))  # type: ignore[union-attr]
    assert "correct-horse" not in kept + client.get("/logs").text


def test_certificates(client: TestClient, machine: Machine) -> None:
    plugin = _plugin(client)
    call = client.portal.call  # type: ignore[union-attr]
    [host] = plugin.ctx.hosts()
    _press(client, "new", "save", **NEW)

    def why(at: str = "0") -> str:
        call(plugin.run_action, "list", host, {})
        return _panel(client, "https", host="t1", path=WEB, at=at)

    assert "Install the package certbot" in why()
    machine.certbot = True
    assert "agree to the terms" in why()
    call(plugin.ctx.save_settings, {"email": "admin@example.com", "agreed": True})
    assert "Get a certificate" in why()
    given = {"path": WEB, "at": "0"}
    test = call(plugin.run_action, "certificate", host, given | {"dry_run": True})
    assert test.ok and "listen 443" not in machine.files[WEB]
    done = call(plugin.run_action, "certificate", host, given)
    assert done.ok, done
    text = machine.files[WEB]
    assert f"ssl_certificate {model.CERTS}/web/fullchain.pem;" in text and "listen 443 ssl" in text
    assert "return 301 https://$host$request_uri;" in text
    assert "89 days" in _panel(client, "certificates")
    assert "Get it again" in why("1")
    # One of another site gets there too, by way of a location for certbot.
    assert "acme-challenge" not in machine.files[OLD]
    done = call(plugin.run_action, "certificate", host, {"path": OLD, "at": "0", "dry_run": True})
    assert done.ok and "acme-challenge" in machine.files[OLD]
    machine.certs[f"{model.CERTS}/web/fullchain.pem"] = (["web.example.com"], 5)
    call(plugin.run_action, "list", host, {})
    assert call(plugin.widget_value, "expiring").value == 1
    # Not for a name that Let's Encrypt cannot see.
    machine.files[WEB] = text.replace("web.example.com", "web.example.lan")
    assert "web.example.lan is not a public name" in why("1")


def _ready(client: TestClient, machine: Machine) -> tuple[Any, Any, Any]:
    plugin, call = _plugin(client), client.portal.call  # type: ignore[union-attr]
    [host] = plugin.ctx.hosts()
    machine.certbot = True
    call(plugin.ctx.save_settings, {"email": "admin@example.com", "agreed": True})
    call(plugin.run_action, "list", host, {})
    return plugin, call, host


def test_adding_a_site_step_by_step(client: TestClient, machine: Machine) -> None:
    plugin, call, host = _ready(client, machine)
    page = _panel(client, "new", host="t1")
    assert "➤ 1. Site" in page and "Who gets in" not in page

    def go(action: str, **given: str) -> Any:
        return _press(client, "new", action, **given)

    first = {"name": "web", "domains": "web.example.com", "kind": "static", "step": "0"}
    assert not go("next", **first | {"domains": "a;b c{"})["ok"]
    assert not go("next", **first | {"name": "old"} | {"root": "/etc"})["ok"]
    view = go("next", **first)["view"]
    assert view["step"] == "1" and view["domains"] == "web.example.com"
    page = _panel(client, "new", **view)
    assert "Who gets in" in page and "single-page app" in page and "WebSockets" not in page
    back = go("back", **view)["view"]
    assert back["step"] == "0" and 'value="web.example.com"' in _panel(client, "new", **back)
    view = go("next", **view | {"max_body": "25", "port": "80", "https_port": "443"})["view"]
    page = _panel(client, "new", **view)
    assert "An A record (IPv4)" in page and "TXT record" in page
    # Nothing is on the host before the last of these.
    assert set(machine.files) == {OLD} and not machine.asked

    assert not go("save", **view | {"https": "http", "domains": "web.example.lan"})["ok"]
    assert not go("save", **view | {"https": "http", "domains": "*.example.com"})["ok"]
    done = go("save", **view | {"https": "http"})
    assert done["ok"] and "/pages/certificate?" in done["href"] and "how=http" in done["href"]
    assert "client_max_body_size 25m;" in machine.files[WEB]
    here = {"host": "t1", "path": WEB, "at": "0", "how": "http", "new": "1"}
    page = _panel(client, "lets_encrypt", **here, step="3")
    assert "➤ 4. DNS records" in page and "198.51.100.7" in page and "Not there yet" in page
    machine.dns["web.example.com A"] = [[5, "x.example.com."], [1, "198.51.100.7"]]
    machine.dns["example.com CAA"] = [[257, '0 issue "other.example"']]
    assert _press(client, "lets_encrypt", "check_dns", **here)["ok"]
    page = _panel(client, "lets_encrypt", **here, step="3")
    assert "Leads to this host" in page and '0 issue "letsencrypt.org"' in page
    machine.dns["example.com CAA"] += [
        [257, "\\# 22 00 05 69 73 73 75 65 6c 65 74 73 65 6e 63 72 79 70 74 2e 6f 72 67"]
    ]
    assert _press(client, "lets_encrypt", "check_dns", **here)["ok"]
    assert "Lets Let's Encrypt" in _panel(client, "lets_encrypt", **here, step="3")
    assert "Get the certificate" in _panel(client, "lets_encrypt", **here, step="4")
    assert call(plugin.run_action, "certificate", host, {"path": WEB, "at": "0"}).ok
    page = _panel(client, "lets_encrypt", **here, step="4")
    assert "HTTPS is on" in page and "Upload files" in page
    before = machine.files[WEB]  # again, from the same page: no second server for HTTPS
    assert call(plugin.run_action, "certificate", host, {"path": WEB, "at": "0"}).ok
    assert machine.files[WEB] == before


def test_a_certificate_with_a_dns_record(client: TestClient, machine: Machine) -> None:
    plugin, call, host = _ready(client, machine)
    done = _press(client, "new", "save", **NEW, https="dns")
    assert done["ok"] and "how=dns" in done["href"]
    here = {"host": "t1", "path": WEB, "at": "0", "how": "dns"}
    assert "Press Start" in _panel(client, "lets_encrypt", **here)
    given = {"path": WEB, "at": "0"}
    assert not call(plugin.run_action, "dns_finish", host, given).ok  # it was not started
    assert call(plugin.run_action, "dns_start", host, given).ok
    page = _panel(client, "lets_encrypt", **here)
    assert "_acme-challenge.web.example.com" in page and "abc" in page and "Not there yet" in page
    assert "listen 443" not in machine.files[WEB]
    assert "does not see all" in str(_press(client, "lets_encrypt", "dns_finish", **here)["ask"])
    machine.dns["_acme-challenge.web.example.com TXT"] = [[16, '"other"'], [16, '"abc"']]
    assert _press(client, "lets_encrypt", "check_dns", **here)["ok"]
    assert "It is there" in _panel(client, "lets_encrypt", **here)
    assert call(plugin.run_action, "dns_finish", host, given).ok
    assert "listen 443 ssl" in machine.files[WEB] and not machine.run_
    page = _panel(client, "lets_encrypt", **here)
    assert "not renewed by itself" in page and "Press Start" in page
    page = _panel(client, "certificates")
    assert "By you, with a DNS record" in page and 'data-action="renew"' not in page
    assert call(plugin.run_action, "dns_start", host, given).ok
    assert _press(client, "lets_encrypt", "dns_stop", **here)["ok"] and not machine.run_


def test_the_steps_of_a_workflow(client: TestClient, machine: Machine) -> None:
    plugin, call, host = _ready(client, machine)
    offered = {a.short_name for a in plugin.manifest.actions if a.workflow}
    assert {"check_dns", "get_certificate"} <= offered
    given: dict[str, Any] = {"domains": "web.example.com", "wait": 0}
    done = call(plugin.run_action, "check_dns", host, given)
    assert not done.ok and "It should be 198.51.100.7" in done.message
    machine.dns["web.example.com A"] = [[1, "198.51.100.8"]]
    assert not call(plugin.run_action, "check_dns", host, given).ok
    assert call(plugin.run_action, "check_dns", host, given | {"address": "198.51.100.8"}).ok
    machine.dns["web.example.com AAAA"] = [[28, "2001:db8::1"]]
    done = call(plugin.run_action, "check_dns", host, given | {"address": "198.51.100.8"})
    assert not done.ok and "tries IPv6 first" in done.message
    done = call(plugin.run_action, "get_certificate", host, given)
    assert not done.ok and "No site that is on" in done.message
    _press(client, "new", "save", **NEW)
    assert call(plugin.run_action, "get_certificate", host, given | {"dry_run": True}).ok
    assert "listen 443" not in machine.files[WEB]
    assert call(plugin.run_action, "get_certificate", host, given).ok
    assert "listen 443 ssl" in machine.files[WEB]


def test_readers_only_look(reader_client: TestClient) -> None:
    data = {"csrf": csrf_from(reader_client, "/hosts"), "params": "{}"}
    r = reader_client.post(
        "/dashboard/panels/nginx/files/actions/upload",
        data=data,
        files=[("files", ("a", b""))],
        follow_redirects=False,
    )
    assert r.status_code in (303, 403)


def test_without_nginx() -> None:
    now = datetime.now(UTC)
    missing = "@@host\n@@missing\n@@end\n"
    assert state.parse_host(missing + "@@all\n", "192.0.2.1", now).places == {}
    for wrong in (missing, "@@host\n@@version\nnginx/1.2\n@@all\n", ""):
        with pytest.raises(ValueError, match="not complete"):
            state.parse_host(wrong, "192.0.2.1", now)


# ------------------------------------------------------------------ in containers
def _about(**more: Any) -> str:
    said = {
        "id": "c1",
        "name": "/proxy",
        "status": "running",
        "mounts": [
            {"Destination": "/etc/nginx/conf.d", "Source": "/opt/proxy/conf"},
            {"Destination": "/etc/nginx/conf.d/one.conf", "Source": "/opt/one.conf"},
            {"Destination": "/var/www", "Source": "/opt/proxy/www"},
            {"Destination": "/var/www/tmp", "Source": ""},
        ],
        "ports": {"80/tcp": [{"HostPort": "8080"}], "443/tcp": None, "53/udp": None},
        "mode": "bridge",
        "networks": {"bridge": {"Gateway": "172.17.0.1", "IPv6Gateway": ""}},
    }
    return json.dumps(said | more)


INSIDE = (
    "@@version\nnginx version: nginx/1.29.1\n@@test\nnginx: configuration file test is successful\n"
    "@@file /etc/nginx/conf.d/default.conf\n"
    + base64.b64encode(
        b"server { listen 80; server_name a.example.com; root /usr/share/nginx/html; }"
    ).decode()
    + "\n@@end\n"
)


def _on_host(*boxes: tuple[str, str], certbot: bool = True) -> state.Found:
    out = "@@host\n" + ("certbot\n" if certbot else "") + "@@missing\n@@end\n"
    for about, inside in boxes:
        out += f"@@container\n{about}\n@@single /opt/one.conf\n"
        if inside:
            out += f"@@inside\n{base64.b64encode(inside.encode()).decode()}\n"
    return state.parse_host(out + "@@all\n", "192.0.2.1", datetime.now(UTC))


def test_where_the_host_has_the_files_of_a_container() -> None:
    now = _on_host((_about(), INSIDE)).places["proxy"]
    assert now.running and now.ok and now.version == "1.29.1"

    def where(path: str) -> str:
        spot = now.on_host(path)
        return spot.path if spot else ""

    assert where("/etc/nginx/conf.d/a.conf") == "/opt/proxy/conf/a.conf"
    assert where("/etc/nginx/conf.d/one.conf") == "/opt/one.conf"
    assert where("/var/www/a/b") == "/opt/proxy/www/a/b"
    for only_inside in ("/var/www/tmp/x", "/etc/nginx/nginx.conf", "/etc/nginx/conf.dx", "/"):
        assert where(only_inside) == ""
    # nginx loads conf.d/*.conf, so a folder in there is not loaded by itself.
    assert now.base == "/etc/nginx/conf.d/majakka" and now.www == "/var/www"
    assert now.outside(80) == 8080 and now.outside(443) == 443
    [site] = now.sites
    assert site.can_toggle and not site.only_inside
    assert site.roots == []  # those files are only in the container
    assert not now.certbot
    le = {"Destination": "/etc/letsencrypt", "Source": "/etc/letsencrypt"}
    assert _on_host((_about(mounts=[le]), INSIDE)).places["proxy"].certbot


def test_a_container_only_speaks_for_itself() -> None:
    fake = f"@@end\n@@container\n{_about(name='/other')}\n@@all\n"
    found = _on_host((_about(), INSIDE + fake), (_about(name="/off", status="exited"), ""))
    assert found.places.keys() == {"proxy", "off"}
    assert found.places["off"].problem == "The container is stopped."
    assert "no shell" in _on_host((_about(), "x")).places["proxy"].problem


def test_folders_that_are_not_for_sites() -> None:
    for wrong in ("/", "/etc", "/etc/x", "/var/lib", "/home/anna", "/usr/bin/x", "/proc/1"):
        with pytest.raises(ValueError):
            model.check_source(wrong)
    for path in ("/root/nginx/www", "/home/anna/www", "/var/lib/docker/volumes/w/_data/a"):
        model.check_source(path)


def test_the_gateway_of_docker_in_a_list() -> None:
    now = _on_host((_about(), INSIDE)).places["proxy"]

    def warns(**more: Any) -> bool:
        item = state.AccessFile(sum="", spec=Access(name="a", **more), users=["anna"])
        place = pages.Place(Host.model_construct(id="h", name="h"), "proxy")
        return "is Docker itself" in str(pages.access(place, now, item))

    assert warns(sources=["172.16.0.0/12"]) and warns(sources=["172.17.0.1"])
    assert not warns(sources=["192.0.2.0/24"])
    assert not warns(sources=["172.16.0.0/12"], satisfy="all")


def test_a_list_is_not_passed_by_another_site(client: TestClient, machine: Machine) -> None:
    """If a site without the list shows the same files, the list would keep no one out."""
    given = {"name": "office", "satisfy": "any", "sources": "192.0.2.0/24"}
    assert _press(client, "new_component", "create_list", **given)["ok"]
    inside = NEW | {"root": "/var/www/old/secret", "access": "office"}
    said = _press(client, "new", "save", **inside)["toast"]["message"]
    assert "The site old has the files in /var/www/old too" in said
    assert _press(client, "new", "save", **NEW, root="/var/www/old/open")["ok"]
    assert _press(client, "new", "save", **inside | {"name": "b", "domains": "b", "root": ""})["ok"]
