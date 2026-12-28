"""Email: delivers Majakka's notifications through an SMTP server.

Core decides who gets which notification (Settings > Notifications, and each user's own
settings); this plugin only sends them. It opens no connection itself: core's SMTP transport
does, and checks the server's certificate.
"""

from __future__ import annotations

from collections.abc import Sequence
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Any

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

SECURITY = {
    "starttls": "STARTTLS, usually port 587",
    "tls": "TLS, usually port 465",
    "none": "None, for a relay on the local network, usually port 25",
}
PORTS = {"starttls": 587, "tls": 465, "none": 25}
SERVER, SENDER = "Mail server", "Sender"
# An envelope with a line across it.
_ICON = '<path d="M3 6h18v12H3zM3 7l9 6 9-6"/>'
_PREFIX = {Urgency.WARNING: "Warning: ", Urgency.CRITICAL: "Critical: "}


class SmtpPlugin(Plugin):
    manifest = PluginManifest(
        id="smtp",
        short_name="email",
        long_name="Email (SMTP)",
        icon=_ICON,
        version="0.1.3",
        author="Majakka contributors",
        capabilities=[Capability.MAJAKKA_NOTIFIER],
        homepage="https://datatracker.ietf.org/doc/html/rfc5321",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/smtp",
        description="Send Majakka's notifications by email, through your SMTP server.",
        tier=PluginTier.CORE,
        api_version="9.0",
        notifier=NotifierSpec(label="Email", address=AddressKind.EMAIL),
        settings=[
            InputField(
                name="server",
                category="Email",
                group=SERVER,
                label="Server",
                max_length=253,
                placeholder="mail.example.lan",
                help="The name or address of the SMTP server that sends Majakka's mail.",
            ),
            InputField(
                name="security",
                category="Email",
                group=SERVER,
                label="Encryption",
                type=FieldType.SELECT,
                choices=SECURITY,
                default="starttls",
                help="A password is only ever sent encrypted.",
            ),
            InputField(
                name="port",
                category="Email",
                group=SERVER,
                label="Port",
                type=FieldType.NUMBER,
                min=1,
                max=65535,
                presets={"587": 587, "465": 465, "25": 25},
                help="Empty: the usual port for the encryption.",
            ),
            InputField(
                name="username",
                category="Email",
                group=SERVER,
                label="Username",
                max_length=254,
                help="Empty if the server takes mail from Majakka without a login.",
            ),
            InputField(
                name="password",
                category="Email",
                group=SERVER,
                label="Password",
                type=FieldType.SECRET,
                max_length=1000,
            ),
            InputField(
                name="certificate",
                category="Email",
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
            InputField(
                name="sender",
                category="Email",
                group=SENDER,
                label="From address",
                max_length=254,
                placeholder="majakka@example.lan",
                help="The address that notifications come from. The server must allow it.",
            ),
            InputField(
                name="sender_name",
                category="Email",
                group=SENDER,
                label="From name",
                max_length=80,
                default="Majakka",
            ),
        ],
        group_help={
            SERVER: "Who gets which notification is set in the Notifications settings, and by "
            "each user in their own settings.",
        },
    )

    def _settings(self) -> dict[str, Any]:
        values = self.ctx.settings()
        server = str(values.get("server") or "").strip()
        sender = str(values.get("sender") or "").strip()
        if not server or not sender:
            raise ValueError(
                "Email is not set up yet: enter the mail server and the From address in the "
                "settings of the Email (SMTP) plugin."
            )
        security = str(values.get("security") or "starttls")
        port = values.get("port")
        secret = self.ctx.secret("password")
        return {
            "host": server,
            "port": int(port) if port else PORTS.get(security, 587),
            "security": security,
            "username": str(values.get("username") or "").strip(),
            "password": secret.reveal() if secret else "",
            "certificate": pem(str(values.get("certificate") or "")),
            "sender": sender,
            "sender_name": str(values.get("sender_name") or "Majakka"),
        }

    async def certificate_source(self, field: str, values: dict[str, Any]) -> CertificateSource:
        security = str(values.get("security") or "starttls")
        host = str(values.get("server") or "").strip()
        if not host:
            raise ValueError("Enter the mail server first.")
        if security == "none":
            raise ValueError("Without encryption, the mail server shows no certificate.")
        port = int(values.get("port") or PORTS[security])
        return CertificateSource(host, port, starttls=security == "starttls")

    async def deliver(self, notification: Notification, to: Sequence[str]) -> None:
        settings = self._settings()
        sender = settings.pop("sender")
        message = compose(notification, sender, settings.pop("sender_name"))
        try:
            await self.ctx.transports.send_mail(message, list(to), **settings)
        except CertificateError as exc:
            if settings["certificate"]:
                raise CertificateError(
                    f"{settings['host']} does not have the trusted certificate of the Email "
                    "(SMTP) settings: it may have a new one. Fetch it again there."
                ) from exc
            raise CertificateError(
                f"{exc} If it is self-signed, paste it under Trusted certificate in the settings "
                "of Email (SMTP)."
            ) from exc


def compose(notification: Notification, sender: str, sender_name: str) -> EmailMessage:
    """The email for a notification. Recipients are only in the envelope: none of them sees
    who else gets it."""
    message = EmailMessage()
    message["Subject"] = f"{_PREFIX.get(notification.urgency, '')}{notification.title}"
    message["From"] = formataddr((sender_name, sender))
    message["To"] = "undisclosed-recipients:;"
    message["Date"] = formatdate(notification.occurred_at.timestamp(), localtime=False)
    message["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2] or None)
    message["Auto-Submitted"] = "auto-generated"  # so that nobody answers it automatically
    message["X-Majakka-Event"] = notification.event_type
    lines = [notification.title, ""]
    if notification.body:
        lines += [notification.body, ""]
    if notification.link:
        lines += [notification.link, ""]
    lines += [
        "-- ",
        "Sent by Majakka, by a notification rule or because you chose it in your user settings.",
    ]
    message.set_content("\n".join(lines))
    return message


PLUGIN = SmtpPlugin
