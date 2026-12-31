"""Hosts defined in the web UI and API, next to those from inventory plugins."""

from __future__ import annotations

import asyncio
import socket
import threading
from types import SimpleNamespace
from typing import Any

import asyncssh
import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from, drawer_get, drawer_post
from majakka.config import Settings
from majakka.core import ping as ping_module
from majakka.core.inventory import HostSpec
from majakka.core.plugins import FieldType, InputField, OSTypeSpec, Plugin, PluginManifest
from majakka.core.plugins.manager import LoadedPlugin
from majakka.core.runtime import Runtime
from majakka.main import create_app

REAL_PING = ping_module.ping  # conftest replaces it in every test
PASSWORD = "correct-horse-battery"
KEY = asyncssh.generate_private_key("ssh-ed25519").export_private_key().decode()

WEB01: dict[str, Any] = {
    "name": "web01.example.lan",
    "address": "192.0.2.10",
    "os_type": "linux",
    "ping": True,
    "tags": ["lab", "apt"],
    "settings": {"username": "majakka", "auth": "password", "password": PASSWORD},
}
FORM = {
    "name": "Web 01",
    "address": "192.0.2.10",
    "os_type": "linux",
    "ping": "yes",
    "tags": "lab, apt,",
    "linux.username": "majakka",
    "linux.auth": "key",
    "linux.ssh_key": KEY.replace("\n", "\r\n"),  # as browsers send it
    "linux.port": "2222",
    "windows.username": "",
}


def _runtime(c: TestClient) -> Runtime:
    return c.app.state.runtime  # type: ignore[attr-defined, no-any-return]


def _post(c: TestClient, path: str, data: dict[str, str]) -> Any:
    return drawer_post(c, path, {**data, "csrf": csrf_from(c, "/hosts/new")})


def _audit(c: TestClient) -> list[tuple[str, str, dict[str, Any]]]:
    entries = c.get("/api/audit", params={"area": "host"}).json()["entries"]
    return [(e["action"], e["subject"], e["detail"]) for e in entries]


def _vault(settings: Settings) -> set[str]:
    return {p.name for p in (settings.data_dir / "host-vault").glob("*")}


def _with(**settings: Any) -> dict[str, Any]:
    return {**WEB01, "settings": {**WEB01["settings"], **settings}}


def test_api_create_change_delete(client: TestClient, settings: Settings) -> None:
    c = client
    r = c.post("/api/hosts", json=WEB01)
    assert r.status_code == 201
    made = r.json()
    assert (made["id"], made["source"], made["tags"]) == (WEB01["name"], "majakka", ["apt", "lab"])
    assert made["settings"] == {
        "username": "majakka",
        "auth": "password",
        "port": 22,
        "skip_host_key_check": False,
    }
    path = f"/api/hosts/{made['id']}"
    assert c.get(path).json()["name"] == WEB01["name"]
    assert {t["id"] for t in c.get("/api/hosts").json()} == {"t1", made["id"]}
    assert c.post("/api/hosts", json=WEB01).status_code == 409

    # Without the password, the saved one stays.
    body = {**WEB01, "name": "renamed", "settings": {"username": "root", "auth": "password"}}
    changed = c.put(path, json=body).json()
    assert (changed["id"], changed["name"]) == (made["id"], "renamed")
    ref = changed["secret_refs"]["password"]
    assert _runtime(c).secrets.get(ref).reveal() == PASSWORD
    assert c.put(path, json={**WEB01, "id": "other"}).status_code == 422
    assert c.delete(path).status_code == 204
    assert _vault(settings) == set()
    assert c.get(path).status_code == c.delete(path).status_code == 404
    assert c.put(path, json=WEB01).status_code == 404
    assert _audit(c) == [
        ("host.delete", made["id"], {}),
        ("host.edit", made["id"], {"changed_settings": ["name", "username"]}),
        ("host.add", made["id"], {"os_type": "linux", "address": "192.0.2.10"}),
    ]


def test_secrets_are_encrypted_and_never_shown(client: TestClient, settings: Settings) -> None:
    c = client
    assert PASSWORD not in c.post("/api/hosts", json=WEB01).text
    path = f"/hosts/{WEB01['name']}/edit"
    for page in ("/api/hosts", "/hosts", path, "/api/audit"):
        assert PASSWORD not in c.get(page).text
    assert "saved: leave empty to keep" in drawer_get(c, path).text
    for file in settings.data_dir.rglob("*"):
        if file.is_file():
            assert PASSWORD.encode() not in file.read_bytes(), file
    # Login methods have their own vault, and it is not open to plugins.
    rt = _runtime(c)
    assert rt.auth.secrets.vault is not None
    rt.auth.secrets.vault.put("login_secret", "x")
    assert not rt.secrets.exists("login_secret")
    # An error does not repeat what was sent.
    r = c.post("/api/hosts", json={k: v for k, v in WEB01.items() if k != "ping"})
    assert r.status_code == 422 and "ping" in r.text and PASSWORD not in r.text


def test_changing_how_to_sign_in_drops_the_old_secret(
    client: TestClient, settings: Settings
) -> None:
    c = client
    c.post("/api/hosts", json=WEB01)
    path = f"/api/hosts/{WEB01['name']}"
    key = {"username": "majakka", "auth": "key"}
    r = c.put(path, json={**WEB01, "settings": key})
    assert r.status_code == 422 and "SSH private key: enter a value" in r.text
    assert len(_vault(settings)) == 1
    assert c.put(path, json={**WEB01, "settings": {**key, "ssh_key": KEY}}).status_code == 200
    assert _vault(settings) == {f"host.{WEB01['name']}.ssh_key.enc"}
    # Another OS type needs its own password, even if the field has the same name.
    c.put(path, json=WEB01)
    windows = {**WEB01, "os_type": "windows", "settings": {"username": "admin"}}
    assert "Password: enter a value" in c.put(path, json=windows).text
    windows["settings"]["password"] = "other"
    made = c.put(path, json=windows).json()
    assert (made["os_type"], made["connection"]["transport"]) == ("windows", "winrm")
    assert _runtime(c).secrets.get(made["secret_refs"]["password"]).reveal() == "other"


def test_docker_secret(client: TestClient, settings: Settings) -> None:
    settings.secrets_dir.mkdir()
    (settings.secrets_dir / "lab_password").write_text("from-docker\n", encoding="utf-8")
    made = client.post("/api/hosts", json=_with(password="secret:lab_password")).json()
    assert made["secret_refs"] == {"password": "lab_password"}
    assert _vault(settings) == set()


def test_hosts_survive_a_restart(client: TestClient, settings: Settings) -> None:
    client.post("/api/hosts", json=WEB01)
    with TestClient(create_app(settings)) as again:
        host = _runtime(again).inventory.get(WEB01["name"])
        assert host is not None
        secret = _runtime(again).secrets.get(host.secret_refs["password"])
        assert secret.reveal() == PASSWORD


def test_plugin_hosts_are_read_only(client: TestClient) -> None:
    c = client
    assert c.put("/api/hosts/t1", json=WEB01).status_code == 409
    assert c.delete("/api/hosts/t1").status_code == 409
    assert c.post("/api/hosts", json={**WEB01, "id": "t1"}).status_code == 409
    assert drawer_get(c, "/hosts/t1/edit").status_code == 404
    assert "/hosts/t1/edit" not in c.get("/hosts").text


LOCKED_KEY = (
    asyncssh.import_private_key(KEY).export_private_key("pkcs8-pem", passphrase="x").decode()
)


@pytest.mark.parametrize(
    "body",
    [
        {**WEB01, "name": ""},
        {**WEB01, "name": "???"},  # no id can be made from it
        {**WEB01, "id": "a/b"},
        {**WEB01, "tags": ["a,b"]},
        {**WEB01, "address": "two words"},
        {**WEB01, "address": "-oProxyCommand=x"},
        {**WEB01, "os_type": "toaster"},
        {**WEB01, "ping": None},
        {**WEB01, "plugins": ["nope"]},
        {**WEB01, "plugins": ["static_inventory"]},  # does not use hosts
        {**WEB01, "settings": {}},
        _with(username=""),
        _with(port=70000),
        _with(auth="none"),
        _with(skip_host_key_check="yes"),
        _with(unknown="x"),
        _with(auth="key", ssh_key="nonsense"),
        _with(auth="key", ssh_key=LOCKED_KEY),
        _with(password="secret:../x"),
        _with(password="secret:not_there"),
        # The master key must never be sent to a host as its password.
        _with(password="secret:majakka_secret_key"),
        _with(password="secret:key"),  # environment variable MAJAKKA_SECRET_KEY
        _with(password="secret:host.other.password"),
    ],
)
def test_bad_input_is_refused(client: TestClient, settings: Settings, body: dict[str, Any]) -> None:
    assert client.post("/api/hosts", json=body).status_code == 422
    assert len(client.get("/api/hosts").json()) == 1
    assert _vault(settings) == set()


def test_key_with_a_passphrase_is_explained(client: TestClient) -> None:
    r = client.post("/api/hosts", json=_with(auth="key", ssh_key=LOCKED_KEY))
    assert "has a passphrase" in r.text


def test_web_form(client: TestClient) -> None:
    c = client
    page = _post(c, "/hosts/new", FORM)
    assert "Saved Web 01." in page.text
    assert str(page.url).endswith("/hosts/web-01/host-keys")  # accept it next
    assert 'href="/hosts/web-01/edit"' in c.get("/hosts").text
    edit = drawer_get(c, "/hosts/web-01/edit").text
    assert 'value="apt, lab"' in edit and 'value="2222"' in edit and "saved: leave empty" in edit
    assert KEY.splitlines()[1] not in edit
    _post(c, "/hosts/web-01/edit", {**FORM, "linux.ssh_key": "", "ping": "no"})
    saved = c.get("/api/hosts/web-01").json()
    assert (saved["ping"], saved["ping_status"]) == (False, None)
    key = _runtime(c).secrets.get(saved["secret_refs"]["ssh_key"]).reveal()
    assert asyncssh.import_private_key(key + "\n") == asyncssh.import_private_key(KEY)
    assert "Deleted Web 01." in _post(c, "/hosts/web-01/delete", {}).text
    assert drawer_get(c, "/hosts/web-01/edit").status_code == 404


def test_web_form_shows_errors_and_keeps_the_input(client: TestClient) -> None:
    r = _post(client, "/hosts/new", {**FORM, "address": "two words"})
    assert r.status_code == 400
    assert "Address: enter a hostname" in r.text and 'value="two words"' in r.text
    assert KEY.splitlines()[1] not in r.text
    r = _post(client, "/hosts/new", {**FORM, "linux.username": "", "linux.port": "x"})
    assert "SSH username: enter a value" in r.text and "SSH port: enter a whole" in r.text
    assert _post(client, "/hosts/new", {**FORM, "ping": ""}).status_code == 400
    r = _post(client, "/hosts/new", {**FORM, "name": "t1"})
    assert r.status_code == 400 and "already a host with the id t1" in r.text
    assert client.post("/hosts/new", data=FORM).status_code == 400  # no CSRF


def test_readers_cannot_change_hosts(reader_client: TestClient) -> None:
    c = reader_client
    assert c.post("/api/hosts", json=WEB01).status_code == 403
    assert c.delete("/api/hosts/t1").status_code == 403
    assert drawer_get(c, "/hosts/new").status_code == 403
    page = c.get("/plugins/apt/settings").text  # what it does, without the form
    assert "<code>apt.check</code>" in page and 'name="tag"' not in page
    data = {"csrf": csrf_from(c, "/hosts"), "tag": "x"}
    assert c.post("/plugins/apt/settings", data=data).status_code == 403
    assert c.put("/api/plugins/apt/tag", json={"tag": None}).status_code == 403
    assert c.post("/hosts/new").status_code == 403
    assert "/hosts/new" not in c.get("/hosts").text


# ------------------------------------------------------------------ tags of several hosts
def _tags(c: TestClient, host_id: str) -> list[str]:
    return c.get(f"/api/hosts/{host_id}").json()["tags"]  # type: ignore[no-any-return]


def test_tags_of_several_hosts(client: TestClient) -> None:
    c = client
    for name, tags in (("a1", ["lab", "apt"]), ("a2", ["Lab"]), ("a3", [])):
        assert c.post("/api/hosts", json={**WEB01, "name": name, "tags": tags}).status_code == 201
    before = len(_audit(c))
    data = {"hosts": ["a1", "a2", "a2"], "add": ["LAB", "new"], "remove": ["APT"]}
    changed = c.post("/api/hosts/tags", json=data).json()
    assert [h["id"] for h in changed] == ["a1", "a2"]
    # Case does not matter, and what a host has stays as it was written.
    assert (_tags(c, "a1"), _tags(c, "a2"), _tags(c, "a3")) == (["lab", "new"], ["Lab", "new"], [])
    entries = _audit(c)
    assert len(entries) == before + 2
    assert entries[0] == ("host.edit", "a2", {"changed_settings": ["tags"]})
    assert c.post("/api/hosts/tags", json=data).json() == []  # nothing left to do
    assert len(_audit(c)) == before + 2


def test_tags_of_several_hosts_all_or_none(client: TestClient) -> None:
    c = client
    c.post("/api/hosts", json={**WEB01, "name": "a1", "tags": ["lab"]})
    for hosts, status in ((["a1", "t1"], 409), (["a1", "gone"], 404), ([], 422)):
        r = c.post("/api/hosts/tags", json={"hosts": hosts, "add": ["x"]})
        assert r.status_code == status
    for wrong in ({}, {"add": ["a,b"]}, {"add": [" "]}, {"add": ["x"], "remove": ["X"]}):
        assert c.post("/api/hosts/tags", json={"hosts": ["a1"], **wrong}).status_code == 422
    assert _tags(c, "a1") == ["lab"]


def test_tags_of_ticked_hosts(client: TestClient) -> None:
    c = client
    assert "data-select-all" not in c.get("/hosts").text  # only hosts of a plugin
    for name in ("a1", "a2"):
        c.post("/api/hosts", json={**WEB01, "name": name, "tags": ["lab"]})
    page = c.get("/hosts").text
    assert "data-select-all" in page and 'name="host" value="a1"' in page
    assert 'name="host" value="t1"' not in page and "change its tags there" in page

    def send(do: str, tags: str, *hosts: str) -> str:
        data = {"csrf": csrf_from(c, "/hosts"), "do": do, "tags": tags, "host": list(hosts)}
        return c.post("/hosts/tags", data=data).text

    assert "Added new, web to 2 hosts." in send("add", "new, web,", "a1", "a2")
    assert _tags(c, "a1") == _tags(c, "a2") == ["lab", "new", "web"]
    assert "Removed new from 1 host." in send("remove", "NEW", "a1").replace("NEW", "new")
    assert _tags(c, "a1") == ["lab", "web"]
    assert "None of the selected hosts has new." in send("remove", "new", "a1")
    assert "The selected hosts all have web already." in send("add", "web", "a1", "a2")
    assert "enter a tag" in send("add", " , ", "a1")
    assert "Hosts:" in send("add", "x")  # none ticked
    assert "comes from" in send("add", "x", "a1", "t1")
    assert _tags(c, "a1") == ["lab", "web"]
    assert c.post("/hosts/tags", data={"host": "a1", "tags": "x"}).status_code == 400  # no CSRF


def test_readers_cannot_change_tags(reader_client: TestClient) -> None:
    c = reader_client
    data = {"csrf": csrf_from(c, "/hosts"), "do": "add", "tags": "x", "host": "t1"}
    assert c.post("/hosts/tags", data=data).status_code == 403
    assert c.post("/api/hosts/tags", json={"hosts": ["t1"], "add": ["x"]}).status_code == 403
    assert "data-select-all" not in c.get("/hosts").text


# ------------------------------------------------------------------ used by
def _used_by(c: TestClient, host_id: str = "web-01") -> list[str]:
    return c.get(f"/api/hosts/{host_id}").json()["used_by"]  # type: ignore[no-any-return]


def test_plugins_are_chosen_on_the_host_or_claim_it_by_tag(client: TestClient) -> None:
    c, rt = client, _runtime(client)
    form = drawer_get(c, "/hosts/new").text
    assert 'name="plugins" value="apt"' in form and 'value="static_inventory"' not in form
    _post(c, "/hosts/new", {**FORM, "tags": "lab"})
    assert _used_by(c) == []
    assert _used_by(c, "t1") == ["apt"]  # the default tag, until it is changed

    # Ticked on the host.
    _post(c, "/hosts/web-01/edit", {**FORM, "tags": "lab", "plugins": "apt"})
    assert _used_by(c) == ["apt"]
    assert 'data-claims="apt"' in form
    assert 'value="apt" checked' in drawer_get(c, "/hosts/web-01/edit").text
    apt = rt.plugins.get("apt")
    assert apt is not None
    assert {t.id for t in apt.ctx.hosts()} == {"t1", "web-01"}
    _post(c, "/hosts/web-01/edit", {**FORM, "tags": "lab"})
    assert _used_by(c) == []

    # By another tag, which replaces the default one. Case does not matter.
    assert "Default: <code>apt</code>" in c.get("/plugins/apt/settings").text
    assert "Saved" in _post(c, "/plugins/apt/settings", {"tag": " LAB "}).text
    assert (_used_by(c), _used_by(c, "t1")) == (["apt"], [])
    entry = c.get("/api/audit", params={"area": "settings"}).json()["entries"][0]
    assert entry["detail"] == {"old": "apt", "new": "LAB"}
    _post(c, "/plugins/apt/settings", {"tag": ""})
    assert _used_by(c) == []
    r = _post(c, "/plugins/apt/settings", {"tag": "x" * 65})
    assert r.status_code == 400 and "up to 64" in r.text
    assert c.put("/api/plugins/apt/tag", json={"tag": "a,b"}).status_code == 422
    assert c.put("/api/plugins/static_inventory/tag", json={"tag": "x"}).status_code == 404
    assert c.get("/plugins/static_inventory/settings").status_code == 200
    _post(c, "/plugins/static_inventory/settings", {"tag": "x"})  # it uses no hosts
    assert not rt.host_use.tag("static_inventory")


def test_the_plugin_tag_survives_a_restart(client: TestClient, settings: Settings) -> None:
    body = {"tag": "web"}
    assert client.put("/api/plugins/apt/tag", json=body).json() == body
    with TestClient(create_app(settings)) as again:
        assert _runtime(again).host_use.tag("apt") == "web"


def test_jobs_only_use_chosen_plugins(client: TestClient) -> None:
    c, rt = client, _runtime(client)
    c.post("/api/hosts", json={**WEB01, "id": "web-01", "tags": []})

    def provider() -> Any:
        host = rt.inventory.get("web-01")
        return c.portal.call(rt.jobs._provider_for, host)  # type: ignore[union-attr]

    assert provider() is None
    c.put("/api/hosts/web-01", json={**WEB01, "tags": [], "plugins": ["apt"]})
    assert provider() is rt.plugins.get("apt")


def test_a_chosen_plugin_that_is_not_loaded_stays_chosen(client: TestClient) -> None:
    c, rt = client, _runtime(client)
    _post(c, "/hosts/new", {**FORM, "tags": "", "plugins": "apt"})
    del rt.plugins.plugins["apt"]
    assert "apt (not enabled)" in drawer_get(c, "/hosts/web-01/edit").text
    _post(c, "/hosts/web-01/edit", {**FORM, "tags": "", "plugins": "apt"})
    saved = c.get("/api/hosts/web-01").json()
    assert (saved["plugins"], saved["used_by"]) == (["apt"], [])


# ------------------------------------------------------------------ OS types from plugins
ICON = "<path d='M4 4h16'/>"


class NasPlugin(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon=ICON,
        capabilities=["networking"],
        id="nas",
        short_name="nas",
        long_name="NAS",
        version="1",
        os_types=[
            OSTypeSpec(
                id="nas",
                label="Storage box",
                transport="https",
                fields=[
                    InputField(name="token", label="Token", type=FieldType.SECRET, required=True),
                    InputField(name="pool", label="Pool", default="tank"),
                ],
            )
        ],
    )


def test_os_type_from_a_plugin(client: TestClient) -> None:
    c, rt = client, _runtime(client)
    assert {k["id"] for k in c.get("/api/os-types").json()} == {
        "linux",
        "windows",
        "proxmox",
        "nginx_proxy_manager",
    }
    rt.plugins.plugins["nas"] = LoadedPlugin(NasPlugin(None), "test")  # type: ignore[arg-type]
    form = drawer_get(c, "/hosts/new").text
    assert "Storage box settings" in form and 'name="nas.token"' in form
    data = {"name": "nas01", "address": "192.0.2.30", "os_type": "nas", "ping": "no"}
    assert "Token: enter a value" in _post(c, "/hosts/new", data).text
    _post(c, "/hosts/new", {**data, "nas.token": "abc"})
    made = c.get("/api/hosts/nas01").json()
    assert made["settings"] == {"pool": "tank"}
    assert rt.secrets.get(made["secret_refs"]["token"]).reveal() == "abc"

    # Without the plugin the host stays, and can still be deleted.
    del rt.plugins.plugins["nas"]
    c.post("/api/hosts/refresh")
    assert "nas (plugin not loaded)" in c.get("/hosts").text
    assert "Choose an OS type" in drawer_get(c, "/hosts/nas01/edit").text
    assert c.delete("/api/hosts/nas01").status_code == 204


def test_os_type_declarations_are_checked() -> None:
    secret = InputField(name="a", label="A", type=FieldType.SECRET)
    with pytest.raises(ValueError, match="twice"):
        OSTypeSpec(id="x", label="X", fields=[secret, secret])
    with pytest.raises(ValueError, match="earlier select"):
        OSTypeSpec(
            id="x", label="X", fields=[InputField(name="b", label="B", when={"auth": "key"})]
        )
    with pytest.raises(ValueError, match="choices"):
        InputField(name="b", label="B", type=FieldType.SELECT)


# ------------------------------------------------------------------ ping
def test_ping_health(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    c, rt = client, _runtime(client)

    def check() -> dict[str, Any]:
        c.portal.call(rt.pings.check_all)  # type: ignore[union-attr]
        return {t["id"]: t["ping_status"] for t in c.get("/api/hosts").json()}

    c.post("/api/hosts", json={**WEB01, "name": "up"})
    c.post("/api/hosts", json={**WEB01, "name": "down", "address": "192.0.2.11"})
    found = check()
    assert found["t1"] is None  # not asked for
    assert (found["up"]["state"], found["up"]["latency_ms"]) == ("up", 1.2)
    assert (found["down"]["state"], found["down"]["message"]) == ("down", "No reply")
    assert check()["up"]["since"] == found["up"]["since"]
    page = c.get("/hosts").text
    assert 'class="dot ok" role="img" title="Answers in 1.2 ms. Checked ' in page
    assert 'class="dot bad" role="img" title="No reply. Checked ' in page and ">off<" in page

    async def refused(address: str) -> tuple[float | None, str]:
        raise ping_module.PingUnavailableError("no permission")

    monkeypatch.setattr(ping_module, "ping", refused)
    assert check()["up"]["state"] == "unavailable"
    assert 'title="Majakka is not allowed to ping: no permission. Checked ' in c.get("/hosts").text
    assert "Every minute, as set in" in drawer_get(c, "/hosts/up/edit").text
    rt.system.ping_interval = 0  # disabled for all hosts in the settings
    assert check() == {"t1": None, "up": None, "down": None}
    assert "Pinging is disabled for all hosts in" in drawer_get(c, "/hosts/up/edit").text


def _icmp_allowed() -> bool:
    try:
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP).close()
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _icmp_allowed(), reason="unprivileged ICMP is not allowed here")
@pytest.mark.parametrize("loop", ["asyncio", "uvloop"])  # production runs on uvloop
def test_real_ping(loop: str) -> None:
    factory = pytest.importorskip(loop).new_event_loop
    with asyncio.Runner(loop_factory=factory) as runner:
        latency, _ = runner.run(REAL_PING("127.0.0.1"))
        assert latency is not None and latency < 1000
        assert runner.run(REAL_PING("does-not-exist.invalid"))[0] is None


def test_unavailable_is_not_down(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise PermissionError("not permitted")

    # Only for the ping module: the event loop needs the real socket class.
    monkeypatch.setattr(
        ping_module, "socket", SimpleNamespace(**{**vars(socket), "socket": refuse})
    )
    with pytest.raises(ping_module.PingUnavailableError):
        asyncio.run(REAL_PING("127.0.0.1"))


def test_a_host_has_a_location(client: TestClient) -> None:
    r = _post(client, "/hosts/new", {**FORM, "name": "placed", "location": " Springfield,  IL "})
    assert r.status_code in (200, 303)
    host = client.app.state.runtime.inventory.get("placed")  # type: ignore[attr-defined]
    assert host.location == "Springfield, IL"
    page = drawer_get(client, "/hosts/placed/edit").text
    assert 'value="Springfield, IL"' in page and '<li data-kind="city" class="match">' in page
    long = _post(client, "/hosts/placed/edit", {**FORM, "name": "placed", "location": "x" * 201})
    assert long.status_code == 400


# ------------------------------------------------------------------ where credentials may go
@pytest.mark.parametrize(
    ("address", "changes"),
    [
        ("192.0.2.66", {}),
        ("192.0.2.10", {"port": 2222}),
        ("192.0.2.10", {"skip_host_key_check": True}),
    ],
)
def test_saved_credentials_stay_with_their_machine(
    client: TestClient, address: str, changes: dict[str, Any]
) -> None:
    c, path = client, f"/api/hosts/{WEB01['name']}"
    c.post("/api/hosts", json=WEB01)
    given = {k: v for k, v in WEB01["settings"].items() if k != "password"} | changes
    moved = {**WEB01, "address": address, "settings": given}
    r = c.put(path, json=moved)
    assert r.status_code == 422
    assert "enter them again" in r.text and "SSH password: enter a value" in r.text
    now = c.get(path).json()  # nothing changed
    assert now["connection"]["address"] == "192.0.2.10" and now["settings"]["port"] == 22
    assert _runtime(c).secrets.get(now["secret_refs"]["password"]).reveal() == PASSWORD
    moved["settings"] = {**given, "password": "for-this-one"}
    assert c.put(path, json=moved).status_code == 200


def test_saved_credentials_are_not_sent_elsewhere(operator_client: TestClient) -> None:
    """The whole way: a real server at the new address gets no password."""
    c, given = operator_client, []

    class Server(asyncssh.SSHServer):
        def password_auth_supported(self) -> bool:
            return True

        def validate_password(self, username: str, password: str) -> bool:
            given.append(password)
            return False

    ready, port = threading.Event(), []
    loop = asyncio.new_event_loop()

    async def listen() -> None:
        key = asyncssh.generate_private_key("ssh-ed25519")
        server = await asyncssh.create_server(Server, "127.0.0.1", 0, server_host_keys=[key])
        port.append(server.get_port())
        ready.set()

    def serve() -> None:
        loop.run_until_complete(listen())
        loop.run_forever()

    threading.Thread(target=serve, daemon=True).start()
    assert ready.wait(10)
    assert c.post("/api/hosts", json=WEB01).status_code == 201
    settings = {"username": "x", "auth": "password", "port": port[0], "skip_host_key_check": True}
    moved = {**WEB01, "address": "127.0.0.1", "settings": settings}
    path = f"/api/hosts/{WEB01['name']}"
    c.put(path, json=moved)
    c.post(f"{path}/test-access")
    assert given == []
    # The server does get one that is entered for it, so the test would notice.
    settings["password"] = "typed"
    assert c.put(path, json=moved).status_code == 200
    c.post(f"{path}/test-access")
    loop.call_soon_threadsafe(loop.stop)
    assert given == ["typed"]


def test_turning_the_check_on_keeps_credentials(client: TestClient) -> None:
    c, path = client, f"/api/hosts/{WEB01['name']}"
    c.post("/api/hosts", json=_with(skip_host_key_check=True))
    given = {k: v for k, v in WEB01["settings"].items() if k != "password"}
    assert c.put(path, json={**WEB01, "settings": given}).status_code == 200


def test_only_administrators_choose_docker_secrets(
    operator_client: TestClient, settings: Settings
) -> None:
    c = operator_client
    settings.secrets_dir.mkdir()
    for name in ("lab_password", "ldap_bind_password"):
        (settings.secrets_dir / name).write_text("x", encoding="utf-8")
    chosen = _with(password="secret:ldap_bind_password")
    r = c.post("/api/hosts", json=chosen)
    assert r.status_code == 422 and "only an administrator" in r.text
    form = {**FORM, "linux.auth": "password", "linux.password": "secret:lab_password"}
    assert "only an administrator" in _post(c, "/hosts/new", form).text
    # One that an administrator chose stays, on that machine.
    spec = HostSpec.model_validate(_with(password="secret:lab_password"))
    assert c.portal is not None
    c.portal.call(lambda: _runtime(c).inventory.create(spec, any_secret=True))
    path = f"/api/hosts/{WEB01['name']}"
    assert c.put(path, json={**_with(password=""), "name": "renamed"}).status_code == 200
    assert c.put(path, json=_with(password="secret:lab_password")).status_code == 200
    assert c.put(path, json=chosen).status_code == 422
    moved = {**_with(password="secret:lab_password"), "address": "192.0.2.66"}
    assert c.put(path, json=moved).status_code == 422
