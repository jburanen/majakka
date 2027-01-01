"""The plugin and the server of examples/direct-upload, as they are, for the tests."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.plugins import (
    Button,
    DrawerContent,
    DrawerGroup,
    DrawerSpec,
    Fields,
    FieldType,
    InputField,
)

EXAMPLE = Path(__file__).parents[1] / "examples" / "direct-upload"
PLUGIN = "upload_example"
TOKEN = "the-token-of-the-plugin-itself"
ACTION = f"/dashboard/panels/{PLUGIN}/files/actions/upload"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("direct_upload_server", EXAMPLE / "server.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look there
    spec.loader.exec_module(module)
    return module


server = _load()


@contextmanager
def serving(folder: Path, majakka: str, kind: Any = None, tls: Any = None) -> Iterator[Any]:
    """The server on a free port. ``majakka``: the origin of the pages that may send files."""
    folder.mkdir(exist_ok=True)
    made = (kind or server.UploadServer)(("127.0.0.1", 0), folder, TOKEN, majakka)
    if tls:
        made.socket = tls.wrap_socket(made.socket, server_side=True)
    threading.Thread(target=made.serve_forever, daemon=True).start()
    try:
        yield made
    finally:
        made.shutdown()
        made.server_close()


def save(client: TestClient, browser: str, at: str = "http://127.0.0.1:1", **more: str) -> Any:
    """As an administrator does it on the settings page."""
    page = f"/plugins/{PLUGIN}/settings"
    data = {"options": "yes", "option-server": at, "option-browser": browser}
    data |= {"option-token": TOKEN, "csrf": csrf_from(client, page)}
    return client.post(page, data=data | more)


def ask(client: TestClient, action: str = ACTION, **more: str) -> Any:
    """For a ticket, as uploads.js does it."""
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps({"note": "x"})}
    return client.post(f"{action}/uploads", data=data | {"name": "a.tgz", "size": "5"} | more)


def end(client: TestClient, upload: str, action: str = ACTION, **how: str) -> Any:
    data = {"csrf": csrf_from(client, "/hosts"), "problem": ""} | how
    return client.post(f"{action}/uploads/{upload}", data=data)


def add_drawer(client: TestClient) -> str:
    """Gives the plugin the same field in a drawer. Returns the address of the drawer."""
    plugin = client.app.state.runtime.plugins.plugins[PLUGIN].instance  # type: ignore[attr-defined]
    spec = DrawerSpec(id="add", title="Add", actions=["upload"])
    plugin.manifest = plugin.manifest.model_copy(update={"drawers": [spec]})
    field = InputField(name="files", label="Files", type=FieldType.FILES, direct=True)

    async def view(drawer_id: str, view: dict[str, str]) -> DrawerContent:
        group = DrawerGroup(title="File", parts=[Fields(fields=[field])])
        return DrawerContent(columns=[[group]], save=Button(action="upload", label="Send"))

    plugin.drawer_view = view
    return f"/drawers/{PLUGIN}/add"
