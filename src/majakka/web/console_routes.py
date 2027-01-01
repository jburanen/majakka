"""Consoles of plugins (core/plugins/console.py): their page, and the WebSocket behind it.

First the server says what it opened, as JSON: the kind of the console, or an error. The browser
answers with JSON once its viewer is there, for a terminal with the size. From then on, messages in
bytes are the console itself, in both directions, and text from the browser is a new size.

A console that the web interface of the host shows itself (NativeConsole) has no WebSocket here. Its
page goes on to that by way of /open, or first to /sign-in. Majakka cannot see whether the user is
signed in there, so a cookie has when they last went from one to the other.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from typing import Annotated, Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.requests import HTTPConnection

from majakka.core.auth.models import Principal, Role
from majakka.core.models import Host
from majakka.core.plugins import Console, NativeConsole
from majakka.core.plugins.console import check_web_address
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
AGAIN_SECONDS = 60  # opening the same console again so soon: the user was not signed in there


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
    loaded, host = _find(request, principal, plugin)
    try:
        native = await _native(loaded, _view(request))
    except ValueError as exc:
        return await _native_page(request, loaded, host, problem=str(exc))
    if native is None:
        return await render(
            request,
            "console.html",
            host=host,
            socket=f"/consoles/{plugin}/socket?{request.url.query}",
        )
    signed_in, opened, what = _last(request, _cookie(principal, plugin, host))
    now = time.time()
    if not native.sign_in_lasts:
        then = "open"
    elif not 0 <= now - signed_in < native.sign_in_lasts:
        then = "sign-in"
    elif what == _what(request) and now - opened < AGAIN_SECONDS:
        then = ""  # it did not work, it seems: let the user choose
    else:
        then = "open"
    return await _native_page(request, loaded, host, native, then=then)


@router.get("/consoles/{plugin}/open")
async def open_native(request: Request, plugin: str, principal: Reader) -> Response:
    """To a console in the web interface of its host."""
    loaded, host = _find(request, principal, plugin)
    _own_pages_only(request)
    rt, manifest = _rt(request), loaded.instance.manifest
    action = manifest.log_name(manifest.console_action or "")
    try:
        native = await _native(loaded, _view(request))
    except ValueError as exc:
        await rt.activity.record(
            action,
            host,
            actor=principal.username,
            success=False,
            detail={"reason": str(exc)[:300]},
        )
        return await _native_page(request, loaded, host, problem=str(exc))
    if native is None:  # that was changed meanwhile
        return RedirectResponse(f"/consoles/{plugin}?{request.url.query}", 303)
    await rt.activity.record(
        action,
        host,
        actor=principal.username,
        success=True,
        detail={"console": native.name, "where": manifest.long_name},
    )
    response = RedirectResponse(native.url, 303)
    if native.sign_in_lasts:
        cookie, now = _cookie(principal, plugin, host), int(time.time())
        # /sign-in removed it, so what is there is from a sign-in before that.
        signed_in = _last(request, cookie)[0] or now
        # Until the browser closes, as with a sign-in at most web interfaces.
        response.set_cookie(
            cookie,
            f"{signed_in}.{now}.{_what(request)}",
            path=f"/consoles/{plugin}",
            httponly=True,
            secure=rt.auth.base_url.startswith("https://"),
            samesite="lax",
        )
    return response


@router.get("/consoles/{plugin}/sign-in")
async def sign_in_native(request: Request, plugin: str, principal: Reader) -> Response:
    """To where the user signs in to the web interface of the host."""
    loaded, host = _find(request, principal, plugin)
    _own_pages_only(request)
    view = _view(request)
    native = None
    try:
        native = await _native(loaded, view)
        if native is None or not native.sign_in_lasts:
            return RedirectResponse(f"/consoles/{plugin}?{request.url.query}", 303)
        address = check_web_address(await _ask(loaded, loaded.instance.console_sign_in(view)))
    except ValueError as exc:
        return await _native_page(request, loaded, host, native, problem=str(exc))
    response = RedirectResponse(address, 303)
    response.delete_cookie(_cookie(principal, plugin, host), path=f"/consoles/{plugin}")
    return response


def _own_pages_only(request: Request) -> None:
    if from_elsewhere(request, _rt(request).auth.base_url):
        raise HTTPException(403, "Open the console from Majakka.")


def _view(connection: HTTPConnection) -> dict[str, str]:
    view = dict(connection.query_params)
    if any(len(k) + len(v) > MAX_VIEW_TEXT for k, v in view.items()):
        raise HTTPException(404, "There is no such console.")
    return view


async def _ask[T](loaded: LoadedPlugin, answer: Awaitable[T]) -> T:
    """What the plugin says. Raises ValueError with a message for the user."""
    try:
        async with asyncio.timeout(OPEN_SECONDS):
            return await answer
    except ValueError:
        raise
    except TimeoutError as exc:
        raise ValueError("The host did not answer in time.") from exc
    except Exception as exc:  # not its text: a library could put a secret in it
        plugin = loaded.instance.manifest.id
        log.warning("console.failed", plugin=plugin, error=type(exc).__name__)
        raise ValueError("The console could not be opened.") from exc


async def _native(loaded: LoadedPlugin, view: dict[str, str]) -> NativeConsole | None:
    return await _ask(loaded, loaded.instance.native_console(view))


async def _native_page(
    request: Request,
    loaded: LoadedPlugin,
    host: Host,
    native: NativeConsole | None = None,
    *,
    then: str = "",
    problem: str = "",
) -> Response:
    """``then``: where its script goes on to by itself, "open" or "sign-in"."""
    base = f"/consoles/{loaded.instance.manifest.id}"
    return await render(
        request,
        "native_console.html",
        host=host,
        native=native,
        where=loaded.instance.manifest.long_name,
        open_href=f"{base}/open?{request.url.query}",
        sign_in_href=f"{base}/sign-in?{request.url.query}",
        then=then,
        problem=problem,
    )


def _cookie(principal: Principal, plugin: str, host: Host) -> str:
    """Its name. Another user of the same browser has another one."""
    who = json.dumps([principal.key, plugin, host.id])
    return f"majakka_console_{hashlib.sha256(who.encode()).hexdigest()[:16]}"


def _what(request: Request) -> str:
    about = urlencode(sorted(request.query_params.items()), quote_via=quote)
    return hashlib.sha256(about.encode()).hexdigest()[:16]


def _last(request: Request, cookie: str) -> tuple[int, int, str]:
    """When the user signed in, and when they opened which console. Zeros if that is not known."""
    signed_in, _, rest = request.cookies.get(cookie, "").partition(".")
    opened, _, what = rest.partition(".")
    if not all(re.fullmatch(r"[0-9]{1,12}", n) for n in (signed_in, opened)):
        return 0, 0, ""
    return int(signed_in), int(opened), what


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
    try:
        view = _view(socket)
        # Otherwise it would go around what the user's own account there may do.
        if await _native(loaded, view) is not None:
            await _refuse(
                socket, "This console is in the web interface of the host. Open it again."
            )
            return
    except HTTPException as exc:
        await _refuse(socket, str(exc.detail))
        return
    except ValueError as exc:
        await _refuse(socket, str(exc))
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
            {
                "kind": console.kind,
                "name": console.name,
                "password": console.password,
                "clipboard": console.clipboard,
            }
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
