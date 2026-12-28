"""The nginx plugin: what it takes from users, what it writes, and its pages, with a host that is
only a few files in memory. What nginx makes of it is in test_nginx_real.py."""

from __future__ import annotations

import base64
import io
import json
import tarfile
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.models import Host
from majakka.core.plugins import UploadedFile
from majakka.core.transport.base import CommandResult
from majakka.plugins.nginx import NginxPlugin, files, model, pages, state
from majakka.plugins.nginx.conf import ConfError, parse, servers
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


def test_the_access_list_of_a_site_from_elsewhere() -> None:
    line = f"    include {model.ACCESS}/office.conf;  # from Majakka\n"
    once = state.set_access(OTHER, "office")
    assert once == OTHER.replace("server {\n", "server {\n" + line)
    assert state.set_access(once, "office") == once
    assert state.set_access(once, "") == OTHER
    other = state.set_access(once, "home")
    assert "office" not in other and other.count("include") == 1
    # On one line, and next to a comment.
    short = "server { listen 80; }"
    assert len(parse(state.set_access(short, "office"))[0].block) == 2
    assert "include" not in state.set_access(state.set_access(short, "office"), "")
    both = state.set_access("server { # mine\n listen 80; }", "office")
    assert "# mine" in both and parse(both)[0].block[0].name == "include"
    # A redirect has nothing to protect.
    moved = "server { return 301 https://x.example.com$request_uri; }"
    assert state.set_access(moved, "office") == moved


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
    site = Site(name="web", domains=["web.example.com"], root="/var/www/web", access="office")
    text = model.render_site(site, model.Host())
    assert model.read_spec(Site, text) == (site, False)
    assert model.read_spec(Site, text.replace("listen 80;", "listen 81;")) == (site, True)
    assert model.read_spec(Site, OTHER) == (None, False)
    assert model.read_spec(Site, text.replace('"name":"web"', '"nome":"web"')) == (None, False)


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
        self.refuses, self.certbot = "", False
        self.ran: list[tuple[str, bytes | None]] = []
        self.folders: list[str] = []

    async def __aenter__(self) -> Machine:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    def read(self) -> str:
        out = "@@host\n" + ("certbot\n" if self.certbot else "")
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

    async def run(
        self,
        command: str,
        *,
        timeout: float = 300,
        sudo: bool = False,
        stdin: bytes | None = None,
    ) -> CommandResult:
        assert sudo
        self.ran.append((command, stdin))
        if command == state.READ_COMMAND:
            return CommandResult(0, self.read(), "")
        if command == "CHANGE":
            return CommandResult(0, self.apply(), "")
        if command == state.read_file_command(state.State(), f"{state.SITES}/old"):
            data = base64.b64encode(self.files[f"{state.SITES}/old"].encode()).decode()
            return CommandResult(0, data, "")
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
    return r.text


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
    assert "No access lists yet" in _panel(client, "access_lists")
    for path in ("/plugins/nginx", "/plugins/nginx/pages/new", "/plugins/nginx/pages/new_list"):
        assert client.get(path).status_code == 200
    # Of a site that Majakka did not make, only some things can change.
    page = _panel(client, "site", host="t1", path=f"{state.SITES}/old")
    assert "Majakka did not make this site" in page and "rules of their own" in page
    assert not _press(client, "site", "delete", path=f"{state.SITES}/old")["ok"]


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

    # A change by hand is not overwritten without asking.
    machine.files[WEB] += "# mine\n"
    edit = NEW | {"path": WEB, "kind": "proxy", "upstream": "http://192.0.2.10:8080"}
    assert "has changed meanwhile" in _press(client, "site", "save", **edit)["toast"]["message"]
    assert "Overwrite" in _press(client, "site", "save", **edit)["ask"]["text"]
    assert machine.files[WEB].endswith("# mine\n")
    assert _press(client, "site", "save", **edit, confirmed="true")["ok"]
    assert "proxy_pass http://192.0.2.10:8080;" in machine.files[WEB]

    machine.refuses = 'host not found in upstream "x"'
    said = _press(client, "site", "save", **edit)["toast"]["message"]
    assert "nothing was changed" in said and "host not found" in said
    machine.refuses = ""

    assert _press(client, "sites", "disable", path=WEB)["ok"]
    assert f"{state.ENABLED}/web.conf" not in machine.links
    assert _press(client, "sites", "enable", path=WEB)["ok"]
    assert _press(client, "site", "delete", path=WEB)["ask"]["options"] == []  # a proxy
    assert _press(client, "site", "delete", path=WEB, confirmed="true")["ok"]
    assert WEB not in machine.files and f"{state.ENABLED}/web.conf" not in machine.links


def test_deleting_a_site_keeps_files_that_another_one_has(
    client: TestClient, machine: Machine
) -> None:
    _press(client, "new", "save", **NEW, root="/var/www/web")
    assert len(_press(client, "site", "delete", path=WEB)["ask"]["options"]) == 1
    _press(client, "new", "save", **NEW | {"name": "in", "domains": "in"}, root="/var/www/web/in")
    assert _press(client, "site", "delete", path=WEB)["ask"]["options"] == []
    done = _press(client, "site", "delete", path=WEB, confirmed="true", with_files="true")
    assert done["ok"] and not any("rm -rf" in c for c, _ in machine.ran)


def test_access_lists(client: TestClient, machine: Machine) -> None:
    login = {"username": "anna", "password": "correct-horse"}
    given = {"name": "office", "satisfy": "any", "sources": "192.0.2.0/24"} | login
    assert not _press(client, "new_list", "create_list", **given | {"sources": "0.0.0.0/0"})["ok"]
    assert not _press(client, "new_list", "create_list", name="x", satisfy="any")["ok"]
    assert _press(client, "new_list", "create_list", **given)["ok"]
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

    old = f"{state.SITES}/old"
    assert _press(client, "site", "attach", path=old, access="office")["ok"]
    assert "include " + path in machine.files[old] and "# by hand" in machine.files[old]
    assert (
        "old uses this list" in _press(client, "access", "delete_list", **here)["toast"]["message"]
    )
    assert _press(client, "site", "attach", path=old, access="")["ok"]
    assert machine.files[old] == OTHER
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

    def why() -> str:
        call(plugin.run_action, "list", host, {})
        return _panel(client, "https", host="t1", path=WEB)

    assert "Install the package certbot" in why()
    machine.certbot = True
    assert "agree to the terms" in why()
    call(plugin.ctx.save_settings, {"email": "admin@example.com", "agreed": True})
    assert "Get a certificate" in why()
    test = call(plugin.run_action, "certificate", host, {"path": WEB, "dry_run": True})
    assert test.ok and "listen 443" not in machine.files[WEB]
    done = call(plugin.run_action, "certificate", host, {"path": WEB})
    assert done.ok, done
    assert f"ssl_certificate {model.CERTS}/web/fullchain.pem;" in machine.files[WEB]
    assert "return 301 https://$host$request_uri;" in machine.files[WEB]
    assert "89 days" in _panel(client, "certificates")
    machine.certs[f"{model.CERTS}/web/fullchain.pem"] = (["web.example.com"], 5)
    call(plugin.run_action, "list", host, {})
    assert call(plugin.widget_value, "expiring").value == 1
    assert "listen 443 ssl" in machine.files[WEB]
    # Not for a name that Let's Encrypt cannot see.
    edit = NEW | {"path": WEB, "domains": "web.example.lan", "certificate": "web"}
    assert _press(client, "site", "save", **edit)["ok"]
    assert "cannot check web.example.lan" in _panel(client, "https", host="t1", path=WEB)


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
    assert _press(client, "new_list", "create_list", **given)["ok"]
    inside = NEW | {"root": "/var/www/old/secret", "access": "office"}
    said = _press(client, "new", "save", **inside)["toast"]["message"]
    assert "The site old has the files in /var/www/old too" in said
    assert _press(client, "new", "save", **NEW, root="/var/www/old/open")["ok"]
    assert _press(client, "new", "save", **inside | {"name": "b", "domains": "b", "root": ""})["ok"]
