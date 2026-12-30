"""Example plugin: a notifier with one API route and a dashboard panel."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from majakka.core.models import Event, Host, ToastLevel
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    Buttons,
    Capability,
    Chart,
    Diagram,
    Edge,
    InputField,
    Node,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    Series,
    Stat,
    Stats,
    Table,
    Text,
)


class ExamplePlugin(Plugin):
    manifest = PluginManifest(
        id="example",
        short_name="example",  # in the logs, as "example.clear"
        long_name="Example plugin",
        # Required: SVG shapes on a 24x24 grid, drawn as outlines in the text colour.
        icon='<path d="M12 4l2.4 5 5.6.8-4 3.9.9 5.5-4.9-2.6-4.9 2.6.9-5.5-4-3.9 5.6-.8z"/>',
        version="0.5.1",
        api_version="9.10",  # what it was written for: raise it when you use something newer
        # Required: what it is for, from the list in docs/plugins.md.
        capabilities=[Capability.NETWORKING],
        author="Your name",  # required, for the Plugins page
        # Required: the website, repository or documentation of what the plugin works with.
        homepage="https://github.com/jburanen/majakka",
        source_url="https://github.com/jburanen/majakka/tree/main/examples/plugin-template",
        description="Logs job events; demonstrates the plugin API.",
        tier=PluginTier.MODULAR,
        # Everything this plugin can do. Those with workflow=True can be used in workflows.
        actions=[
            ActionSpec(short_name="clear", name="Clear the events"),
            ActionSpec(
                short_name="greet",
                name="Say hello",
                description="Shows a message in the web UI.",
                workflow=True,
                inputs=[InputField(name="who", label="Who to greet", required=True)],
            ),
        ],
        sidebar=True,  # a page with the panels below
        # Leave out `panels` if your plugin has nothing for the dashboard.
        panels=[
            PanelSpec(
                id="events",
                title="Example: job events",
                description="Shows every kind of panel content.",
                min_width=360,  # pixels
                width=6,  # columns out of 12, when first added
                height=8,  # rows
                refresh_seconds=30,
                actions=["clear"],
            )
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self.seen: list[Event] = []

    async def setup(self) -> None:
        # Subscribing to events is optional. Implementing notify() alone is
        # enough for core to treat this plugin as a Notifier.
        self.ctx.events.subscribe("job.", self.notify)

    async def notify(self, event: Event) -> None:
        self.seen = [*self.seen, event][-50:]
        if event.type == "job.failed":
            # persistent: stays until dismissed. Leave it out for one that fades.
            self.ctx.toast("A job failed.", level=ToastLevel.ERROR, persistent=True)
        self.ctx.logger.info("example.event", type=event.type, data=event.data)

    async def panel(self, panel_id: str) -> PanelContent:
        kinds = sorted({e.type for e in self.seen}) or ["none yet"]
        counts = [float(sum(e.type == k for e in self.seen)) for k in kinds]
        return PanelContent(
            blocks=[
                Text(text="Return data, and Majakka draws it in the user's theme."),
                Stats(items=[Stat(label="Events", value=len(self.seen), note="since start")]),
                Chart(
                    kind="bar",
                    title="Events by type",
                    labels=kinds,
                    series=[Series(name="Events", values=counts)],
                ),
                Diagram(
                    title="Where they come from",
                    nodes=[
                        Node(id="jobs", label="Job engine"),
                        Node(id="bus", label="Event bus"),
                        Node(id="me", label="This plugin"),
                    ],
                    edges=[Edge(source="jobs", target="bus"), Edge(source="bus", target="me")],
                ),
                Table(
                    columns=["Event", "When"],
                    hidden=[],  # titles of columns that users have to turn on
                    rows=[[e.type, e.occurred_at] for e in reversed(self.seen[-5:])],
                    empty="No events yet.",
                ),
                Buttons(
                    items=[Button(action="clear", label="Clear", confirm="Clear these events?")]
                ),
            ]
        )

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        self.seen.clear()
        return ActionResult(message="Cleared.")

    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        # Only "greet" has workflow=True. host is None: it does not use hosts.
        self.ctx.toast(f"Hello, {inputs['who']}!")
        return ActionResult(message="Greeted.")

    def router(self) -> APIRouter:
        r = APIRouter()

        @r.get("/hello")  # served at /api/plugins/example/hello
        async def hello() -> dict[str, str]:
            return {"hello": "from the example plugin"}

        return r


PLUGIN = ExamplePlugin
