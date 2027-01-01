"""Nginx Proxy Manager without its own pages: panels, drawers and jobs, against a small copy."""

from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import HTTPException

from majakka.core.models import Connection, Host
from majakka.core.plugins import ActionResult, DrawerContent, UploadedFile
from majakka.core.transport.https import ApiResponse
from majakka.plugins.npm import NpmPlugin
from majakka.plugins.npm.certs import read_upload

HOST = Host(
    id="n",
    name="npm.example.lan",
    os_type="nginx_proxy_manager",
    connection=Connection(transport="api", address="192.0.2.5"),
    settings={"email": "admin@example.com"},
    secret_refs={"password": "ref"},
)
FIRST = {"host": "n", "item": "1"}


def _proxy_host(id: int, domain: str, **more: Any) -> dict[str, Any]:
    return {
        "id": id,
        "domain_names": [domain],
        "forward_scheme": "http",
        "forward_host": "192.0.2.10",
        "forward_port": 80,
        "certificate_id": 0,
        "access_list_id": 0,
        "enabled": True,
        "modified_on": "m1",
        "meta": {"nginx_online": True},
        "locations": [],
        "advanced_config": "",
        **more,
    }


class Npm:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.refuses: dict[tuple[str, str], str] = {}
        self.second_factor = False
        offline = {"nginx_online": False, "nginx_err": "host not found"}
        self.has: dict[str, list[dict[str, Any]]] = {
            "proxy-hosts": [
                _proxy_host(
                    1,
                    "a.example.com",
                    certificate_id=3,
                    access_list_id=7,
                    advanced_config="# only for nginx",
                ),
                _proxy_host(2, "b.example.com", enabled=False),
                _proxy_host(4, "d.example.com", certificate_id=5, meta=offline),
            ],
            "certificates": [
                {
                    "id": 3,
                    "provider": "letsencrypt",
                    "nice_name": "a.example.com",
                    "domain_names": ["a.example.com"],
                    "expires_on": "2099-01-01 00:00:00",
                },
                {
                    "id": 5,
                    "provider": "other",
                    "nice_name": "Own",
                    "domain_names": ["d.example.com"],
                    "expires_on": "2020-01-01 00:00:00",
                },
            ],
            "access-lists": [
                {
                    "id": 7,
                    "name": "Office",
                    "satisfy_any": False,
                    "pass_auth": False,
                    "modified_on": "m1",
                    "items": [{"username": "ann", "password": "", "hint": "p****"}],
                    "clients": [{"address": "192.0.2.0/24", "directive": "allow"}],
                }
            ],
        }

    async def __aenter__(self) -> Npm:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    def last(self, method: str) -> Any:
        return [more.get("json") for m, _, more in self.calls if m == method][-1]

    async def request(self, method: str, path: str, **more: Any) -> ApiResponse:
        self.calls.append((method, path, more))
        if (method, path) in self.refuses:
            said = {"error": {"code": 400, "message": self.refuses[method, path]}}
            return ApiResponse(400, "Bad Request", json.dumps(said))
        if path.endswith("/download"):
            return ApiResponse(200, "OK", "", {}, b"PK\x03\x04")
        return ApiResponse(200, "OK", json.dumps(self._answer(method, path, more)))

    def _answer(self, method: str, path: str, more: dict[str, Any]) -> Any:
        if path == "/api/tokens":
            if self.second_factor:
                return {"requires_2fa": True}
            return {"token": "TOKEN", "expires": "2099-01-01T00:00:00Z"}
        if path == "/api/logs/tail":
            return {"lines": ["GET / 200"], "exists": True}
        kind, *rest = path.removeprefix("/api/nginx/").split("/")
        if rest == ["dns-providers"]:
            return [{"id": "cloudflare", "name": "Cloudflare", "credentials": ""}]
        if rest == ["validate"]:
            return {}
        things = self.has[kind]
        if not rest and method == "GET":
            expand = (more.get("params") or {}).get("expand")
            hidden = {"items", "clients"} - {expand}
            return [{k: v for k, v in x.items() if k not in hidden} for x in things]
        if not rest:
            made = {"id": max(x["id"] for x in things) + 1, "enabled": True, "modified_on": "m1"}
            things.append({**made, "meta": {}, **more["json"]})
            return things[-1]
        thing = next(x for x in things if x["id"] == int(rest[0]))
        if method == "PUT":
            thing.update(more["json"], modified_on="m2")
        elif method == "DELETE":
            things.remove(thing)
        elif rest[1:] in (["enable"], ["disable"]):
            thing["enabled"] = rest[1] == "enable"
        return thing


class Cache:
    def __init__(self) -> None:
        self.has: dict[str, str] = {"token:n": '{"token": "from an old version"}'}

    async def keys(self) -> list[str]:
        return list(self.has)

    async def get(self, key: str) -> Any:
        return SimpleNamespace(value=json.loads(self.has[key])) if key in self.has else None

    async def set(self, key: str, value: Any) -> None:
        self.has[key] = json.dumps(value)

    async def delete(self, key: str) -> None:
        self.has.pop(key, None)


class Lab:
    """The plugin, with what it gets from Majakka. Jobs wait until ``run()``."""

    def __init__(self) -> None:
        self.npm, self.cache = Npm(), Cache()
        self.jobs: list[tuple[str, dict[str, Any]]] = []
        ctx = SimpleNamespace(
            cache=self.cache,
            transports=SimpleNamespace(open_api=lambda *_, **__: self.npm),
            secrets=SimpleNamespace(get=lambda _: SimpleNamespace(reveal=lambda: "CHANGEME")),
            hosts=lambda: [HOST],
            start_job=self._start,
        )
        self.plugin = NpmPlugin(ctx)  # type: ignore[arg-type]

    async def _start(self, action: str, host: str, inputs: dict[str, Any]) -> str:
        spec = self.plugin.manifest.action(action)
        assert spec is not None and set(inputs) <= {f.name for f in spec.inputs}
        self.jobs.append((action, inputs))
        return "job"

    async def run(self) -> ActionResult:
        action, inputs = self.jobs[-1]
        return await self.plugin.run_action(action, HOST, inputs)

    async def read(self) -> Lab:
        await self.plugin.setup()
        assert (await self.plugin.run_action("check", HOST, {})).ok
        return self

    async def form(self, drawer: str, view: dict[str, str]) -> dict[str, str]:
        """What the browser sends if nobody changes anything."""
        return _form(await self.plugin.drawer_view(drawer, view))


def _form(content: DrawerContent) -> dict[str, str]:
    sent: dict[str, str] = {}
    for part in content.parts:
        if part.type == "fields":
            for f in part.fields:
                value = f.default if f.default is not None else ""
                sent[f.name] = str(value).lower() if isinstance(value, bool) else str(value)
        elif part.type == "rows":
            sent[part.name] = json.dumps(part.rows)
    assert content.save is not None
    return {**content.save.params, **sent}


async def test_each_pane_has_its_columns_and_refreshes_beside_its_title() -> None:
    lab = await Lab().read()
    columns = {}
    for panel in lab.plugin.manifest.panels:
        if panel.page:
            continue
        content = await lab.plugin.panel_view(panel.id, {})
        tables = [b for b in content.blocks if b.type == "table"]
        assert [t.icon for b in tables for t in b.tools].count("refresh") == 1, panel.id
        columns[panel.id] = tables[0].columns
    assert columns["proxy_hosts"] == ["Source", "Destination", "SSL", "Access", "Status", ""]
    assert columns["certificates"] == ["Name", "Provider", "Expires", "Status", ""]
    wanted = ["Name", "Authorization", "Access", "Satisfy", "Proxy hosts", ""]
    assert columns["access_lists"] == wanted


async def test_rings_have_a_legend_and_show_only_what_they_count() -> None:
    lab = await Lab().read()
    found = {}
    for panel in ("overview", "ssl", "cert_status"):
        content = await lab.plugin.panel_view(panel, {})
        (ring,) = [b for b in content.blocks if b.type == "chart"]
        found[panel] = dict(zip(ring.labels, ring.series[0].values, strict=True))
    assert found == {
        "overview": {"Online": 1, "Offline": 1, "Disabled": 1},
        "ssl": {"Let's Encrypt": 1, "Custom": 1, "HTTP only": 1},
        "cert_status": {"Valid": 1, "Expired": 1},
    }
    shown = await lab.plugin.panel_view("proxy_hosts", {"status": "offline"})
    assert [len(b.rows) for b in shown.blocks if b.type == "table"] == [1]


async def test_keeps_no_token_and_no_configuration() -> None:
    lab = await Lab().read()
    await lab.plugin.run_action("check", HOST, {})
    assert [path for _, path, _ in lab.npm.calls].count("/api/tokens") == 1
    kept = json.dumps(lab.cache.has)
    assert "token" not in kept.lower() and "only for nginx" not in kept and "ann" not in kept


async def test_says_that_a_second_factor_does_not_work() -> None:
    lab = Lab()
    lab.npm.second_factor = True
    r = await lab.plugin.run_action("check", HOST, {})
    assert not r.ok and "second factor" in r.message


async def test_saves_only_what_changed_in_a_proxy_host() -> None:
    lab = await Lab().read()
    form, act = await lab.form("proxy_host", FIRST), lab.plugin.drawer_action
    r = await act("proxy_host", "save_host", form)
    assert r.ok and not r.changed and "PUT" not in [m for m, _, _ in lab.npm.calls]
    r = await act("proxy_host", "save_host", {**form, "domains": "a$b"})
    assert not r.ok and "domains" in r.errors
    r = await act("proxy_host", "save_host", {**form, "forward_port": "8080"})
    assert r.ok and lab.npm.last("PUT") == {"forward_port": 8080}
    # Someone else, or this drawer in another tab, has changed it since.
    r = await act("proxy_host", "save_host", {**form, "forward_port": "9090"})
    assert not r.ok and "meanwhile" in r.message
    assert lab.npm.has["proxy-hosts"][0]["forward_port"] == 8080


async def test_disables_and_shows_logs_but_never_loses_changes() -> None:
    lab = await Lab().read()
    form, act = await lab.form("proxy_host", FIRST), lab.plugin.drawer_action
    for action in ("disable", "logs"):
        r = await act("proxy_host", action, {**form, "forward_port": "99"})
        assert not r.ok and not lab.jobs
    r = await act("proxy_host", "logs", form)
    assert r.href.startswith("/plugins/npm/pages/logs?")
    assert (await act("proxy_host", "disable", form)).ok
    assert (await lab.run()).ok and not lab.npm.has["proxy-hosts"][0]["enabled"]


async def test_deletes_the_chosen_proxy_hosts() -> None:
    lab = await Lab().read()
    content = await lab.plugin.panel_view("proxy_hosts", {})
    (table,) = [b for b in content.blocks if b.type == "table"]
    chosen = {"selected": "\n".join(table.keys[:2])}
    assert (await lab.plugin.panel_action("proxy_hosts", "delete", chosen)).ok
    assert (await lab.run()).ok and len(lab.npm.has["proxy-hosts"]) == 1
    assert not (await lab.plugin.panel_action("proxy_hosts", "delete", {"selected": "x"})).ok


async def test_a_new_proxy_host_gets_its_certificate() -> None:
    lab = await Lab().read()
    form = await lab.form("add_proxy_host", {"host": "n"})
    form |= {"domains": "n.example.com", "forward_host": "192.0.2.20", "certificate": "new"}
    assert (await lab.plugin.drawer_action("add_proxy_host", "save_host", form)).ok
    assert lab.jobs[-1][0] == "request_cert" and (await lab.run()).ok
    made = lab.npm.has["proxy-hosts"][-1]
    assert made["certificate_id"] == lab.npm.has["certificates"][-1]["id"] and made["ssl_forced"]


async def test_dns_credentials_are_in_no_job_and_no_message() -> None:
    lab = await Lab().read()
    form = await lab.form("add_certificate", {"host": "n"})
    form |= {
        "domains": "*.example.com",
        "provider": "cloudflare",
        "credentials": '[["api_token = CHANGEME-123"]]',
    }
    assert (await lab.plugin.drawer_action("add_certificate", "request_cert", form)).ok
    assert "CHANGEME" not in json.dumps(lab.jobs) + json.dumps(lab.cache.has)
    lab.npm.refuses["POST", "/api/nginx/certificates"] = "certbot: CHANGEME-123 is wrong"
    r = await lab.run()
    assert not r.ok and "certbot" in r.message and "CHANGEME" not in r.message
    lab.npm.refuses.clear()
    r = await lab.run()  # they work once
    assert not r.ok and "no longer" in r.message


async def test_an_access_list_keeps_its_passwords() -> None:
    lab = await Lab().read()
    view = {"host": "n", "item": "7"}
    content, act = await lab.plugin.drawer_view("access_list", view), lab.plugin.drawer_action
    assert content.delete is not None and "a.example.com" in content.delete.confirm
    form = _form(content)
    r = await act("access_list", "save_access", form)
    assert r.ok and not r.changed
    users = json.dumps([["ann", None], ["bob", "CHANGEME"]])
    assert (await act("access_list", "save_access", {**form, "users": users})).ok
    assert lab.npm.last("PUT")["items"] == [
        {"username": "ann", "password": ""},  # empty: Nginx Proxy Manager keeps the one it has
        {"username": "bob", "password": "CHANGEME"},
    ]


async def test_a_download_link_works_once() -> None:
    lab = await Lab().read()
    act = lab.plugin.drawer_action
    r = await act("certificate", "download", {"host": "n", "item": "3"})
    link = r.href.rsplit("/", 1)[1]
    answer = await lab.plugin._send_download(link)
    assert answer.body == b"PK\x03\x04" and answer.headers["Cache-Control"] == "no-store"
    with pytest.raises(HTTPException):
        await lab.plugin._send_download(link)
    # Nginx Proxy Manager only gives out those of Let's Encrypt.
    assert not (await act("certificate", "download", {"host": "n", "item": "5"})).ok


async def test_renews_a_certificate() -> None:
    lab = await Lab().read()
    assert (await lab.plugin.drawer_action("certificate", "renew", {"host": "n", "item": "3"})).ok
    assert lab.jobs == [("renew", {"ids": "3"})] and (await lab.run()).ok
    assert "/api/nginx/certificates/3/renew" in [path for _, path, _ in lab.npm.calls]


def _pair() -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "a.example.com")])
    now = dt.datetime.now(dt.UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=9))
        .sign(key, hashes.SHA256())
    )
    private = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
    return made.public_bytes(ser.Encoding.PEM), private


def test_sorts_the_files_of_a_certificate() -> None:
    (certificate, key), (signer, other) = _pair(), _pair()
    found = read_upload([signer + key, certificate])
    assert found["certificate"][1] == certificate and found["certificate_key"][1] == key
    assert found["intermediate_certificate"][1] == signer
    for wrong in ([certificate], [certificate, other], [certificate, key, other], [b"x"]):
        with pytest.raises(ValueError, match=r"key|certificate"):
            read_upload(wrong)


async def test_an_upload_that_is_refused_leaves_nothing() -> None:
    lab = await Lab().read()
    files = [UploadedFile("a.pem", data) for data in _pair()]
    given = ("upload_certificate", "upload_cert", {"host": "n", "name": "Mine"}, files)
    assert (await lab.plugin.drawer_upload(*given)).ok
    there = len(lab.npm.has["certificates"])
    lab.npm.refuses["POST", "/api/nginx/certificates/7/upload"] = "no pair"
    r = await lab.plugin.drawer_upload(*given)
    assert not r.ok and "no pair" in r.message and len(lab.npm.has["certificates"]) == there
