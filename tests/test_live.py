"""Live updates: the stream that tells open pages what changed, who hears of what, and that it
ends when the session does or Majakka stops."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka import cli
from majakka.config import Settings
from majakka.core.auth.models import Principal, Role
from majakka.core.events import EventBus
from majakka.core.jobs import JobKind
from majakka.core.live import Change, LiveUpdates, Topic
from majakka.core.models import Event
from majakka.main import create_app
from majakka.web import live_routes


def _user(name: str) -> Principal:
    return Principal(
        username=name, display_name=name, role=Role.READ_ONLY, provider="local", auth_time=0
    )


def _messages(text: str) -> list[tuple[str, Any]]:
    found = []
    for block in text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            found.append((lines["event"], json.loads(lines["data"])))
    return found


async def test_changes_that_come_together_are_sent_once() -> None:
    bus = EventBus()
    live = LiveUpdates(bus)
    with live.listen(_user("ann")) as listener:
        for _ in range(3):
            live.busy_changed()
            await bus.publish(Event(type="job.step", source="core", data={"job_id": "j1"}))
        assert await listener.wait(1) == [Change(Topic.BUSY), Change(Topic.JOB, "j1")]
        assert await listener.wait(0.01) == []
        # From a thread, as a plugin may.
        await asyncio.to_thread(live.busy_changed)
        assert await listener.wait(1) == [Change(Topic.BUSY)]
    live.busy_changed()  # nobody listens any more
    assert not live._listeners


async def test_only_who_can_see_a_toast_hears_of_it() -> None:
    live = LiveUpdates(EventBus())
    ann, bob = _user("ann"), _user("bob")
    with live.listen(ann) as hers, live.listen(bob) as his:
        live.toasts_changed("apt", ann.key)
        assert await hers.wait(1) == [Change(Topic.TOASTS)]
        assert await his.wait(0.01) == []
        live.toasts_changed("apt", None)
        assert await hers.wait(1) == await his.wait(1) == [Change(Topic.TOASTS)]


async def test_pages_hear_that_a_plugin_is_done(client: TestClient) -> None:
    jobs = client.app.state.runtime.jobs  # type: ignore[attr-defined]
    done: list[str] = []
    jobs.on_work_done = done.append
    with jobs._work("apt"), jobs._work("apt"):
        pass
    assert done == ["apt"]  # once, after the last of its actions
    live = LiveUpdates(EventBus())
    with live.listen(_user("ann")) as listener:
        live.plugin_done("apt")
        assert await listener.wait(1) == [Change(Topic.PLUGIN, "apt")]


def test_a_job_and_a_toast_reach_the_stream(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live_routes, "MAX_SECONDS", 1.5)
    monkeypatch.setattr(live_routes, "HEARTBEAT", 0.5)
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    seen: list[str] = []

    async def collect(event: Event) -> None:
        seen.append(event.type)

    rt.events.subscribe("job.", collect)

    async def act() -> None:
        while not rt.live._listeners:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        ids.append(await rt.jobs.submit(JobKind.PATCH_CHECK, ["gone"], {}, "admin"))
        rt.toasts.add("apt", "Hello")

    ids: list[str] = []
    client.portal.start_task_soon(act)  # type: ignore[union-attr]
    r = client.get("/live")
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["x-accel-buffering"] == "no"
    assert "set-cookie" not in r.headers
    found = _messages(r.text)
    assert found[0] == ("ready", {})
    assert ("job", {"id": ids[0]}) in found
    assert {"busy", "toasts", "ping"} <= {name for name, _ in found}
    assert "Hello" not in r.text  # only that there is one
    assert seen[0] == "job.started" and len(seen) == 2


def test_no_stream_without_a_session(setup_client: TestClient) -> None:
    # No redirect to the sign-in page: the browser would take it for a broken stream.
    assert setup_client.get("/live", follow_redirects=False).status_code == 401


def test_the_stream_ends_with_the_session(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live_routes, "HEARTBEAT", 0.1)
    auth = client.app.state.runtime.auth  # type: ignore[attr-defined]
    real, asked = auth.validate_session, 0

    async def validate(principal: Principal) -> Principal | None:
        nonlocal asked
        asked += 1
        return await real(principal) if asked < 3 else None

    monkeypatch.setattr(auth, "validate_session", validate)
    assert _messages(client.get("/live").text)[0][0] == "ready"  # and it returns
    assert asked == 3


def test_a_page_that_reads_itself_leaves_the_session_alone(client: TestClient) -> None:
    csrf_from(client, "/hosts")
    assert "set-cookie" in client.get("/jobs").headers
    r = client.get("/jobs", headers={"X-Majakka-Background": "1"})
    assert "set-cookie" not in r.headers


def test_the_server_stops_with_a_page_open(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a real server: it waits for open connections, and a stream never ends by itself."""
    monkeypatch.setattr("majakka.main.create_app", lambda: create_app(settings))

    async def signed_in() -> Principal:
        return _user("ann")

    async def valid(principal: Principal) -> Principal:
        return principal

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = cli.make_server("127.0.0.1", port)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started and server.app is not None
    server.app.dependency_overrides[live_routes.authorize_api] = signed_in
    rt = server.app.state.runtime
    monkeypatch.setattr(rt.auth, "validate_session", valid)
    rt.auth._setup_complete = True

    def listeners(count: int) -> bool:
        end = time.monotonic() + 5
        while len(rt.live._listeners) != count and time.monotonic() < end:
            time.sleep(0.02)
        return len(rt.live._listeners) == count

    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10, trust_env=False) as c:
        with c.stream("GET", "/live") as r:
            assert r.status_code == 200, r.read()
            text = r.iter_text()  # kept: without it, httpx closes the connection
            assert "ready" in next(text)
            assert listeners(1)
        assert listeners(0)  # a page that was closed is forgotten at once
        with c.stream("GET", "/live") as r:
            text = r.iter_text()
            next(text)
            started = time.monotonic()
            server.should_exit = True
            assert "".join(text) == ""  # ended properly
            thread.join(10)
    assert not thread.is_alive() and time.monotonic() - started < 5
