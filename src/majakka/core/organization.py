"""Settings of the organization that runs Majakka, on Settings > Organization: its logo, shown in
the sidebar below the user, and which email domains notifications may go to. The default look
for all users is on the same page, but kept by SystemSettings."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from majakka.core.db import Database
from majakka.core.logbook import AuditLog
from majakka.core.my_icons import check_svg
from majakka.core.profiles import check_avatar

LOGO_KEY = "org_logo"  # {"type": media type, "data": base64}
MAIL_KEY = "mail_domains"  # {"mode": MailDomains, "domains": [...]}
MAX_LOGO = 512_000  # bytes
MAX_DOMAINS = 50
_DOMAIN = re.compile(r"(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


class MailDomains(StrEnum):
    """Where email notifications may go."""

    ANY = "any"
    SERVED = "served"  # the domain of Majakka's own address, and those below it
    SPECIFIED = "specified"


MAIL_LABELS = {
    MailDomains.ANY: "Any",
    MailDomains.SERVED: "Served domain",
    MailDomains.SPECIFIED: "Specified",
}


@dataclass(frozen=True)
class Logo:
    data: bytes
    media_type: str

    @property
    def version(self) -> str:
        return hashlib.sha256(self.data).hexdigest()[:10]


def check_logo(data: bytes) -> str:
    """The media type of the logo. Raises ValueError with a message for the user. An SVG is
    taken if it is safe, as for icons."""
    if len(data) > MAX_LOGO:
        raise ValueError(f"A logo has up to {MAX_LOGO // 1000} kB.")
    head = data[:200].lstrip().lower()
    if head.startswith((b"<svg", b"<?xml")):
        try:
            check_svg(data.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise ValueError("That SVG is not UTF-8 text.") from exc
        return "image/svg+xml"
    try:
        return check_avatar(data)
    except ValueError as exc:
        raise ValueError("Upload an SVG, PNG, JPEG, GIF or WebP logo.") from exc


def check_domains(text: str) -> list[str]:
    """The domains of a comma-separated list, in lower case, each once. Raises ValueError."""
    found: list[str] = []
    for part in re.split(r"[,\s]+", text.strip().lower()):
        domain = part.strip().removeprefix("@").rstrip(".")
        if not domain:
            continue
        if not _DOMAIN.fullmatch(domain):
            raise ValueError(f"{part} is not a domain, such as example.lan.")
        if domain not in found:
            found.append(domain)
    if not found:
        raise ValueError("Enter at least one email domain, such as example.lan.")
    if len(found) > MAX_DOMAINS:
        raise ValueError(f"Enter up to {MAX_DOMAINS} domains.")
    return found


def _within(domain: str, allowed: str) -> bool:
    return domain == allowed or domain.endswith(f".{allowed}")


class Organization:
    def __init__(self, db: Database, audit: AuditLog, address: Callable[[], str]) -> None:
        self._db = db
        self._audit = audit
        self._address = address  # where browsers reach Majakka, see AuthService.base_url
        self.logo: Logo | None = None
        self.mail_mode = MailDomains.ANY
        self.mail_domains: list[str] = []

    async def load(self) -> None:
        saved = await self._db.get_setting(LOGO_KEY)
        if isinstance(saved, dict) and saved.get("data"):
            self.logo = Logo(base64.b64decode(saved["data"]), str(saved.get("type", "")))
        mail = await self._db.get_setting(MAIL_KEY)
        if isinstance(mail, dict):
            try:
                self.mail_mode = MailDomains(mail.get("mode", MailDomains.ANY))
            except ValueError:
                self.mail_mode = MailDomains.ANY
            self.mail_domains = [str(d) for d in mail.get("domains", [])]

    @property
    def served_domain(self) -> str:
        """The domain of Majakka's own address: example.lan for majakka.example.lan, without
        its first part if it has three or more. "" for an IP address or a name without a dot."""
        host = (urlsplit(self._address()).hostname or "").lower().rstrip(".")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            return ""
        parts = host.split(".")
        if len(parts) < 2:
            return ""
        return ".".join(parts[1:]) if len(parts) > 2 else host

    def allowed_text(self) -> str:
        """Where notifications may go, for people: "" for any address."""
        if self.mail_mode is MailDomains.SERVED:
            return f"{self.served_domain}, or at a domain below it"
        if self.mail_mode is MailDomains.SPECIFIED:
            return " or ".join(self.mail_domains) + ", or at a domain below"
        return ""

    def email_allowed(self, email: str) -> bool:
        """Whether notifications may go to this address: at the domain of Majakka's address
        (Served domain) or at one of those listed (Specified), or at a domain below it."""
        domain = email.rpartition("@")[2].strip().lower().rstrip(".")
        if not domain:
            return False
        if self.mail_mode is MailDomains.SERVED:
            served = self.served_domain
            return bool(served) and _within(domain, served)
        if self.mail_mode is MailDomains.SPECIFIED:
            return any(_within(domain, allowed) for allowed in self.mail_domains)
        return True

    async def save_mail(self, mode: str, domains: str, actor: str) -> None:
        """Raises ValueError with a message for the user. The list is kept when another choice
        is made, for when Specified is chosen again."""
        try:
            chosen = MailDomains(mode)
        except ValueError as exc:
            raise ValueError("Choose where email notifications may go.") from exc
        listed = check_domains(domains) if chosen is MailDomains.SPECIFIED else self.mail_domains
        before = self._describe()
        await self._db.set_setting(MAIL_KEY, {"mode": chosen.value, "domains": listed})
        self.mail_mode, self.mail_domains = chosen, listed
        after = self._describe()
        if after != before:
            await self._audit.record(
                "settings.edit", "Email notification domains", old=before, new=after, actor=actor
            )

    def _describe(self) -> str:
        if self.mail_mode is MailDomains.SPECIFIED:
            return ", ".join(self.mail_domains)
        return MAIL_LABELS[self.mail_mode]

    async def set_logo(self, data: bytes, actor: str) -> None:
        """Raises ValueError with a message for the user."""
        if not data:
            raise ValueError("Choose a logo to upload.")
        media_type = check_logo(data)
        value = {"type": media_type, "data": base64.b64encode(data).decode()}
        await self._db.set_setting(LOGO_KEY, value)
        self.logo = Logo(data, media_type)
        await self._audit.record("settings.edit", "Organization logo", new="uploaded", actor=actor)

    async def delete_logo(self, actor: str) -> None:
        if self.logo is None:
            return
        await self._db.set_setting(LOGO_KEY, None)
        self.logo = None
        await self._audit.record("settings.edit", "Organization logo", new="deleted", actor=actor)
