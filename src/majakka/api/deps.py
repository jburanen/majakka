from __future__ import annotations

from fastapi import Request

from majakka.core.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime  # type: ignore[no-any-return]


def current_actor(request: Request) -> str:
    # TODO(roadmap: auth): replace with real authentication (OIDC / local users).
    return "anonymous"
