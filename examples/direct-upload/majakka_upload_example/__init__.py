"""Example plugin: files that go from the browser straight to a server, and not through Majakka."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Button,
    Capability,
    DirectUpload,
    FieldType,
    Form,
    InputField,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    UploadProblem,
    UploadTicket,
)

MAX_SIZE = 50 * 1024**3


class UploadExamplePlugin(Plugin):
    manifest = PluginManifest(
        id="upload_example",
        short_name="upload-example",
        long_name="Upload example",
        icon='<path d="M12 16V5M7 9l5-5 5 5M5 20h14"/>',
        version="0.1.0",
        api_version="9.18",
        capabilities=[Capability.STORAGE],
        author="Your name",
        homepage="https://github.com/jburanen/majakka",
        source_url="https://github.com/jburanen/majakka/tree/main/examples/direct-upload",
        description="Sends large files from the browser straight to a server.",
        tier=PluginTier.MODULAR,
        settings=[
            InputField(
                name="server",
                label="Address for Majakka",
                help="Where Majakka itself reaches the server, such as http://files:8090.",
                required=True,
            ),
            InputField(
                name="browser",
                label="Address for browsers",
                help="Where the browsers of users reach it. Pages of Majakka may send files there.",
                placeholder="https://files.example.lan",
                browser_address=True,
            ),
            InputField(name="token", label="API token", type=FieldType.SECRET),
        ],
        actions=[ActionSpec(short_name="upload", name="Upload files")],
        sidebar=True,
        panels=[PanelSpec(id="files", title="Files", actions=["upload"])],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self.sent: dict[str, str] = {}  # DirectUpload.id -> the id on the server

    async def _ask(self, method: str, path: str, json: dict[str, Any] | None = None) -> Any:
        """The answer of the server. Raises ValueError with a message for the user."""
        token = self.ctx.secret("token")
        at = urlsplit(str(self.ctx.settings().get("server", "")))
        if token is None or at.scheme not in ("http", "https"):
            raise ValueError("Enter the address of the server and its token in the settings.")
        tls = at.scheme == "https"
        async with self.ctx.transports.open_server_api(
            at.hostname or "",
            port=at.port or (443 if tls else 80),
            headers={"Authorization": f"Bearer {token.reveal()}"},
            tls=tls,
        ) as api:
            r = await api.request(method, path, json=json)
        if not r.ok:
            raise ValueError(f"The server answered {r.status}.")
        return r.json() if r.text else None

    async def panel(self, panel_id: str) -> PanelContent:
        files = InputField(name="files", label="Files", type=FieldType.FILES, direct=True)
        button = Button(action="upload", label="Upload", primary=True)
        return PanelContent(blocks=[Form(fields=[files], button=button)])

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        return ActionResult(ok=False, message="Choose a file first.")

    async def upload_ticket(self, upload: DirectUpload) -> UploadTicket:
        if upload.size > MAX_SIZE:
            raise ValueError("Files can be up to 50 GiB.")
        # The token stays here. The browser gets what the server made for this one file.
        made = await self._ask("POST", "/tickets", {"name": upload.name, "size": upload.size})
        self.sent[upload.id] = made["id"]
        return UploadTicket(
            address=f"{self.ctx.settings()['browser']}/upload/{made['id']}",
            ticket=f"Ticket {made['ticket']}",
        )

    async def upload_done(self, upload: DirectUpload) -> ActionResult:
        found = await self._ask("GET", f"/files/{self.sent.pop(upload.id)}")
        if not found["complete"]:  # the browser only says so
            return ActionResult(ok=False, message=f"{upload.name} did not arrive.")
        return ActionResult(message=f"Uploaded {upload.name}.")

    async def upload_failed(self, upload: DirectUpload, problem: UploadProblem) -> None:
        await self._ask("DELETE", f"/files/{self.sent.pop(upload.id)}")


PLUGIN = UploadExamplePlugin
