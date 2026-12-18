"""ASGI application factory: ``uvicorn majakka.main:create_app --factory``."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from majakka import __version__
from majakka.api.routes import router as api_router
from majakka.config import Settings, get_settings
from majakka.core.runtime import Runtime
from majakka.log import configure_logging

WEB_DIR = Path(__file__).parent / "web"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.env != "development")
    runtime = Runtime.build(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await runtime.start()
        for loaded in runtime.plugins.plugins.values():
            plugin_router = loaded.instance.router()
            if plugin_router is not None:
                app.include_router(plugin_router, prefix=f"/api/plugins/{loaded.id}")
        yield
        await runtime.stop()

    app = FastAPI(title="Majakka", version=__version__, lifespan=lifespan)
    app.state.runtime = runtime
    app.include_router(api_router)

    templates = Jinja2Templates(directory=WEB_DIR / "templates")
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request, "index.html", {"version": __version__, "runtime": runtime}
        )

    return app
