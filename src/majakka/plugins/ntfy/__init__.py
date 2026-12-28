"""ntfy: delivers Majakka's notifications as push messages, through ntfy.sh or a server of your own.

Core decides who gets which notification (Settings > Notifications, and each user's own
settings); this plugin only sends them, through core's HTTPS transport, which checks the
server's certificate.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from majakka.core.models import Notification, Urgency
from majakka.core.plugins import (
    AddressKind,
    Capability,
    CertificateError,
    CertificateSource,
    FieldType,
    InputField,
    NotifierSpec,
    Plugin,
    PluginManifest,
    PluginTier,
    pem,
)

DEFAULT_SERVER = "https://ntfy.sh"
SERVER = "Server"
# A speech bubble with a prompt in it.
_ICON = '<path d="M4 5h16v12H9l-5 4zM8 9l3 2-3 2M13 13h3"/>'
TOPIC = re.compile(r"[-_A-Za-z0-9]{1,64}")  # as ntfy allows
MAX_MESSAGE = 3900  # bytes: ntfy makes an attachment of a message over 4096
# As ntfy counts them: 3 is the default, 5 the most urgent.
PRIORITY = {Urgency.INFO: 3, Urgency.WARNING: 4, Urgency.CRITICAL: 5}
TAGS = {Urgency.WARNING: ["warning"], Urgency.CRITICAL: ["rotating_light"]}  # shown as emoji


class NtfyPlugin(Plugin):
    manifest = PluginManifest(
        id="ntfy",
        short_name="ntfy",
        long_name="ntfy",
        icon=_ICON,
        version="0.1.1",
        author="Majakka contributors",
        capabilities=[Capability.MAJAKKA_NOTIFIER],
        homepage="https://ntfy.sh",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/ntfy",
        description="Send Majakka's notifications as push messages, through ntfy.sh or your own "
        "ntfy server.",
        tier=PluginTier.CORE,
        api_version="9.0",
        notifier=NotifierSpec(
            label="ntfy",
            address=AddressKind.TEXT,
            address_label="Topic",
            address_help="The topic that you subscribed to in the ntfy app: letters, digits, "
            "hyphens and underscores. On a public server, anyone who knows the topic can read "
            "it: choose one that nobody can guess.",
        ),
        settings=[
            InputField(
                name="server",
                category="ntfy",
                group=SERVER,
                label="Server",
                max_length=300,
                default=DEFAULT_SERVER,
                placeholder=DEFAULT_SERVER,
                help="ntfy.sh, or the https address of your own server, such as "
                "https://ntfy.example.lan:8443.",
            ),
            InputField(
                name="token",
                category="ntfy",
                group=SERVER,
                label="Access token",
                type=FieldType.SECRET,
                max_length=200,
                placeholder="tk_...",
                help="Only for a server or topic that needs a login. It must be allowed to write "
                "to the topics.",
            ),
            InputField(
                name="certificate",
                category="ntfy",
                group=SERVER,
                label="Trusted certificate",
                lines=6,
                max_length=20_000,
                fetch_certificate=True,
                placeholder="-----BEGIN CERTIFICATE-----",
                help="Only for a server whose certificate the system does not trust, such as a "
                "self-signed one: paste it, in PEM, or fetch it from the server. Then only "
                "exactly this certificate is accepted, whatever name it has.",
            ),
        ],
        group_help={
            SERVER: "Who gets which notification is set in the Notifications settings, and by "
            "each user in their own settings.",
        },
    )

    async def certificate_source(self, field: str, values: dict[str, Any]) -> CertificateSource:
        return CertificateSource(*server_of(str(values.get("server") or DEFAULT_SERVER)))

    async def deliver(self, notification: Notification, to: Sequence[str]) -> None:
        values = self.ctx.settings()
        host, port = server_of(str(values.get("server") or DEFAULT_SERVER))
        certificate = pem(str(values.get("certificate") or ""))
        token = self.ctx.secret("token")
        headers = {"Authorization": f"Bearer {token.reveal()}"} if token else {}
        problems: list[str] = []
        try:
            async with self.ctx.transports.open_server_api(
                host, port=port, headers=headers, certificate=certificate
            ) as api:
                for topic in to:  # one that fails does not keep the others from theirs
                    if not TOPIC.fullmatch(topic):
                        problems.append(f"{topic[:80]!r} is not a topic of ntfy.")
                        continue
                    r = await api.request("POST", "/", json=compose(notification, topic))
                    if not r.ok:
                        problems.append(_problem(r.status, topic, bool(token)))
        except CertificateError as exc:
            raise CertificateError(
                f"{host} does not have the trusted certificate of the ntfy settings: it may have "
                "a new one. Fetch it again there."
                if certificate
                else f"The system does not trust the certificate of {host}. If it is self-signed, "
                "add it under Trusted certificate in the settings of ntfy."
            ) from exc
        if problems:
            raise ValueError(" ".join(problems))


def server_of(address: str) -> tuple[str, int]:
    """The name and port in the address of the server. Raises ValueError for the user."""
    address = address.strip()
    try:
        url = urlsplit(address if "://" in address else f"https://{address}")
        host, port = url.hostname, url.port
    except ValueError:
        host, port, url = None, None, urlsplit("https://")
    if url.scheme != "https":
        raise ValueError("The ntfy server needs an https address: messages are sent encrypted.")
    if not host or url.path.strip("/") or url.query or url.username is not None:
        raise ValueError(
            "The address of the ntfy server is not right: enter it without a topic, such as "
            f"{DEFAULT_SERVER}."
        )
    return host, port or 443


def compose(notification: Notification, topic: str) -> dict[str, Any]:
    """The message, as ntfy takes it in JSON."""
    text = (notification.body or notification.title).encode()
    if len(text) > MAX_MESSAGE:
        text = text[:MAX_MESSAGE] + "…".encode()
    message: dict[str, Any] = {
        "topic": topic,
        "title": notification.title,
        "message": text.decode(errors="ignore"),
        "priority": PRIORITY[notification.urgency],
    }
    if tags := TAGS.get(notification.urgency):
        message["tags"] = tags
    if notification.link:
        message["click"] = notification.link
    return message


def _problem(status: int, topic: str, token: bool) -> str:
    if status in (401, 403):
        which = "the access token may not write" if token else "it needs an access token to write"
        return f"The ntfy server refused: {which} to the topic {topic}."
    if status == 429:
        return "The ntfy server takes no more messages from Majakka for now: its limit is reached."
    return f"The ntfy server answered {status} for the topic {topic}."


PLUGIN = NtfyPlugin
