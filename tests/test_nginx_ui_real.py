"""The Nginx UI plugin against a real Nginx UI, if there is one to test with. Never one in use: this
changes its sites. It needs a site ``shop`` that listens on port 8088, with a location for
/.well-known/acme-challenge, no snippets, and the /etc/nginx folder.

MAJAKKA_TEST_NGINX_UI=http://127.0.0.1:9000, and MAJAKKA_TEST_NGINX_UI_TOKEN with api:write.
"""

from __future__ import annotations

import json
import os
import ssl
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from majakka.plugins.nginx_ui import passwords
from test_https import _issue, _key, _pem
from test_nginx_ui import _drawer, _edit_site, _panel, _plugin, _run, _save, _set, _token
from test_nginx_ui_sites import CA, STAR

URL = os.environ.get("MAJAKKA_TEST_NGINX_UI", "")
pytestmark = pytest.mark.skipif(not URL, reason="needs MAJAKKA_TEST_NGINX_UI")
SITE = os.environ.get("MAJAKKA_TEST_NGINX_UI_SITE", "http://127.0.0.1:8088")


def _get(path: str = "/", **more: Any) -> int:
    headers = {"Host": "shop.example.com"}
    return httpx.get(SITE + path, headers=headers, trust_env=False, timeout=10, **more).status_code


def _text(client: TestClient) -> str:
    async def read() -> str:
        async with _plugin(client)._open() as api_:
            return str((await api_.site("shop"))["config"])

    return str(client.portal.call(read))  # type: ignore[union-attr]


def test_all_of_it(client: TestClient) -> None:
    _set(client, url=URL, plain=True)
    _token(client, os.environ["MAJAKKA_TEST_NGINX_UI_TOKEN"])
    result = _run(client, "list")
    assert result.ok, result.message
    before = _text(client)
    assert _get() == 200 and "Public" in _panel(client, "sites")

    # Nobody from here gets in without a password.
    given = {"name": "real-rule", "file": "/etc/nginx/real.htpasswd", "realm": "Hi there"}
    said = _save(client, "add_rule", "add_rule", networks="192.0.2.0/24 # office", **given)
    assert said["ok"], said
    rule = {"rule": "real-rule.conf"}
    ann = {"users": json.dumps([["ann", "correct horse"]]), "had": ""}
    said = _save(client, "rule", "save_rule", **rule, **given, **ann)
    assert said["ok"], said
    result = _run(client, "protect", sites="shop", rule="real-rule")
    assert result.ok, result.message
    assert _get() == 401
    assert _get(auth=("ann", "wrong")) == 401
    assert _get(auth=("ann", "correct horse")) == 200
    assert _get("/.well-known/acme-challenge/t") == 200
    assert "Protected" in _panel(client, "sites")

    # From an allowed network, no password.
    kept = {"users": json.dumps([["ann", None]]), "had": "ann"}
    more = given | {"networks": "192.0.2.0/24 # office\n127.0.0.1"}
    said = _save(client, "rule", "save_rule", **rule, **more, **kept)
    assert said["ok"], said
    assert _get() == 200

    # Nginx UI could not change the users in this one, so nothing changes.
    other = more | {"file": "/etc/x.htpasswd"}
    said = _save(client, "rule", "save_rule", **rule, **other, **kept)
    assert not said["ok"] and _get() == 200, said
    assert not _save(client, "rule", "delete_rule", **rule)["ok"]

    result = _run(client, "disable", sites="shop")
    assert result.ok, result.message
    assert "Disabled" in _panel(client, "sites")
    assert _run(client, "enable", sites="shop").ok

    assert _run(client, "unprotect", sites="shop").ok
    assert _text(client) == before
    said = _save(
        client, "rule", "save_rule", **rule, **more, users="[]", had="ann", confirmed="true"
    )
    assert said["ok"], said
    said = _save(client, "rule", "delete_rule", **rule)
    assert said["ok"], said
    assert passwords.users("") == {}


def test_a_token_that_only_reads(client: TestClient) -> None:
    if not (token := os.environ.get("MAJAKKA_TEST_NGINX_UI_READ_TOKEN", "")):
        pytest.skip("needs MAJAKKA_TEST_NGINX_UI_READ_TOKEN")
    _set(client, url=URL, plain=True)
    _token(client, token)
    assert _run(client, "list").ok
    result = _run(client, "disable", sites="shop")
    assert not result.ok and "api:write" in result.message
    _token(client, "nonsense")
    assert "does not accept the access token" in _run(client, "list").message


def test_a_new_site_with_its_certificate(client: TestClient) -> None:
    """Needs a Nginx UI that gets its certificates from a test server such as Pebble, for which
    app.example.org leads to its nginx, and something on port 8099 that answers with "the app"."""
    http = os.environ.get("MAJAKKA_TEST_NGINX_UI_80")
    https = os.environ.get("MAJAKKA_TEST_NGINX_UI_443")
    if not http or not https:
        pytest.skip("needs MAJAKKA_TEST_NGINX_UI_80 and _443")

    def visit(at: str, name: str, scheme: str = "https", path: str = "/") -> httpx.Response:
        more = {"sni_hostname": name}
        with httpx.Client(verify=False, trust_env=False, timeout=10) as c:
            return c.get(f"{scheme}://{at}{path}", headers={"Host": name}, extensions=more)

    def add(name: str, https: str, files: Any = (), **more: str) -> dict[str, Any]:
        given = {"server": "main", "domains": name, "kind": "proxy", "redirect": "true"}
        given |= {"upstream": "http://127.0.0.1:8099", "https": https}
        return _save(client, "add_site", "add_site", files, **given, **more)

    _set(client, url=URL, plain=True)
    _token(client, os.environ["MAJAKKA_TEST_NGINX_UI_TOKEN"])
    assert _run(client, "list").ok

    # One of our own, and then the next one in its place.
    said = add("lab.example.lan", "upload", [STAR], cert_name="Real wildcard")
    assert said["ok"], said
    assert "was not added" not in _panel(client, "sites")
    page = _drawer(client, "site", site="main/lab.example.lan")
    assert "443 ssl" in page, page
    assert "the app" in visit(https, "lab.example.lan").text
    moved = visit(http, "lab.example.lan", "http")
    assert moved.status_code == 301
    assert moved.headers["location"] == "https://lab.example.lan/"
    page = _panel(client, "certificates")
    assert ">lab.example.lan<" in page and "No site" not in page
    state = _plugin(client)._state()
    assert state
    mine = next(c for c in state.certificates if c.name == "Real wildcard")
    assert mine.kind == "own" and not state.unused(mine)
    where = {"certificate": mine.key}
    assert not _save(client, "certificate", "delete_certificate", **where)["ok"]
    new, key = _issue("*.example.lan", CA, days=300)
    files = [_pem(new), _key(key), _pem(CA[0])]
    said = _save(client, "certificate", "edit_certificate", files, **where)
    assert said["ok"], said
    host, _, port = https.rpartition(":")
    for _ in range(20):  # nginx takes a moment to load it
        if ssl.get_server_certificate((host, int(port))) == _pem(new).decode():
            break
        time.sleep(0.3)
    else:
        pytest.fail("nginx still has the old certificate")

    # One from the authority, for a site with a rule that lets nobody from here in.
    given = {"name": "new-site-rule", "kind": "networks", "networks_networks": "192.0.2.0/24"}
    assert _save(client, "add_rule", "add_rule", **given)["ok"]
    said = add("app.example.org", "http", rule_proxy="new-site-rule.conf")
    assert said["ok"], said
    page = _drawer(client, "site", site="main/app.example.org")
    assert "only with HTTP" not in page and "443 ssl" in page, page
    assert visit(https, "app.example.org").status_code == 403
    assert visit(http, "app.example.org", "http").status_code == 301
    state = _plugin(client)._state()
    assert state
    got = next(c for c in state.certificates if "app.example.org" in c.names)
    assert got.kind == "acme" and got.renews and not state.unused(got)

    # A site that nginx refuses leaves nothing behind.
    said = _save(
        client,
        "add_site",
        "add_site",
        server="main",
        domains="bad.example.lan",
        upstream="http://no..name:80",
        https="",
    )
    assert "was not added" in _panel(client, "sites")
    assert "Back to the form" in _panel(client, "sites")

    # HTTPS for one that only has HTTP.
    assert add("plain.example.org", "")["ok"]
    plain = "main/plain.example.org"
    assert _edit_site(client, plain, https="http", redirect="false")["ok"]
    page = _drawer(client, "site", site=plain)
    assert "443 ssl" in page, page
    assert "the app" in visit(http, "plain.example.org", "http").text
    assert "the app" in visit(https, "plain.example.org").text
