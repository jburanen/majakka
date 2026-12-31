"""Consoles of plugins, and those of Proxmox VE."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from majakka.core.plugins import ActionSpec, Console, Plugin, PluginManifest
from majakka.core.plugins.manager import LoadedPlugin
from majakka.plugins.proxmox import api

HOST = {
    "name": "web",
    "address": "192.0.2.10",
    "os_type": "linux",
    "ping": False,
    "tags": [],
    "plugins": ["demo"],
    "settings": {"username": "majakka", "auth": "password", "password": "pw"},
}
SOCKET = "/consoles/demo/socket?host=web"


class Echo(Console):
    kind = "terminal"
    name = "shell <1>"

    def __init__(self) -> None:
        self.sizes: list[tuple[int, int]] = []
        self.sent: asyncio.Queue[bytes] = asyncio.Queue()

    async def send(self, data: bytes) -> None:
        await self.sent.put(data)

    async def resize(self, columns: int, rows: int) -> None:
        self.sizes.append((columns, rows))

    async def output(self) -> AsyncIterator[bytes]:
        yield b"hello"
        while (data := await self.sent.get()) != b"exit":
            yield data


class DemoPlugin(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon="<path d='M4 4h16'/>",
        capabilities=["networking"],
        id="demo",
        short_name="demo",
        long_name="Demo plugin",
        version="1",
        uses_hosts=True,
        actions=[ActionSpec(short_name="shell", name="Open a shell", uses_hosts=True)],
        console_action="shell",
    )

    def __init__(self) -> None:
        self.opened: list[Echo] = []
        self.closed = 0

    @asynccontextmanager
    async def open_console(self, view: dict[str, str]) -> AsyncIterator[Console]:
        if view.get("what") == "gone":
            raise ValueError("It is not there any more.")
        if view.get("what") == "crash":
            raise RuntimeError("a secret")
        self.opened.append(Echo())
        try:
            yield self.opened[-1]
        finally:
            self.closed += 1


def _load(client: TestClient) -> DemoPlugin:
    plugin = DemoPlugin()
    plugins = client.app.state.runtime.plugins.plugins  # type: ignore[attr-defined]
    plugins["demo"] = LoadedPlugin(plugin, "test")
    return plugin


@pytest.fixture
def demo(client: TestClient) -> DemoPlugin:
    plugin = _load(client)
    assert client.post("/api/hosts", json=HOST).status_code == 201
    return plugin


def _log(client: TestClient) -> str:
    return client.get("/logs?log=activity").text


def test_a_console(client: TestClient, demo: DemoPlugin) -> None:
    page = client.get("/consoles/demo?host=web")
    assert page.status_code == 200 and f'data-socket="{SOCKET}"' in page.text
    with client.websocket_connect(SOCKET) as ws:
        assert ws.receive_json() == {"kind": "terminal", "name": "shell <1>", "password": ""}
        ws.send_text(json.dumps({"columns": 80, "rows": 24}))
        assert ws.receive_bytes() == b"hello"
        ws.send_text(json.dumps({"columns": 10**9, "rows": 24}))  # nonsense is ignored
        ws.send_bytes(b"ls")
        assert ws.receive_bytes() == b"ls"
        ws.send_bytes(b"exit")
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_bytes()
        assert closed.value.reason == "The console was closed."
    assert demo.opened[0].sizes == [(80, 24)] and demo.closed == 1
    assert "demo.shell" in _log(client)


@pytest.mark.parametrize(
    ("query", "problem"),
    [
        ("host=web&what=gone", "It is not there any more."),
        ("host=web&what=crash", "The console could not be opened."),
        ("host=other", "The plugin does not use this host."),
    ],
)
def test_a_console_that_does_not_open(
    client: TestClient, demo: DemoPlugin, query: str, problem: str
) -> None:
    with client.websocket_connect(f"/consoles/demo/socket?{query}") as ws:
        assert ws.receive_json() == {"error": problem}


def test_who_may_open_one(client: TestClient, demo: DemoPlugin) -> None:
    # A page of another site.
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(SOCKET, headers={"origin": "https://example.com"}),
    ):
        pass
    client.cookies.clear()  # not signed in
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(SOCKET):
        pass
    assert not demo.opened


def test_read_only_users_have_none(reader_client: TestClient) -> None:
    demo = _load(reader_client)
    assert reader_client.get("/consoles/demo?host=web").status_code == 403
    with reader_client.websocket_connect(SOCKET) as ws:
        assert ws.receive_json() == {"error": "Your role does not allow consoles."}
    assert not demo.opened


# ------------------------------------------------------------------ Proxmox VE
class Answer:
    def __init__(self, data: Any) -> None:
        self.status, self.ok, self.reason = 200, True, "OK"
        self._data = data

    def json(self) -> Any:
        return {"data": self._data}


class Socket:
    def __init__(self, says: list[bytes]) -> None:
        self.says, self.heard = says, list[bytes]()

    async def send(self, data: bytes) -> None:
        self.heard.append(data)

    async def chunks(self) -> AsyncIterator[bytes]:
        for data in self.says:
            yield data


class Http:
    def __init__(self, *says: bytes) -> None:
        self.socket = Socket(list(says))
        self.asked: list[str] = []

    async def request(self, method: str, path: str, **more: Any) -> Answer:
        self.asked.append(f"{method} {path}")
        begun = {"user": "majakka@pve!majakka-pve1", "ticket": "PVEVNC:a+b", "port": 5900}
        return Answer(begun | ({"password": "abcdefgh"} if "vncproxy" in path else {}))

    @asynccontextmanager
    async def open_socket(self, path: str, *, compress: bool = True) -> AsyncIterator[Socket]:
        assert not compress  # Proxmox VE does not take it
        self.asked.append(path)
        yield self.socket


async def test_the_terminal_of_a_container() -> None:
    http = Http(b"O", b"K$ ", b"more")
    guest = api.Guest(vmid=103, kind="lxc")
    async with api.Api(http).terminal("pve-a", guest, "dns (103)") as console:
        await console.resize(80, 24)
        await console.send("\u00e9".encode())
        assert [x async for x in console.output()] == [b"$ ", b"more"]
    assert http.asked == [
        "POST /api2/json/nodes/pve-a/lxc/103/termproxy",
        "/api2/json/nodes/pve-a/lxc/103/vncwebsocket?port=5900&vncticket=PVEVNC%3Aa%2Bb",
    ]
    assert http.socket.heard == [
        b"majakka@pve!majakka-pve1:PVEVNC:a+b\n",
        b"1:80:24:",
        b"0:2:\xc3\xa9",
    ]


@pytest.mark.parametrize("says", [[b"no"], []])
async def test_a_terminal_that_is_refused(says: list[bytes]) -> None:
    guest = api.Guest(vmid=103, kind="lxc")
    with pytest.raises(api.ApiError):
        async with api.Api(Http(*says)).terminal("pve-a", guest, "dns (103)"):
            pass


async def test_the_screen_of_a_virtual_machine() -> None:
    http = Http(b"RFB 003.008\n")
    guest = api.Guest(vmid=101, kind="qemu")
    async with api.Api(http).screen("pve-a", guest, "web (101)") as console:
        assert console.password == "abcdefgh"
        await console.send(b"x" * (api.MAX_SENT + 1))
        assert [x async for x in console.output()] == [b"RFB 003.008\n"]
    assert [len(x) for x in http.socket.heard] == [api.MAX_SENT, 1]
