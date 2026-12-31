"""Consoles of plugins (core/plugins/console.py): their page, and the WebSocket behind it.

First the server says what it opened, as JSON: the kind of the console, or an error. The browser
answers with JSON once its viewer is there, for a terminal with the size. From then on, messages in
bytes are the console itself, in both directions, and text from the browser is a new size.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, Response
from starlette.requests import HTTPConnection

from majakka.core.auth.models import Principal, Role
from majakka.core.models import Host
from majakka.core.plugins import Console
from majakka.core.plugins.manager import LoadedPlugin
from majakka.core.runtime import Runtime
from majakka.log import get_logger
from majakka.web import render
from majakka.web.request_checks import from_elsewhere
from majakka.web.security import Forbidden, current_principal, require_page

log = get_logger(__name__)
router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]
OPEN_SECONDS = 45  # to connect to the console
READY_SECONDS = 30  # for the browser to load its viewer
CHECK_SECONDS = 20.0  # between looks at whether the user may still use it
MAX_REASON = 120  # bytes: a WebSocket allows 123
MAX_SIZE = 1000  # columns or rows of a terminal
MAX_VIEW_TEXT = 1000


def _rt(connection: HTTPConnection) -> Runtime:
    return connection.app.state.runtime  # type: ignore[no-any-return]


def _find(
    connection: HTTPConnection, principal: Principal, plugin: str
) -> tuple[LoadedPlugin, Host]:
    """The plugin, and the host that the console is on."""
    rt = _rt(connection)
    loaded = rt.plugins.plugins.get(plugin)
    if loaded is None or loaded.instance.manifest.console_action is None:
        raise HTTPException(404, "There is no such console.")
    if not principal.can_write(plugin):
        raise Forbidden
    host = rt.inventory.get(connection.query_params.get("host", ""))
    if host is None or plugin not in rt.host_use.plugins_for(host):
        raise HTTPException(404, "The plugin does not use this host.")
    return loaded, host


@router.get("/consoles/{plugin}", response_class=HTMLResponse)
async def console_page(request: Request, plugin: str, principal: Reader) -> Response:
    _, host = _find(request, principal, plugin)
    return await render(
        request,
        "console.html",
        host=host,
        socket=f"/consoles/{plugin}/socket?{request.url.query}",
    )


@router.websocket("/consoles/{plugin}/socket")
async def console_socket(socket: WebSocket, plugin: str) -> None:
    rt = _rt(socket)
    user = None
    # A page of another site could open it with the cookie of the user, and there is no csrf here.
    if not from_elsewhere(socket, rt.auth.base_url):
        user = await current_principal(socket)
    if user is None:
        await socket.close(1008)  # before it was accepted: the answer is 403
        return
    principal: Principal = user
    await socket.accept()
    try:
        loaded, host = _find(socket, principal, plugin)
    except HTTPException as exc:
        await _refuse(socket, str(exc.detail))
        return
    except Forbidden:
        await _refuse(socket, "Your role does not allow consoles.")
        return
    view = dict(socket.query_params)
    if any(len(k) + len(v) > MAX_VIEW_TEXT for k, v in view.items()):
        await _refuse(socket, "There is no such console.")
        return

    manifest = loaded.instance.manifest
    action = manifest.log_name(manifest.console_action or "")

    async def record(success: bool, **detail: Any) -> None:
        await rt.activity.record(
            action, host, actor=principal.username, success=success, detail=detail
        )

    async def allowed() -> bool:
        now = await rt.auth.validate_session(principal)
        current = rt.inventory.get(host.id)
        return (
            now is not None
            and now.can_write(plugin)
            and rt.plugins.plugins.get(plugin) is loaded
            and current is not None
            and plugin in rt.host_use.plugins_for(current)
        )

    async with AsyncExitStack() as stack:
        try:
            async with asyncio.timeout(OPEN_SECONDS):
                console = await stack.enter_async_context(loaded.instance.open_console(view))
        except Exception as exc:  # noqa: BLE001 - the user sees it
            if isinstance(exc, ValueError):
                problem = str(exc)
            elif isinstance(exc, TimeoutError):
                problem = "The host did not answer in time."
            else:  # not its text: a library could put a secret in it
                log.warning("console.failed", plugin=plugin, error=type(exc).__name__)
                problem = "The console could not be opened."
            await record(False, reason=problem[:300])
            await _refuse(socket, problem)
            return
        await record(True, console=console.name)
        await _serve(socket, console, allowed)


async def _refuse(socket: WebSocket, problem: str) -> None:
    try:
        await socket.send_json({"error": problem})
    except Exception:  # noqa: BLE001 - the browser is gone already
        return
    await _close(socket, "")


async def _close(socket: WebSocket, reason: str) -> None:
    short = reason.encode()[:MAX_REASON].decode(errors="ignore")
    try:
        await socket.close(1000, short)
    except Exception:  # noqa: BLE001 - the browser is gone already
        log.debug("console.closed_already")


async def _serve(
    socket: WebSocket, console: Console, allowed: Callable[[], Awaitable[bool]]
) -> None:
    """Until one side ends it, or the user may no longer use it."""

    async def ready() -> bool:
        async with asyncio.timeout(READY_SECONDS):
            message = await socket.receive()
        if message["type"] == "websocket.disconnect":
            return False
        await _resize(console, message.get("text"))
        return True

    async def from_browser() -> str:
        while True:
            message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                return ""
            if data := message.get("bytes"):
                await console.send(data)
            else:
                await _resize(console, message.get("text"))

    async def to_browser() -> str:
        async for data in console.output():
            await socket.send_bytes(data)
        return "The console was closed."

    async def watch() -> str:
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            if not await allowed():
                return "Your session ended, or you may no longer use this console."

    try:
        await socket.send_json(
            {"kind": console.kind, "name": console.name, "password": console.password}
        )
        if not await ready():
            return
    except Exception:  # noqa: BLE001 - the browser is gone, or did not load the viewer
        await _close(socket, "The console did not start in the browser.")
        return
    tasks = [asyncio.create_task(part()) for part in (from_browser, to_browser, watch)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    ended = next(iter(done))
    exc = ended.exception()
    if exc is None:
        reason = ended.result()
    elif isinstance(exc, ConnectionError):
        reason = str(exc)
    else:
        log.info("console.ended", error=type(exc).__name__)
        reason = "The connection was lost."
    await _close(socket, reason)


async def _resize(console: Console, text: str | None) -> None:
    """``text`` comes from the browser. What is not a size is ignored."""
    try:
        size = json.loads(text or "")
        columns, rows = size["columns"], size["rows"]
    except (ValueError, KeyError, TypeError):
        return
    if all(type(n) is int and 1 <= n <= MAX_SIZE for n in (columns, rows)):
        await console.resize(columns, rows)
