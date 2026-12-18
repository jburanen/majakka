from __future__ import annotations

from fastapi import Request

from majakka.core.runtime import Runtime
from majakka.web.security import current_principal


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


async def current_actor(request: Request) -> str:
    """The signed-in user, recorded on jobs and audit entries."""
    principal = await current_principal(request)
    return principal.username if principal else "anonymous"
