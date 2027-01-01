"""ASGI application factory: ``uvicorn majakka.main:create_app --factory``."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import BaseRoute

from majakka import __version__
from majakka.api.routes import public_router
from majakka.api.routes import router as api_router
from majakka.config import Settings, get_settings
from majakka.core.plugins.manager import LoadedPlugin
from majakka.core.runtime import Runtime
from majakka.core.secrets import derive_key
from majakka.log import configure_logging
from majakka.web import (
    WEB_DIR,
    account_routes,
    api_docs_routes,
    auth_routes,
    console_routes,
    dashboard_routes,
    drawer_routes,
    host_details_routes,
    host_key_routes,
    host_routes,
    https_routes,
    icon_routes,
    live_routes,
    log_routes,
    map_routes,
    nav_routes,
    notification_routes,
    ops_routes,
    pages,
    plugin_import_routes,
    reboot_routes,
    render,
    search_routes,
    setup_routes,
    syslog_routes,
    system_routes,
    table_routes,
    toast_routes,
    topology_routes,
    workflow_routes,
)
from majakka.web.https import HttpsListener, HttpsRedirect
from majakka.web.request_checks import SECURITY_HEADERS, BodyLimit, content_policy
from majakka.web.security import (
    SESSION_COOKIE,
    BackgroundRequests,
    Forbidden,
    ForwardedClient,
    LogContext,
    LoginRequired,
    SecureSessionCookie,
    Sessions,
    authorize_api,
)

SETUP_ALLOWED = ("/setup", "/static/", "/api/health")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(json=settings.env != "development")
    runtime = Runtime.build(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await runtime.start()
        listener = HttpsListener(app, settings.host, runtime.tls)
        runtime.tls.on_change = listener.apply
        await listener.apply()
        yield
        runtime.live.close()  # the pages that are open over HTTPS too
        await listener.stop()
        await runtime.stop()

    # Without the built-in pages about the API, which are open to everyone: see api_docs_routes.
    app = FastAPI(
        title="Majakka",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runtime = runtime
    plugin_routes: dict[str, list[BaseRoute]] = {}

    def add_routes(loaded: LoadedPlugin) -> None:
        plugin_router = loaded.instance.router()
        if plugin_router is None:
            return
        before = len(app.router.routes)
        app.include_router(
            plugin_router,
            prefix=f"/api/plugins/{loaded.id}",
            dependencies=[Depends(authorize_api)],
        )
        plugin_routes[loaded.id] = app.router.routes[before:]
        app.openapi_schema = None  # made again when someone asks for it

    def remove_routes(loaded: LoadedPlugin) -> None:
        gone = plugin_routes.pop(loaded.id, [])
        app.router.routes[:] = [r for r in app.router.routes if r not in gone]
        app.openapi_schema = None

    runtime.plugins.on_load = add_routes
    runtime.plugins.on_unload = remove_routes

    async def setup_gate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if not runtime.auth.setup_complete and not path.startswith(SETUP_ALLOWED):
            if path.startswith("/api/"):
                response: Response = JSONResponse({"detail": "first-run setup required"}, 503)
            else:
                response = RedirectResponse("/setup", 303)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        # Pages may send files to the servers of some plugins. Only the users who can do that are
        # told where those are, so not anyone at the sign-in page.
        principal = getattr(request.state, "principal", None)
        send_to = runtime.direct_uploads.origins(principal.can_write) if principal else []
        response.headers.setdefault("Content-Security-Policy", content_policy(send_to))
        return response

    app.add_middleware(BodyLimit)  # added first = innermost, which it has to be
    # Added before the session middleware = runs inside it.
    app.add_middleware(BaseHTTPMiddleware, dispatch=setup_gate)
    app.add_middleware(
        Sessions,
        secret_key=derive_key(runtime.master_key, "session").hex(),
        session_cookie=SESSION_COOKIE,
        seconds=lambda: runtime.system.session_seconds,
        same_site="lax",
        https_only=settings.base_url.startswith("https://"),
    )
    app.add_middleware(BackgroundRequests)
    app.add_middleware(LogContext)
    app.add_middleware(SecureSessionCookie, base_url=lambda: runtime.auth.base_url)
    app.add_middleware(HttpsRedirect, tls=runtime.tls)
    # Added last = runs first, so everything else sees the real client address.
    app.add_middleware(ForwardedClient, proxies=runtime.proxies)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> Response:
        # FastAPI would repeat the input, which can hold a password.
        errors = [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, 422)

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired) -> Response:
        return RedirectResponse(f"/login?next={quote(exc.next_url, safe='/')}", 303)

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden) -> Response:
        return await render(
            request,
            "error.html",
            status_code=403,
            title="Not allowed",
            message="Your role does not allow this page.",
        )

    app.include_router(public_router)
    app.include_router(api_router)
    app.include_router(api_docs_routes.router)
    app.include_router(auth_routes.router)
    app.include_router(setup_routes.router)
    app.include_router(dashboard_routes.router)
    app.include_router(drawer_routes.router)
    app.include_router(console_routes.router)
    app.include_router(toast_routes.router)
    app.include_router(live_routes.router)
    app.include_router(nav_routes.router)
    app.include_router(icon_routes.router)
    app.include_router(table_routes.router)
    app.include_router(plugin_import_routes.router)  # before /plugins/<plugin>
    app.include_router(ops_routes.router)
    app.include_router(map_routes.router)
    app.include_router(topology_routes.router)
    app.include_router(search_routes.router)
    app.include_router(host_routes.router)
    app.include_router(host_details_routes.router)
    app.include_router(reboot_routes.router)
    app.include_router(workflow_routes.router)
    app.include_router(host_key_routes.router)
    app.include_router(pages.router)
    app.include_router(system_routes.router)
    app.include_router(https_routes.router)
    app.include_router(account_routes.router)
    app.include_router(notification_routes.router)
    app.include_router(log_routes.router)
    app.include_router(syslog_routes.router)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    return app
