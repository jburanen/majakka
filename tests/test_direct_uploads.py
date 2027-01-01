"""Uploads that go from the browser straight to the server of a plugin: what Majakka does."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import (
    ADMIN_PASSWORD,
    OPERATOR_PASSWORD,
    READER_PASSWORD,
    csrf_from,
    drawer_get,
    login,
)
from direct_upload_example import EXAMPLE, PLUGIN, TOKEN, add_drawer, ask, end, save, serving
from majakka.config import Settings
from majakka.core import direct_uploads
from majakka.core.plugin_package import read_manifest, write_manifest
from majakka.core.plugins import (
    ActionResult,
    Button,
    FieldType,
    Filters,
    Form,
    InputField,
    PluginManifest,
    UploadProblem,
    UploadTicket,
)
from majakka.core.plugins.manager import PluginManager
from majakka.core.plugins.uploads import browser_origin, split_address
from majakka.core.transport.certificate import ServerCertificate
from majakka.web.request_checks import CONTENT_POLICY

FILES = "https://files.example.lan"
OTHER = "https://other.example.lan:8443"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.plugins.directory = EXAMPLE
    return settings


def _sources(client: TestClient, path: str = "/") -> list[str]:
    """Where a page may connect to, besides what every page may."""
    policy = client.get(path).headers["content-security-policy"]
    (connect,) = (p for p in policy.split("; ") if p.startswith("connect-src "))
    assert policy.replace(connect, "") == re.sub(r"connect-src [^;]*", "", CONTENT_POLICY)
    usual = "connect-src 'self' https://cdn.jsdelivr.net"
    assert connect.startswith(usual)
    return connect.removeprefix(usual).split()


def _rt(client: TestClient) -> Any:
    return client.app.state.runtime  # type: ignore[attr-defined]


def _call(client: TestClient, call: Any, *args: Any) -> Any:
    return client.portal.call(call, *args)  # type: ignore[union-attr]


def _plugin(client: TestClient) -> Any:
    return _rt(client).plugins.plugins[PLUGIN].instance


def _tickets(client: TestClient, address: str, ticket: str = "Ticket abc") -> list[Any]:
    """The plugin gives this one from now on. Returns the uploads that it is asked about."""
    asked: list[Any] = []

    async def upload_ticket(upload: Any) -> UploadTicket:
        asked.append(upload)
        return UploadTicket(address=address, ticket=ticket)

    _plugin(client).upload_ticket = upload_ticket
    return asked


def _as(client: TestClient, name: str, password: str) -> None:
    client.cookies.clear()
    login(client, name, password)


# ------------------------------------------------------------------ the content policy
def test_the_policy_follows_the_settings_and_the_switch(client: TestClient) -> None:
    switch = _rt(client).plugin_switch
    assert _sources(client) == []  # enabled, without an address
    save(client, "https://Files.example.lan:443/")
    assert _sources(client) == [FILES] == _sources(client, "/hosts")
    save(client, OTHER)
    assert _sources(client) == [OTHER]  # and no longer the one before
    _call(client, switch.set, PLUGIN, False)
    assert _sources(client) == []
    _call(client, switch.set, PLUGIN, True)
    assert _sources(client) == [OTHER]
    save(client, "")
    assert _sources(client) == []


def test_only_who_can_upload_is_told_the_address(client: TestClient) -> None:
    save(client, FILES)
    _as(client, "operator", OPERATOR_PASSWORD)
    assert _sources(client) == [FILES]
    _as(client, "reader", READER_PASSWORD)
    assert _sources(client) == []
    client.cookies.clear()
    assert _sources(client, "/login") == []


@pytest.mark.parametrize(
    "wrong",
    [
        "files.example.lan",
        "ftp://files.example.lan",
        "https://*.example.lan",
        "https://*",
        "https://files.example.lan; script-src *",
        "https://files.example.lan https://evil.example.com",
        "https://files.example.lan,https://evil.example.com",
        "https://files.example.lan\n",
        "https://files.example.lan/upload",
        "https://files.example.lan?x",
        "https://user@files.example.lan",
        "https://files.example.lan\\@evil.example.com",
        "https://files.example.lan:0",
        "https://files.example.lan:99999",
        "https://[2001:db8::1]",
        "https://fil\u00e9s.example.lan",
        "https://",
    ],
)
def test_only_an_origin_can_be_saved(client: TestClient, wrong: str) -> None:
    save(client, FILES)
    if wrong.strip() != FILES:
        assert save(client, wrong).status_code == 400
    assert _sources(client) == [FILES]


def test_origins_are_written_as_browsers_do() -> None:
    assert browser_origin(" HTTP://Files.Example.LAN:80/ ") == "http://files.example.lan"
    assert browser_origin("https://192.0.2.1:080") == "https://192.0.2.1:80"
    assert split_address("https://a.example:443/b?c=%20") == ("https://a.example", "/b?c=%20")


def test_a_plugin_cannot_change_the_address(client: TestClient) -> None:
    save(client, FILES)
    ctx = _plugin(client).ctx
    with pytest.raises(ValueError, match="settings page"):
        _call(client, ctx.save_settings, {"browser": OTHER})
    _call(client, ctx.save_settings, {"browser": FILES, "server": "http://127.0.0.1:2"})
    assert ctx.settings() == {"browser": FILES, "server": "http://127.0.0.1:2"}
    assert _sources(client) == [FILES]


# ------------------------------------------------------------------ tickets
def test_a_ticket_goes_to_the_browser_once(client: TestClient) -> None:
    save(client, FILES)
    asked = _tickets(client, f"{FILES}/upload/1?a=b")
    r = ask(client, name="../a b.tgz", size=str(7 * 1024**3))
    given = r.json()
    assert r.headers["cache-control"] == "no-store"
    assert given["address"] == f"{FILES}/upload/1?a=b" and given["ticket"] == "Ticket abc"
    (upload,) = asked
    assert (upload.name, upload.size) == ("../a b.tgz", 7 * 1024**3)
    assert (upload.place, upload.action, upload.params) == ("files", "upload", {"note": "x"})
    assert upload.id == given["upload"] and "note" not in repr(upload)

    told: list[Any] = []

    async def done(upload: Any) -> ActionResult:
        told.append(upload)
        return ActionResult(message="It is there.")

    _plugin(client).upload_done = done
    assert end(client, given["upload"]).json()["toast"]["message"] == "It is there."
    assert told == asked
    again = end(client, given["upload"]).json()
    assert not again["ok"] and "does not know this upload" in again["message"] and len(told) == 1


@pytest.mark.parametrize(
    "address",
    [
        f"{OTHER}/upload",
        "http://files.example.lan/upload",
        "https://files.example.lan:8443/upload",
        "https://files.example.lan.evil.example.com/upload",
        "https://files.example.lan@evil.example.com/upload",
        "https://files.example.lan\\@evil.example.com/upload",
        "//files.example.lan/upload",
        "/upload",
        "https://files.example.lan",
        "https://files.example.lan/a b",
        "",
        None,
    ],
)
def test_a_ticket_for_another_origin_is_refused(client: TestClient, address: Any) -> None:
    save(client, FILES)
    _tickets(client, address, "Ticket very-secret")
    r = ask(client)
    given = r.json()
    assert not given["ok"] and "ticket" in given["message"]
    assert "address" not in given and "very-secret" not in r.text
    assert not _rt(client).direct_uploads._open


def test_the_address_may_change_while_the_plugin_makes_a_ticket(client: TestClient) -> None:
    save(client, FILES)

    async def upload_ticket(upload: Any) -> UploadTicket:
        await _rt(client).plugin_options.save(PLUGIN, {"server": "http://x", "browser": OTHER})
        return UploadTicket(address=f"{FILES}/upload", ticket="Ticket abc")

    _plugin(client).upload_ticket = upload_ticket
    assert not ask(client).json()["ok"]


@pytest.mark.parametrize("ticket", [f"Bearer {TOKEN}", "a\r\nX-More: 1", "", " a", "\u20ac", None])
def test_what_cannot_be_a_ticket(client: TestClient, ticket: Any) -> None:
    save(client, FILES)
    _tickets(client, f"{FILES}/upload", ticket)
    r = ask(client)
    assert not r.json()["ok"] and TOKEN not in r.text


def test_the_token_cannot_be_in_the_address_either(client: TestClient) -> None:
    save(client, FILES)
    _tickets(client, f"{FILES}/upload?token={TOKEN}")
    r = ask(client)
    assert not r.json()["ok"] and TOKEN not in r.text


def test_neither_is_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    save(client, FILES)
    _tickets(client, f"{FILES}/upload/in-address", "Ticket in-ticket")
    given = ask(client).json()
    end(client, given["upload"], problem="refused", status="500")
    _tickets(client, f"{OTHER}/upload/in-address", "Ticket in-ticket")
    ask(client)

    async def broken(upload: Any) -> UploadTicket:
        raise RuntimeError("Ticket in-ticket at in-address")

    _plugin(client).upload_ticket = broken
    answer = ask(client)
    assert "RuntimeError" in answer.text and "in-ticket" not in answer.text
    out = capfd.readouterr()
    logged = caplog.text + out.out + out.err + client.get("/logs?log=activity").text
    assert "upload.plugin_failed" in logged and "upload-example.upload" in logged
    assert "in-ticket" not in logged and "in-address" not in logged
    assert "in-ticket" not in repr(UploadTicket("in-address", "in-ticket"))


def test_who_gets_a_ticket(client: TestClient) -> None:
    save(client, FILES)
    asked = _tickets(client, f"{FILES}/upload")
    token = csrf_from(client, "/hosts")
    _as(client, "reader", READER_PASSWORD)
    assert ask(client).status_code == 403
    _as(client, "operator", OPERATOR_PASSWORD)
    assert ask(client, csrf=token).status_code == 400  # of another session
    assert ask(client, "/dashboard/panels/upload_example/files/actions/other").status_code == 404
    assert ask(client, name="").status_code == 400
    for size in ("-1", "1.5", "x", "", "9" * 16, "9" * 17):
        assert ask(client, size=size).status_code == 400, size
    assert not asked
    given = ask(client).json()
    assert given["ok"] and len(asked) == 1
    # Only the same user says how it ended.
    _as(client, "admin", ADMIN_PASSWORD)
    assert "does not know" in end(client, given["upload"]).json()["message"]
    _as(client, "operator", OPERATOR_PASSWORD)
    _call(client, _rt(client).plugin_switch.set, PLUGIN, False)
    assert ask(client).status_code == 404
    client.cookies.clear()
    r = client.post("/dashboard/panels/upload_example/files/actions/upload/uploads")
    assert r.url.path == "/login"


def test_admin_only_panels(client: TestClient) -> None:
    save(client, FILES)
    asked = _tickets(client, f"{FILES}/upload")
    plugin = _plugin(client)
    panel = plugin.manifest.panels[0].model_copy(update={"admin_only": True})
    plugin.manifest = plugin.manifest.model_copy(update={"panels": [panel]})
    _as(client, "operator", OPERATOR_PASSWORD)
    assert ask(client).status_code == 403 and not asked


def test_what_is_refused_before_there_is_a_ticket(client: TestClient) -> None:
    asked = _tickets(client, f"{FILES}/upload")
    assert "“Address for browsers”" in ask(client).json()["message"]
    save(client, "http://files.example.lan")
    client.headers["origin"] = "https://majakka.example.lan"
    assert "over HTTPS" in ask(client).json()["message"]
    client.headers["origin"] = "http://files.example.lan"
    assert "Majakka itself" in ask(client).json()["message"]
    assert not asked


def test_the_plugin_can_refuse_a_file(client: TestClient) -> None:
    save(client, FILES)
    assert ask(client, size=str(51 * 1024**3)).json()["message"] == "Files can be up to 50 GiB."


def test_unfinished_uploads_are_forgotten(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(client, FILES)
    _tickets(client, f"{FILES}/upload")
    uploads = _rt(client).direct_uploads
    ids = [ask(client).json()["upload"] for _ in range(direct_uploads.MAX_OPEN + 2)]
    assert list(uploads._open) == ids[2:]
    monkeypatch.setattr(direct_uploads, "MAX_AGE", -1)
    last = ask(client).json()["upload"]
    assert list(uploads._open) == [last]


# ------------------------------------------------------------------ how it ended
@pytest.mark.parametrize(
    ("how", "problem", "said"),
    [
        ({"problem": "cancelled"}, UploadProblem.CANCELLED, ""),
        ({"problem": "refused", "status": "413"}, UploadProblem.REFUSED, "too large"),
        ({"problem": "refused", "status": "418"}, UploadProblem.REFUSED, "(418)"),
        ({"problem": "outdated"}, UploadProblem.OUTDATED, "reload the page"),
        ({"problem": "unreadable"}, UploadProblem.UNREADABLE, "Choose it again"),
        ({"problem": "unknown", "reached": "true"}, UploadProblem.REFUSED, "ended the upload"),
        ({"problem": "unknown", "reached": "false"}, UploadProblem.UNREACHABLE, "not reach"),
    ],
)
def test_failures_in_plain_words(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    how: dict[str, str],
    problem: UploadProblem,
    said: str,
) -> None:
    async def nothing(host: str, port: int) -> ServerCertificate:
        assert (host, port) == ("files.example.lan", 443)
        raise ConnectionError

    monkeypatch.setattr(direct_uploads, "fetch_certificate", nothing)
    save(client, FILES)
    _tickets(client, f"{FILES}/upload")
    told: list[Any] = []

    async def failed(upload: Any, why: UploadProblem) -> None:
        told.append((upload.name, why))

    _plugin(client).upload_failed = failed
    answer = end(client, ask(client).json()["upload"], **how).json()
    assert not answer["ok"] and said in answer["message"] and told == [("a.tgz", problem)]
    assert (answer["toast"] is None) == (not said)


@pytest.mark.parametrize("trusted", [True, False])
def test_the_certificate(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, trusted: bool
) -> None:
    async def shown(host: str, port: int) -> ServerCertificate:
        return ServerCertificate("", "", "", "", "", trusted)

    monkeypatch.setattr(direct_uploads, "fetch_certificate", shown)
    save(client, FILES)
    _tickets(client, f"{FILES}/upload")
    answer = end(client, ask(client).json()["upload"], problem="unknown", reached="false").json()
    assert ("not trust its certificate" in answer["message"]) == (not trusted)


def test_a_plugin_that_fails_afterwards(client: TestClient) -> None:
    save(client, FILES)
    _tickets(client, f"{FILES}/upload")

    async def done(upload: Any) -> ActionResult:
        raise ConnectionError("Cannot connect to files:8090.")

    _plugin(client).upload_done = done
    message = end(client, ask(client).json()["upload"]).json()["message"]
    assert "The file was sent" in message and "files:8090" in message
    # Not even then: what the user is told about the upload comes first.
    r = end(client, ask(client).json()["upload"], problem="refused", status="507")
    assert "space" in r.json()["message"]
    assert end(client, "x", problem="nonsense").status_code == 400


# ------------------------------------------------------------------ drawers, and the field
def test_a_drawer(client: TestClient) -> None:
    save(client, FILES)
    asked = _tickets(client, f"{FILES}/upload")
    plugin = _plugin(client)
    drawer = add_drawer(client)

    async def done(upload: Any) -> ActionResult:
        return ActionResult(ok=False, message="No.", errors={"files": "Not this one."})

    plugin.upload_done = done
    page = drawer_get(client, drawer).text
    assert "data-direct" in page and "data-drop" in page and "upload-progress" in page
    action = f"{drawer}/actions/upload"
    given = ask(client, action).json()
    assert asked[0].place == "add"
    # Not through the panel: it is another place.
    assert "does not know" in end(client, given["upload"]).json()["message"]
    answer = end(client, given["upload"], action).json()
    assert (answer["ok"], answer["errors"]) == (False, {"files": "Not this one."})
    _as(client, "reader", READER_PASSWORD)
    assert ask(client, action).status_code == 403


def test_a_direct_field_needs_the_setting(client: TestClient) -> None:
    page = client.get("/dashboard/panels/upload_example/files").text
    assert "data-direct" in page and "data-drop" in page
    plugin = _plugin(client)
    plugin.manifest = plugin.manifest.model_copy(update={"settings": []})
    assert "browser_address" in client.get("/dashboard/panels/upload_example/files").text


def test_fields() -> None:
    def manifest(*fields: InputField) -> PluginManifest:
        example = json.loads((EXAMPLE / "majakka_upload_example" / "manifest.json").read_text())
        return PluginManifest(**example | {"settings": list(fields)})

    address = InputField(name="a", label="A", browser_address=True)
    assert manifest(address)
    for wrong in (
        lambda: InputField(name="a", label="A", direct=True),
        lambda: InputField(name="a", label="A", browser_address=True, default=FILES),
        lambda: InputField(name="a", label="A", browser_address=True, presets={"x": FILES}),
        lambda: InputField(name="a", label="A", browser_address=True, lines=2),
        lambda: InputField(name="a", label="A", browser_address=True, type=FieldType.SECRET),
        lambda: Filters(fields=[address]),
        lambda: Form(fields=[address], button=Button(action="a", label="A")),
        lambda: manifest(address, address.model_copy(update={"name": "b"})),
    ):
        with pytest.raises(ValidationError):
            wrong()


# ------------------------------------------------------------------ the example
def test_the_manifest_of_the_example_is_up_to_date() -> None:
    folder = EXAMPLE / "majakka_upload_example"
    plugin = PluginManager.load_class("the_upload_example", folder / "__init__.py")
    file = folder / "manifest.json"
    assert read_manifest(file.read_bytes()) == plugin.manifest
    assert json.loads(write_manifest(plugin.manifest)) == json.loads(file.read_text())


@pytest.fixture
def files(tmp_path: Path) -> Iterator[Any]:
    with serving(tmp_path / "files", "http://testserver") as server:
        yield server


def test_the_example_from_start_to_end(client: TestClient, files: Any) -> None:
    at = f"http://127.0.0.1:{files.server_port}"
    save(client, at, at)
    r = ask(client)
    given = r.json()
    assert given["ok"] and TOKEN not in r.text
    headers = {"Authorization": given["ticket"]}
    wrong = httpx.put(given["address"], content=b"hello", headers={"Authorization": "Ticket x"})
    assert wrong.status_code == 403
    assert wrong.headers["access-control-allow-origin"] == "http://testserver"
    # The browser says that it is there, but it is not.
    other = ask(client).json()
    assert "did not arrive" in end(client, other["upload"]).json()["message"]
    assert httpx.put(given["address"], content=b"hell", headers=headers).status_code == 400
    assert httpx.put(given["address"], content=b"hello", headers=headers).status_code == 201
    assert httpx.put(given["address"], content=b"hello", headers=headers).status_code == 403
    assert end(client, given["upload"]).json()["message"] == "Uploaded a.tgz."
    (file,) = files.folder.iterdir()
    assert file.read_bytes() == b"hello"
