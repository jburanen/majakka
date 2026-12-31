"""The description of the API, and a page to try it, for users who are signed in."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse

from majakka.core.auth.models import Principal, Role
from majakka.web.request_checks import CONTENT_POLICY
from majakka.web.security import authorize_api, require_page

router = APIRouter(include_in_schema=False)
Reader = Annotated[Principal, Depends(require_page(Role.READ_ONLY))]

_CDN = "https://cdn.jsdelivr.net"
_UI = f"{_CDN}/npm/swagger-ui-dist@5.36.0"
# With the hashes, the browser refuses any other file than these.
_STYLE_HASH = "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"
_SCRIPT_HASH = "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"
_POLICY = CONTENT_POLICY.replace("script-src 'self'", f"script-src 'self' {_CDN}").replace(
    "style-src 'self'", f"style-src 'self' {_CDN}"
)
_PAGE = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Majakka API</title>
  <link rel="stylesheet" href="{_UI}/swagger-ui.css"
        integrity="{_STYLE_HASH}" crossorigin="anonymous">
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="{_UI}/swagger-ui-bundle.js"
          integrity="{_SCRIPT_HASH}" crossorigin="anonymous"></script>
  <script src="/static/api-docs.js"></script>
</body>
</html>
"""


@router.get("/openapi.json", dependencies=[Depends(authorize_api)])
async def schema(request: Request) -> JSONResponse:
    described: dict[str, Any] = request.app.openapi()
    return JSONResponse(described)


@router.get("/docs")
async def docs(_: Reader) -> HTMLResponse:
    return HTMLResponse(_PAGE, headers={"Content-Security-Policy": _POLICY})
