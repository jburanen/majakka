"""Uploads that go from the browser straight to the plugin's own server, and not through Majakka.

Part of the public plugin API, since 9.18. For files that are too large for Majakka, which takes a
request of up to 210 MB and hands plugins whole files in memory. A FILES field with ``direct`` asks
for it. The browser sends each file as the body of a PUT, with the ticket of the plugin in the
Authorization header and without cookies. It only does so to the origin that an administrator saved
in the setting with ``browser_address``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

# Goes into the Content-Security-Policy of pages: nothing but letters, digits, hyphens and dots in
# the name, so that it can never say more than one origin. That leaves out IPv6 addresses, which
# such a policy cannot have.
_ADDRESS = re.compile(
    r"(?P<scheme>https?)://"
    r"(?P<host>[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*)"
    r"(:(?P<port>[0-9]{1,5}))?",
    re.IGNORECASE | re.ASCII,
)
_REST = re.compile(r"/[!-\[\]-~]*", re.ASCII)  # printable, without spaces and backslashes
_USUAL = {"http": 80, "https": 443}


@dataclass(frozen=True, slots=True)
class DirectUpload:
    """One file that a user wants to send. Everything but ``id`` comes from the browser: check
    it."""

    id: str  # the same in upload_ticket() and in upload_done() or upload_failed()
    place: str  # the id of the panel or drawer with the field
    action: str  # of the button that was pressed, one that the panel or drawer declared
    # As panel_action() or drawer_action() gets them: what else is in the form.
    params: dict[str, str] = field(repr=False)
    name: str  # of the file
    size: int  # in bytes


@dataclass(frozen=True, slots=True)
class UploadTicket:
    """Where the browser sends the file, and with what. Majakka never logs either."""

    # The whole address, such as "https://files.example.lan/upload/1". Its origin is the one in the
    # setting with ``browser_address``, or else the upload is refused.
    address: str = field(repr=False)
    # The value of the Authorization header, such as "Bearer ...". For this file only and for one
    # use, and never the plugin's own API token: every user with the button can read it.
    ticket: str = field(repr=False)


class UploadProblem(StrEnum):
    """Why a file did not arrive, as far as the browser can tell."""

    CANCELLED = "cancelled"  # by the user, or the page was closed
    REFUSED = "refused"  # the server answered with an error, or does not let pages of Majakka in
    UNREACHABLE = "unreachable"
    CERTIFICATE = "certificate"  # not trusted
    OUTDATED = "outdated"  # the page is older than the address in the settings
    UNREADABLE = "unreadable"  # the file on the user's computer changed or is gone


def split_address(text: str) -> tuple[str, str]:
    """The origin of a web address, in the one way that browsers write it, and what follows it.
    Raises ValueError with a message for the user."""
    found = _ADDRESS.match(text)
    rest = text[found.end() :] if found else ""
    if found is None or (rest and not _REST.fullmatch(rest)):
        raise ValueError("enter an address such as https://files.example.lan:8443")
    scheme, host = found["scheme"].lower(), found["host"].lower()
    port = int(found["port"] or _USUAL[scheme])
    if not 1 <= port <= 65535:
        raise ValueError("enter a port from 1 to 65535")
    return f"{scheme}://{host}" + (f":{port}" if port != _USUAL[scheme] else ""), rest


def browser_origin(text: str) -> str:
    """The value of a setting with ``browser_address``: only an origin. Raises ValueError."""
    origin, rest = split_address(text.strip())
    if rest not in ("", "/"):
        raise ValueError(f"leave out what follows {origin}")
    return origin
