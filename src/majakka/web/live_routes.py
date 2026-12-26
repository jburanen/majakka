"""The stream that tells majakka.js what changed (server-sent events), see core/live.py."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from majakka.core.auth.models import Principal
from majakka.core.runtime import Runtime
from majakka.web.security import authorize_api

router = APIRouter(include_in_schema=False)

HEARTBEAT = 20.0  # seconds: majakka.js expects to hear something within SILENT_AFTER
MAX_SECONDS = 600.0  # then the browser connects again, and signs in with its session again
HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",  # nginx would keep the messages back
}


def _message(event: str, **data: str) -> str:
    # A browser drops a message without data.
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _stream(rt: Runtime, principal: Principal) -> AsyncIterator[str]:
    end = time.monotonic() + MAX_SECONDS
    checked = time.monotonic()
    with rt.live.listen(principal) as listener:
        yield "retry: 3000\n" + _message("ready")
        while not listener.closed and time.monotonic() < end:
            changes = await listener.wait(HEARTBEAT)
            if time.monotonic() - checked >= HEARTBEAT:
                # The session may have ended, or the user may have another role now.
                now = await rt.auth.validate_session(listener.principal)
                if now is None:
                    return
                listener.principal = now
                checked = time.monotonic()
            for change in changes:
                yield _message(change.topic, id=change.id)
            if not changes and not listener.closed:
                yield _message("ping")


@router.get("/live")
async def live(
    request: Request, principal: Annotated[Principal, Depends(authorize_api)]
) -> StreamingResponse:
    """401 without a session, and no redirect: the browser then stops trying."""
    rt: Runtime = request.app.state.runtime
    return StreamingResponse(
        _stream(rt, principal), media_type="text/event-stream", headers=HEADERS
    )
