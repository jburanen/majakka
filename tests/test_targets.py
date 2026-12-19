"""Targets defined in the web UI and API, next to those from inventory plugins."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.config import Settings
from majakka.main import create_app

WEB01: dict[str, Any] = {
    "name": "web01.example.lan",
    "connection": {"address": "192.0.2.10", "username": "majakka", "credential_ref": "ssh_key_lab"},
    "tags": ["lab", "apt"],
}
FORM = {
    "name": "Web 01",
    "kind": "host",
    "address": "192.0.2.10",
    "transport": "ssh",
    "auth": "key",
    "tags": "lab, apt,",
}


def _post(c: TestClient, path: str, data: dict[str, str]) -> Any:
    return c.post(path, data={**data, "csrf": csrf_from(c, "/targets/new")})


def _audit(c: TestClient) -> list[tuple[str, str, dict[str, Any]]]:
    entries = c.get("/api/audit", params={"category": "target"}).json()["entries"]
    return [(e["action"], e["subject"], e["detail"]) for e in entries]


def test_api_create_change_delete(client: TestClient) -> None:
    c = client
    r = c.post("/api/targets", json=WEB01)
    assert r.status_code == 201
    made = r.json()
    assert (made["id"], made["source"], made["tags"]) == (WEB01["name"], "majakka", ["apt", "lab"])
    path = f"/api/targets/{made['id']}"
    assert c.get(path).json() == made
    assert {t["id"] for t in c.get("/api/targets").json()} == {"t1", made["id"]}
    assert c.post("/api/targets", json=WEB01).status_code == 409

    changed = c.put(path, json={**WEB01, "name": "renamed"}).json()
    assert (changed["id"], changed["name"]) == (made["id"], "renamed")
    assert c.put(path, json={**WEB01, "id": "other"}).status_code == 422
    assert c.delete(path).status_code == 204
    assert c.get(path).status_code == c.delete(path).status_code == 404
    assert c.put(path, json=WEB01).status_code == 404
    assert _audit(c) == [
        ("target.deleted", made["id"], {}),
        ("target.updated", made["id"], {"changed_settings": ["name"]}),
        ("target.created", made["id"], {"address": "192.0.2.10"}),
    ]


def test_targets_survive_a_restart(client: TestClient, settings: Settings) -> None:
    client.post("/api/targets", json=WEB01)
    with TestClient(create_app(settings)) as again:
        assert again.app.state.runtime.inventory.get(WEB01["name"])  # type: ignore[attr-defined]


def test_plugin_targets_are_read_only(client: TestClient) -> None:
    c = client
    assert c.put("/api/targets/t1", json=WEB01).status_code == 409
    assert c.delete("/api/targets/t1").status_code == 409
    assert c.post("/api/targets", json={**WEB01, "id": "t1"}).status_code == 409
    assert c.get("/targets/t1/edit").status_code == 404
    assert "/targets/t1/edit" not in c.get("/targets").text


@pytest.mark.parametrize(
    ("change", "connection"),
    [
        ({"name": ""}, {}),
        ({"name": "???"}, {}),  # no id can be made from it
        ({"id": "a/b"}, {}),
        ({"tags": ["a,b"]}, {}),
        ({}, {"address": "two words"}),
        ({}, {"address": "-oProxyCommand=x"}),
        ({}, {"port": 70000}),
        ({}, {"password": "not-saved"}),
        ({}, {"options": {"password": "not-saved"}}),
        ({}, {"credential_ref": "../x"}),
        # The master key must never be sent to a host as its password.
        ({}, {"credential_ref": "majakka_secret_key"}),
        ({}, {"credential_ref": "key"}),  # environment variable MAJAKKA_SECRET_KEY
    ],
)
def test_bad_input_is_refused(
    client: TestClient, change: dict[str, Any], connection: dict[str, Any]
) -> None:
    body = {**WEB01, **change, "connection": {**WEB01["connection"], **connection}}
    assert client.post("/api/targets", json=body).status_code == 422
    assert len(client.get("/api/targets").json()) == 1


def test_web_form(client: TestClient) -> None:
    c = client
    page = _post(c, "/targets/new", {**FORM, "credential_ref": "not_there"}).text
    assert "Saved Web 01." in page and "no secret named not_there" in page
    assert 'href="/targets/web-01/edit"' in page
    # An option without a form field survives an edit.
    connection = {"address": "192.0.2.10", "options": {"connect_timeout": 5}}
    c.put("/api/targets/web-01", json={**WEB01, "connection": connection})
    assert 'value="apt, lab"' in c.get("/targets/web-01/edit").text
    _post(c, "/targets/web-01/edit", {**FORM, "port": "2222", "auth": "password"})
    saved = c.get("/api/targets/web-01").json()["connection"]
    assert saved["port"] == 2222
    assert saved["options"] == {"connect_timeout": 5, "auth": "password"}
    assert "Deleted Web 01." in _post(c, "/targets/web-01/delete", {}).text
    assert c.get("/targets/web-01/edit").status_code == 404


def test_web_form_shows_errors_and_keeps_the_input(client: TestClient) -> None:
    r = _post(client, "/targets/new", {**FORM, "address": "two words"})
    assert r.status_code == 400
    assert "Address: enter a hostname" in r.text and 'value="two words"' in r.text
    r = _post(client, "/targets/new", {**FORM, "id": "t1"})
    assert r.status_code == 400 and "already a target with the id t1" in r.text
    assert client.post("/targets/new", data=FORM).status_code == 400  # no CSRF


def test_readers_cannot_change_targets(reader_client: TestClient) -> None:
    c = reader_client
    assert c.post("/api/targets", json=WEB01).status_code == 403
    assert c.delete("/api/targets/t1").status_code == 403
    assert c.get("/targets/new").status_code == 403
    assert c.post("/targets/new").status_code == 403
    assert "/targets/new" not in c.get("/targets").text
