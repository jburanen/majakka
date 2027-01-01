"""Uploads that go straight to the server of a plugin, in a real browser: Majakka and the example
server of examples/direct-upload on two origins. Needs Chrome or Edge, which the machines of GitHub
have: there, a missing browser is a failure."""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD
from direct_upload_example import EXAMPLE, PLUGIN, TOKEN, add_drawer, save, server, serving
from majakka.config import Settings
from majakka.core.tls import read_identity, server_context
from test_https import _issue, _key, _pem

playwright = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

MB = 1024 * 1024
PAGE = f"/plugins/{PLUGIN}"


class Gate(server.UploadServer):  # type: ignore[name-defined, misc]
    """Stops reading after the first part of a file until ``open`` is set."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.open = threading.Event()

    def received(self, size: int) -> None:
        self.open.wait(30)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """The browser closing a connection is what some tests are about."""


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.plugins.directory = EXAMPLE
    return settings


@pytest.fixture
def majakka(client: TestClient) -> Iterator[str]:
    """Majakka itself on a free port: its address."""
    config = uvicorn.Config(
        client.app, host="127.0.0.1", port=0, lifespan="off", log_level="warning"
    )
    running = uvicorn.Server(config)
    task = client.portal.start_task_soon(running.serve)  # type: ignore[union-attr]
    while not running.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}"
    client.portal.call(client.app.state.runtime.live.close)  # type: ignore
    running.should_exit = running.force_exit = True
    task.result(20)


@pytest.fixture
def browser() -> Iterator[Any]:
    with playwright.sync_playwright() as p:
        for channel in ("chrome", "msedge"):
            try:
                found = p.chromium.launch(channel=channel)
                break
            except playwright.Error:
                continue
        else:
            if os.environ.get("GITHUB_ACTIONS"):
                pytest.fail("neither Chrome nor Edge could be started")
            pytest.skip("needs Chrome or Edge")
        yield found
        found.close()


@pytest.fixture
def page(browser: Any, majakka: str) -> Any:
    page = browser.new_page()
    page.set_default_timeout(15_000)
    page.goto(f"{majakka}/login")
    page.fill("input[name=username]", "admin")
    page.fill("input[name=password]", ADMIN_PASSWORD)
    page.click("button[type=submit]")
    page.wait_for_url(f"{majakka}/")
    return page


@pytest.fixture
def files(tmp_path: Path, majakka: str) -> Iterator[Any]:
    with serving(tmp_path / "files", majakka, Gate) as made:
        yield made
        made.open.set()


@pytest.fixture
def large(tmp_path: Path) -> Path:
    """More than what fits in the buffers between the browser and the server."""
    path = tmp_path / "large.tgz"
    path.write_bytes(os.urandom(MB) * 64)
    return path


def _open(page: Any, majakka: str, client: TestClient, files: Any) -> None:
    at = f"http://127.0.0.1:{files.server_port}"
    save(client, at, at)
    page.goto(majakka + PAGE)
    page.wait_for_selector("[data-direct]", state="attached")


def _send(page: Any, *paths: Path) -> None:
    page.set_input_files("[data-direct]", [str(p) for p in paths])
    page.click("button[data-action=upload]")


def _wait(what: Any) -> None:
    until = time.monotonic() + 15
    while not what():
        assert time.monotonic() < until, "this did not happen in time"
        time.sleep(0.05)


def _percent(page: Any, within: str = "#main") -> int:
    return int(page.evaluate(f"document.querySelector('{within} .upload-progress progress').value"))


def test_a_file_goes_to_the_server_with_progress(
    page: Any, majakka: str, client: TestClient, files: Any, large: Path
) -> None:
    sent: list[Any] = []
    page.on("request", sent.append)
    _open(page, majakka, client, files)
    _send(page, large)
    page.wait_for_selector(".upload-progress", state="visible")
    _wait(lambda: 0 < _percent(page) < 100)
    assert "of 64 MiB" in page.inner_text(".upload-sent")
    assert page.is_disabled("button[data-action=upload]")
    # The panel loads again meanwhile, as after a job: the upload goes on, and so does its progress.
    done = "majakka:live', {detail: {topic: 'plugin', id: 'upload_example'}}"
    with page.expect_response(f"**/dashboard/panels/{PLUGIN}/files"):
        page.evaluate(f"document.dispatchEvent(new CustomEvent('{done}))")
    page.wait_for_timeout(200)
    assert page.is_visible(".upload-progress")
    files.open.set()
    page.wait_for_selector("text=Uploaded large.tgz.")
    page.wait_for_selector(".upload-progress", state="hidden")
    (stored,) = files.folder.iterdir()
    assert stored.read_bytes() == large.read_bytes()

    (put,) = (r for r in sent if r.method == "PUT")
    headers = put.all_headers()
    assert headers["authorization"].startswith("Ticket ") and "cookie" not in headers
    assert TOKEN not in str([(r.url, r.all_headers()) for r in sent])
    to_majakka = [r for r in sent if r.url.startswith(majakka) and r.method == "POST"]
    sizes = [int(r.all_headers().get("content-length", 0)) for r in to_majakka]
    assert len(sizes) == 2 and max(sizes) < 2000


def test_cancel(page: Any, majakka: str, client: TestClient, files: Any, large: Path) -> None:
    _open(page, majakka, client, files)
    _send(page, large)
    _wait(lambda: 0 < _percent(page) < 100)
    page.click("button[aria-label='Cancel the upload']")
    page.wait_for_selector(".upload-progress", state="hidden")
    files.open.set()
    _wait(lambda: not files.uploads)  # the plugin was told, and cleaned up
    _wait(lambda: not list(files.folder.iterdir()))
    # The file is still chosen, and can be sent after all.
    page.click("button[data-action=upload]:enabled")
    page.wait_for_selector("text=Uploaded large.tgz.")


def test_a_drawer(page: Any, majakka: str, client: TestClient, files: Any, large: Path) -> None:
    at = f"http://127.0.0.1:{files.server_port}"
    save(client, at, at)
    drawer = add_drawer(client)
    field, send = "#drawer [data-direct]", "#drawer button[data-action=upload]"

    def start() -> None:
        page.goto(f"{majakka}{PAGE}?drawer={drawer}")
        page.set_input_files(field, str(large))
        page.click(send)
        _wait(lambda: 0 < _percent(page, "#drawer") < 100)

    start()
    page.keyboard.press("Escape")
    page.click("dialog.ask button.secondary")  # go on
    page.wait_for_selector("dialog.ask", state="detached")
    assert page.is_visible("#drawer .upload-progress") and page.is_disabled(send)
    page.keyboard.press("Escape")
    page.click("dialog.ask >> text=Stop the upload >> nth=-1")
    page.wait_for_selector(field, state="detached")
    files.open.set()
    _wait(lambda: not files.uploads)
    files.open.clear()
    start()
    files.open.set()
    page.wait_for_selector("text=Uploaded large.tgz.")
    page.wait_for_selector(field, state="detached")
    assert "drawer=" not in page.url


def test_a_question_before_the_page_is_left(
    page: Any, majakka: str, client: TestClient, files: Any, large: Path
) -> None:
    asked: list[str] = []
    page.on("dialog", lambda d: (asked.append(d.type), d.accept()))
    _open(page, majakka, client, files)
    page.goto(f"{majakka}/hosts")
    page.goto(majakka + PAGE)
    assert not asked  # not without an upload
    _send(page, large)
    _wait(lambda: 0 < _percent(page) < 100)
    page.goto(f"{majakka}/hosts")
    assert asked == ["beforeunload"]
    files.open.set()
    _wait(lambda: not files.uploads)  # told by the page that was left


def test_files_that_are_dropped(page: Any, majakka: str, client: TestClient, files: Any) -> None:
    files.open.set()
    _open(page, majakka, client, files)
    page.evaluate(
        """() => {
          const dataTransfer = new DataTransfer();
          for (const name of ["a.txt", "b.txt"]) dataTransfer.items.add(new File([name], name));
          const zone = document.querySelector("[data-drop]");
          const how = { dataTransfer, bubbles: true, cancelable: true };
          zone.dispatchEvent(new DragEvent("drop", how));
        }"""
    )
    assert page.inner_text(".upload-name") == "2 files"
    page.click("button[data-action=upload]")
    for name in ("a.txt", "b.txt"):
        page.wait_for_selector(f"text=Uploaded {name}.")
    assert {p.read_text() for p in files.folder.iterdir()} == {"a.txt", "b.txt"}


def test_the_address_changed_after_the_page_was_opened(
    page: Any, majakka: str, client: TestClient, files: Any, tmp_path: Path
) -> None:
    files.open.set()
    small = tmp_path / "small.txt"
    small.write_text("hello")
    _open(page, majakka, client, files)
    at = f"http://localhost:{files.server_port}"
    save(client, at, f"http://127.0.0.1:{files.server_port}")
    _send(page, small)
    page.wait_for_selector("text=reload the page and try again")
    assert not files.uploads and not list(files.folder.iterdir())
    page.reload()
    _send(page, small)
    page.wait_for_selector("text=Uploaded small.txt.")


def test_problems_in_plain_words(
    page: Any, majakka: str, client: TestClient, files: Any, tmp_path: Path
) -> None:
    files.open.set()
    small = tmp_path / "small.txt"
    small.write_text("hello")
    at = f"http://127.0.0.1:{files.server_port}"
    _open(page, majakka, client, files)

    def said(text: str) -> None:
        _send(page, small)
        page.wait_for_selector(f"text={text}")
        page.reload()
        page.wait_for_selector("[data-direct]", state="attached")

    # The server says no.
    real = server.Handler.do_PUT
    server.Handler.do_PUT = lambda self: self.answer(507)
    try:
        said("it has not enough space left (507)")
        files.majakka = "http://elsewhere.example.lan"  # does not let pages of this Majakka in
        said("does not accept files from the address at which you opened Majakka")
    finally:
        server.Handler.do_PUT = real
        files.majakka = majakka
    with socket.socket() as unused:  # nothing listens there
        unused.bind(("127.0.0.1", 0))
        nowhere = f"http://127.0.0.1:{unused.getsockname()[1]}"
    save(client, nowhere, at)
    page.reload()
    page.wait_for_selector("[data-direct]", state="attached")
    said(f"Your browser could not reach {nowhere}")


def test_a_certificate_that_is_not_trusted(
    page: Any, majakka: str, client: TestClient, files: Any, tmp_path: Path
) -> None:
    files.open.set()
    cert, key = _issue("127.0.0.1")
    context = server_context(read_identity(_pem(cert) + _key(key)))
    small = tmp_path / "small.txt"
    small.write_text("hello")
    with serving(tmp_path / "tls", majakka, Gate, tls=context) as tls:
        save(
            client,
            f"https://127.0.0.1:{tls.server_port}",
            f"http://127.0.0.1:{files.server_port}",
        )
        page.goto(majakka + PAGE)
        page.wait_for_selector("[data-direct]", state="attached")
        _send(page, small)
        page.wait_for_selector("text=it does not trust its certificate")
