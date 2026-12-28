"""The Nginx UI plugin against a real Nginx UI, if there is one to test with. Never one in use: this
changes its sites. It needs a site ``shop`` that listens on port 8088, with a location for
/.well-known/acme-challenge, no snippets, and the /etc/nginx folder.

MAJAKKA_TEST_NGINX_UI=http://127.0.0.1:9000, and MAJAKKA_TEST_NGINX_UI_TOKEN with api:write.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from majakka.plugins.nginx_ui import passwords
from test_nginx_ui import _panel, _plugin, _press, _run, _set, _token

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
    said = _press(client, "add_rule", "add_rule", networks="192.0.2.0/24 # office", **given)
    assert said["ok"], said
    rule = {"rule": "real-rule.conf"}
    assert "is not there" in _panel(client, "users", rule="real-rule")
    who = {"user": "ann", "password": "correct horse"}
    said = _press(client, "users", "set_user", **rule, **who)
    assert said["ok"], said
    result = _run(client, "protect", sites="shop", rule="real-rule")
    assert result.ok, result.message
    assert _get() == 401
    assert _get(auth=("ann", "wrong")) == 401
    assert _get(auth=("ann", "correct horse")) == 200
    assert _get("/.well-known/acme-challenge/t") == 200
    assert "Protected" in _panel(client, "sites")

    # From an allowed network, no password.
    more = given | {"networks": "192.0.2.0/24 # office\n127.0.0.1"}
    said = _press(client, "rule", "save_rule", **rule, **more)
    assert said["ok"], said
    assert _get() == 200

    # Nginx UI could not change the users in this one, so nothing changes.
    said = _press(client, "rule", "save_rule", **rule, **(more | {"file": "/etc/x.htpasswd"}))
    assert not said["ok"] and _get() == 200, said
    assert not _press(client, "rules", "delete_rule", **rule)["ok"]

    result = _run(client, "disable", sites="shop")
    assert result.ok, result.message
    assert "Disabled" in _panel(client, "sites")
    assert _run(client, "enable", sites="shop").ok

    assert _run(client, "unprotect", sites="shop").ok
    assert _text(client) == before
    said = _press(client, "users", "remove_users", **rule, selected="ann")
    assert said["ok"], said
    said = _press(client, "rules", "delete_rule", **rule)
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
