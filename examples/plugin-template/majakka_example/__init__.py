"""Example plugin: a notifier that logs events and exposes one API route."""

from __future__ import annotations

from fastapi import APIRouter

from majakka.core.models import Event
from majakka.core.plugins import Plugin, PluginManifest, PluginTier


class ExamplePlugin(Plugin):
    manifest = PluginManifest(
        id="example",
        name="Example plugin",
        version="0.1.0",
        description="Logs job events; demonstrates the plugin API.",
        tier=PluginTier.MODULAR,
    )

    async def setup(self) -> None:
        # Subscribing to events is optional. Implementing notify() alone is
        # enough for core to treat this plugin as a Notifier.
        self.ctx.events.subscribe("job.", self.notify)

    async def notify(self, event: Event) -> None:
        self.ctx.logger.info("example.event", type=event.type, data=event.data)

    def router(self) -> APIRouter:
        r = APIRouter()

        @r.get("/hello")  # served at /api/plugins/example/hello
        async def hello() -> dict[str, str]:
            return {"hello": "from the example plugin"}

        return r


PLUGIN = ExamplePlugin
