"""Consoles: the screen or the terminal of something on a host, live in the browser.

Part of the public plugin API, since 9.14. The plugin connects to the host with its own login, and
core passes what goes over that connection on to a page of its own, for operators and
administrators. So users need no login on the host, and their browser does not have to reach it.

Or, since 9.15, the web interface of the host shows the console itself, to the user's own account
there: NativeConsole.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import ClassVar, Literal
from urllib.parse import urlencode, urlsplit


class Console(ABC):
    """An open connection to one. Plugin.open_console() makes it, and closes it afterwards. All
    methods raise ConnectionError if it is lost."""

    # "screen": the bytes are VNC (RFB). "terminal": they are what a terminal shows, and what the
    # user types, in UTF-8.
    kind: ClassVar[Literal["screen", "terminal"]]
    name: str = ""  # what it is of, such as "web-01 (101)": for the title, and the activity log
    # Of a screen: what VNC asks for. The browser gets it, so it has to be for this one connection.
    password: str = ""
    # Of a screen: whether the system shares its clipboard over VNC. Without it, users can only
    # have a text typed for them. Since plugin API 9.16.
    clipboard: bool = False

    @abstractmethod
    async def send(self, data: bytes) -> None:
        """What the browser sent, such as the keys that the user pressed."""

    @abstractmethod
    def output(self) -> AsyncIterator[bytes]:
        """What goes to the browser, until the console ends. Core reads it once."""

    async def resize(self, columns: int, rows: int) -> None:  # noqa: B027 - screens need none
        """The terminal in the browser has this size now."""


@dataclass(frozen=True, kw_only=True)
class NativeConsole:
    """A console that the web interface of the host itself shows, to the account that the user has
    there. Plugin.native_console() returns it. Since plugin API 9.15."""

    name: str  # what it is of, for people and for the activity log
    url: str  # its address, as the browser reaches it
    # How many seconds a sign-in there is good for. Core has the user sign in first, at the address
    # from Plugin.console_sign_in(), if the last time is longer ago. 0: it needs no sign-in.
    sign_in_lasts: int = 0

    def __post_init__(self) -> None:
        check_web_address(self.url)


def check_web_address(url: str) -> str:
    """Raises ValueError for what a browser should not be sent to."""
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname or not url.isprintable():
        raise ValueError("That is not the address of a web page.")
    return url


def console_href(plugin_id: str, params: Mapping[str, str]) -> str:
    """The address of a console. ``params`` is what Plugin.open_console() gets. For the buttons of
    a panel, use Button.console."""
    return f"/consoles/{plugin_id}?{urlencode(params)}"
