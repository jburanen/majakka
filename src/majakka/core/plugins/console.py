"""Consoles: the screen or the terminal of something on a host, live in the browser.

Part of the public plugin API, since 9.14. The plugin connects to the host with its own login, and
core passes what goes over that connection on to a page of its own, for operators and
administrators. So users need no login on the host, and their browser does not have to reach it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping
from typing import ClassVar, Literal
from urllib.parse import urlencode


class Console(ABC):
    """An open connection to one. Plugin.open_console() makes it, and closes it afterwards. All
    methods raise ConnectionError if it is lost."""

    # "screen": the bytes are VNC (RFB). "terminal": they are what a terminal shows, and what the
    # user types, in UTF-8.
    kind: ClassVar[Literal["screen", "terminal"]]
    name: str = ""  # what it is of, such as "web-01 (101)": for the title, and the activity log
    # Of a screen: what VNC asks for. The browser gets it, so it has to be for this one connection.
    password: str = ""

    @abstractmethod
    async def send(self, data: bytes) -> None:
        """What the browser sent, such as the keys that the user pressed."""

    @abstractmethod
    def output(self) -> AsyncIterator[bytes]:
        """What goes to the browser, until the console ends. Core reads it once."""

    async def resize(self, columns: int, rows: int) -> None:  # noqa: B027 - screens need none
        """The terminal in the browser has this size now."""


def console_href(plugin_id: str, params: Mapping[str, str]) -> str:
    """The address of a console. ``params`` is what Plugin.open_console() gets. For the buttons of
    a panel, use Button.console."""
    return f"/consoles/{plugin_id}?{urlencode(params)}"
