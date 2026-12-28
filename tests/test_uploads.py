"""Files that users send with a form in a panel, and what commands on a host read from stdin."""

from __future__ import annotations

import asyncio
import json
import shlex
import shutil
import subprocess
from collections.abc import Sequence
from typing import Any

import asyncssh
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from conftest import csrf_from
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    FieldType,
    Filters,
    Form,
    InputField,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginManifest,
    UploadedFile,
)
from majakka.core.transport.ssh import SSHTransport
from majakka.core.transport.winrm import WinRMTransport
from majakka.web import dashboard_routes

FILES = InputField(name="files", label="Pictures", type=FieldType.FILES)
SEND = Button(action="send", label="Send")


class Album(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["storage"],
        id="album",
        short_name="album",
        long_name="Album",
        version="1",
        actions=[ActionSpec(short_name="send", name="Send")],
        panels=[PanelSpec(id="all", title="All", actions=["send"])],
    )
    got: Sequence[UploadedFile] = ()

    async def panel(self, panel_id: str) -> PanelContent:
        return PanelContent(blocks=[Form(fields=[FILES], button=SEND)])

    async def panel_action(self, panel_id: str, action: str, params: Any) -> ActionResult:
        return ActionResult(message="No files.")

    async def panel_upload(
        self, panel_id: str, action: str, params: Any, files: Sequence[UploadedFile]
    ) -> ActionResult:
        type(self).got = files
        return ActionResult(message=f"{len(files)} in {params['to']}.")


@pytest.fixture
def album(client: TestClient) -> TestClient:
    plugins = client.app.state.runtime.plugins  # type: ignore[attr-defined]
    loaded = plugins.plugins["ntfy"]
    plugins.plugins["album"] = type(loaded)(
        **{**vars_of(loaded), "instance": Album(loaded.instance.ctx)}
    )
    return client


def vars_of(loaded: Any) -> dict[str, Any]:
    names = getattr(loaded, "__slots__", None) or vars(loaded)
    return {n: getattr(loaded, n) for n in names}


def _send(client: TestClient, files: list[tuple[str, bytes]] | None = None) -> Any:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps({"to": "a"})}
    given = [("files", f) for f in files or []]
    address = "/dashboard/panels/album/all/actions/send"
    return client.post(address, data=data, files=given or None)


def test_files_reach_the_plugin(album: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    page = album.get("/dashboard/panels/album/all").text
    assert 'type="file"' in page and "data-files" in page and "data-drop" in page
    assert _send(album).json()["toast"]["message"] == "No files."
    r = _send(album, [("a.png", b"\x89\x00\xff"), ("../b", b"")])
    assert r.json()["toast"]["message"] == "2 in a."
    # As the browser sent them: the plugin checks the names.
    assert [(f.name, f.data) for f in Album.got] == [("a.png", b"\x89\x00\xff"), ("../b", b"")]
    assert "89" not in repr(Album.got[0])
    monkeypatch.setattr(dashboard_routes, "MAX_UPLOAD", 1000)
    assert _send(album, [("a", b"x" * 1000)]).status_code == 413


def test_only_forms_ask_for_files() -> None:
    for wrong in (
        lambda: Filters(fields=[FILES]),
        lambda: ActionSpec(short_name="a", name="A", inputs=[FILES]),
        lambda: Form(fields=[FILES, FILES.model_copy(update={"name": "b"})], button=SEND),
        lambda: Form(fields=[FILES], button=SEND, instant=True),
        lambda: InputField(name="f", label="F", type=FieldType.FILES, default="x"),
    ):
        with pytest.raises(ValidationError):
            wrong()


@pytest.mark.skipif(not shutil.which("sh"), reason="needs a shell")
@pytest.mark.parametrize("asks", [True, False])
async def test_stdin_never_has_the_password_for_sudo(asks: bool) -> None:
    async def handle(process: asyncssh.SSHServerProcess[bytes]) -> None:
        given = await process.stdin.read()
        inner = process.command or ""
        if inner.startswith("sudo "):
            inner = shlex.split(inner)[-1]
            if asks:  # sudo reads one line then
                assert given.startswith(b"hunter2\n")
                given = given.partition(b"\n")[2]
        done = await asyncio.to_thread(
            subprocess.run, ["sh", "-c", inner], input=given, capture_output=True, check=False
        )
        process.stdout.write(done.stdout)
        process.exit(done.returncode)

    class Anyone(asyncssh.SSHServer):
        def begin_auth(self, username: str) -> bool:
            return False

    server = await asyncssh.listen(
        "127.0.0.1",
        0,
        server_factory=Anyone,
        server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
        process_factory=handle,
        encoding=None,
    )
    conn = await asyncssh.connect("127.0.0.1", server.get_port(), known_hosts=None, username="x")
    data = b"first\nhunter2\n\x00\xff last"
    async with SSHTransport(conn, "hunter2") as t:
        count = "od -An -tx1 | tr -d ' \\n'"
        for sudo in (True, False):
            result = await t.run(count, sudo=sudo, stdin=data)
            assert result.ok and result.stdout == data.hex(), result
        assert (await t.run("cat", sudo=True, stdin=b"\xff")).stdout == "\ufffd"
    server.close()


async def test_windows_takes_no_stdin() -> None:
    transport = WinRMTransport.__new__(WinRMTransport)
    with pytest.raises(ValueError, match="no stdin"):
        await transport.run("x", stdin=b"x")
