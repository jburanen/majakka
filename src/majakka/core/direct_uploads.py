"""Uploads from the browser straight to the server of a plugin: see plugins/uploads.py.

Core gives the browser the address and the ticket that the plugin made for one file, and tells the
plugin how it ended. Neither is ever logged or kept: what is kept, in memory, is which file it was.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from majakka.core.dashboard import ACTION_TIMEOUT, AvailableDrawer, AvailablePanel, PanelError
from majakka.core.logbook import ActivityLog
from majakka.core.plugin_options import PluginOptions
from majakka.core.plugins import (
    ActionResult,
    DirectUpload,
    Plugin,
    UploadProblem,
    UploadTicket,
)
from majakka.core.plugins.manager import PluginManager
from majakka.core.plugins.uploads import split_address
from majakka.core.transport.certificate import fetch_certificate
from majakka.log import get_logger

log = get_logger(__name__)

MAX_AGE = 24 * 3600  # seconds that an upload can take
MAX_OPEN = 20  # of one user: after that, the oldest is forgotten
MIN_SECRET = 8  # characters: a shorter one is in a ticket by chance
_HEADER = re.compile(r"[!-~]([ -~]{0,7998}[!-~])?", re.ASCII)

type Where = AvailablePanel | AvailableDrawer


class UploadRefused(Exception):
    """With a message for the user."""


@dataclass(frozen=True, slots=True)
class _Open:
    owner: str  # Principal.key
    where: str  # the key of the panel or drawer
    upload: DirectUpload
    began: float


class DirectUploads:
    def __init__(
        self, plugins: PluginManager, options: PluginOptions, activity: ActivityLog
    ) -> None:
        self._plugins = plugins
        self._options = options
        self._activity = activity
        self._open: dict[str, _Open] = {}  # oldest first

    def origins(self, may_use: Callable[[str], bool]) -> list[str]:
        """Where pages may send files: what administrators saved for the plugins that are enabled,
        of those that the user may use."""
        found = {self._options.browser_origin(i) for i in self._plugins.plugins if may_use(i)}
        return sorted(found - {""})

    def _plugin(self, plugin_id: str) -> Plugin:
        loaded = self._plugins.plugins.get(plugin_id)
        if loaded is None:
            raise UploadRefused("The plugin is not enabled any more.")
        return loaded.instance

    def _origin(self, plugin_id: str) -> str:
        """Raises UploadRefused if there is none."""
        found = self._options.browser_origin(plugin_id)
        if not found:
            field = self._options.browser_field(plugin_id)
            name = self._plugin(plugin_id).manifest.long_name
            what = f"“{field.label}”" if field else "an address for browsers"
            raise UploadRefused(
                f"An administrator first has to enter {what} in the settings of {name}."
            )
        return found

    async def start(
        self,
        owner: str,
        where: Where,
        action: str,
        params: dict[str, str],
        name: str,
        size: int,
        page: str = "",
    ) -> tuple[str, UploadTicket]:
        """The id of the upload, and where the file goes. The caller checked that the user may use
        the panel or drawer, and that it has the action. ``page``: the origin of the page that asks,
        as the browser says. Raises UploadRefused."""
        plugin = self._plugin(where.source)
        # What cannot work is refused before the plugin makes a ticket.
        origin = self._origin(where.source)
        if page == origin:  # the browser would send its cookies along
            raise UploadRefused(
                f"{origin} is the address of Majakka itself. An administrator has to enter that of "
                f"the server in the settings of {plugin.manifest.long_name}."
            )
        if page.startswith("https://") and not origin.startswith("https://"):
            raise UploadRefused(
                f"You opened Majakka over HTTPS, and browsers then send nothing to {origin}, which "
                "is HTTP. The server needs HTTPS, and its https address in the settings of "
                f"{plugin.manifest.long_name}."
            )
        upload = DirectUpload(
            id=secrets.token_urlsafe(16),
            place=where.spec.id,
            action=action,
            params=params,
            name=name,
            size=size,
        )
        try:
            ticket = await self._call(where, lambda: plugin.upload_ticket(upload), UploadTicket)
            self._check(where.source, ticket)
        except PanelError as exc:
            log.error("upload.no_ticket", place=where.key, error=str(exc))
            raise UploadRefused(f"The plugin could not prepare the upload: {exc}.") from None
        self._forget_old(owner)
        self._open[upload.id] = _Open(owner, where.key, upload, time.monotonic())
        return upload.id, UploadTicket(ticket.address, ticket.ticket)

    def _check(self, plugin_id: str, given: UploadTicket) -> None:
        """Raises PanelError, which never repeats what the plugin gave."""
        allowed = self._origin(plugin_id)  # again: it can have changed meanwhile
        try:
            origin, rest = split_address(given.address)
        except (TypeError, ValueError):
            raise PanelError("its ticket has an address that is not valid") from None
        if origin != allowed or not rest:
            raise PanelError("its ticket is for another address than the one in its settings")
        if not isinstance(given.ticket, str) or not _HEADER.fullmatch(given.ticket):
            raise PanelError("its ticket cannot be sent in a header")
        for name in self._options.secrets_set(plugin_id):
            secret = self._options.secret(plugin_id, name)
            value = secret.reveal() if secret else ""
            if len(value) >= MIN_SECRET and (value in given.ticket or value in given.address):
                raise PanelError("its ticket has a secret of the plugin in it")

    def _forget_old(self, owner: str) -> None:
        now = time.monotonic()
        for i in [i for i, o in self._open.items() if now - o.began > MAX_AGE]:
            del self._open[i]
        for i in [i for i, o in self._open.items() if o.owner == owner][: 1 - MAX_OPEN]:
            del self._open[i]

    def _take(self, owner: str, where: Where, upload_id: str) -> DirectUpload:
        found = self._open.get(upload_id)
        if found is None or found.owner != owner or found.where != where.key:
            raise UploadRefused(
                "Majakka does not know this upload any more, such as after a restart. Check "
                "whether the file is there."
            )
        del self._open[upload_id]
        return found.upload

    async def done(self, owner: str, where: Where, upload_id: str) -> ActionResult:
        """The browser sent the file. Raises UploadRefused."""
        upload = self._take(owner, where, upload_id)
        plugin = self._plugin(where.source)
        try:
            result = await self._call(where, lambda: plugin.upload_done(upload), ActionResult)
            if result.ask:
                raise PanelError("it asked a question after the upload")
        except (PanelError, UploadRefused) as exc:
            log.error("upload.not_checked", place=where.key, error=type(exc).__name__)
            await self._record(plugin, where, upload, success=False)
            raise UploadRefused(
                f"The file was sent, but the plugin could not check it: {exc}"
            ) from None
        if not result.job_id:  # the job has its own entries
            await self._record(plugin, where, upload, success=result.ok)
        return result

    async def failed(
        self, owner: str, where: Where, upload_id: str, problem: UploadProblem, status: int = 0
    ) -> None:
        """Raises UploadRefused."""
        upload = self._take(owner, where, upload_id)
        plugin = self._plugin(where.source)
        try:
            await self._call(where, lambda: plugin.upload_failed(upload, problem), type(None))
        except (PanelError, UploadRefused) as exc:  # the user is told why the upload failed
            log.error("upload.not_cleaned_up", place=where.key, error=type(exc).__name__)
        more = {"status": status} if status else {}
        await self._record(plugin, where, upload, success=False, problem=problem.value, **more)

    async def _record(
        self, plugin: Plugin, where: Where, upload: DirectUpload, *, success: bool, **more: Any
    ) -> None:
        # As for other buttons, values stay out of the log: also the name of the file.
        detail = {"panel": where.spec.title, "files": 1, "size": upload.size, **more}
        if upload.params:
            detail["params"] = sorted(upload.params)
        label = plugin.manifest.log_name(upload.action)
        await self._activity.record(label, success=success, detail=detail)

    @staticmethod
    async def _call[T](where: Where, call: Callable[[], Awaitable[Any]], expected: type[T]) -> T:
        """Raises UploadRefused with what the plugin or ctx.transports tells the user, or
        PanelError. Unlike for other calls, the text of any other exception is neither shown nor
        logged: it could have the ticket in it."""
        try:
            async with asyncio.timeout(ACTION_TIMEOUT):
                result = await call()
        except TimeoutError:
            raise PanelError("it took too long") from None
        except Exception as exc:  # noqa: BLE001 - a broken plugin is its own problem
            told = isinstance(exc, ValueError | ConnectionError)
            if told and not isinstance(exc, ValidationError | UnicodeError):
                raise UploadRefused(str(exc)[:1000]) from None
            at = exc.__traceback__
            while at and at.tb_next:
                at = at.tb_next
            line = f"{at.tb_frame.f_code.co_filename}:{at.tb_lineno}" if at else ""
            log.error("upload.plugin_failed", place=where.key, error=type(exc).__name__, at=line)
            raise PanelError(type(exc).__name__) from None
        if not isinstance(result, expected):
            raise PanelError(f"it returned {type(result).__name__}, not {expected.__name__}")
        return result

    # ------------------------------------------------------------------ what went wrong
    async def find_out(self, plugin_id: str, reached: bool) -> tuple[UploadProblem, str]:
        """Browsers only say that a request failed, not why. ``reached``: whether the browser could
        reach the server at all after that. If not, Majakka looks itself. Returns the problem and
        what to tell the user."""
        origin = self._options.browser_origin(plugin_id)
        if reached or not origin:
            return UploadProblem.REFUSED, (
                "The server ended the upload, or it does not accept files from the address at "
                "which you opened Majakka. Its own log may say why."
            )
        at = urlsplit(origin)
        if at.scheme == "https":
            try:
                shown = await fetch_certificate(at.hostname or "", at.port or 443)
            except ConnectionError:
                pass
            else:
                if not shown.trusted:
                    return UploadProblem.CERTIFICATE, (
                        f"Your browser could not open {origin}, most likely because it does not "
                        "trust its certificate. Open that address in a new tab to see why. The "
                        "server needs a certificate that your browser trusts, for this name."
                    )
        return UploadProblem.UNREACHABLE, (
            f"Your browser could not reach {origin}, or lost the connection. Check that the server "
            "is running, and that your computer can open that address."
        )


def explain(problem: UploadProblem, status: int = 0) -> str:
    """What to tell the user about what the browser does know."""
    match problem:
        case UploadProblem.OUTDATED:
            return (
                "Your browser blocked the upload. The address of the server was probably changed "
                "after you opened this page: reload the page and try again."
            )
        case UploadProblem.UNREADABLE:
            return "The file was changed, moved or deleted after you chose it. Choose it again."
        case UploadProblem.REFUSED if status:
            why = _STATUS.get(status, "it gave no reason")
            return f"The server refused the file: {why} ({status})."
    return "The upload failed."


_STATUS = {
    401: "the ticket for it is not valid, or has expired. Try again",
    403: "the ticket for it is not valid, or has expired. Try again",
    404: "there is nothing at the address that the plugin gave",
    405: "it does not take uploads at the address that the plugin gave",
    409: "it already has this file, or is working on it",
    411: "it needs to know the size first",
    413: "the file is too large for it, or for a proxy in front of it",
    415: "it does not take this kind of file",
    429: "it is too busy. Try again later",
    500: "something went wrong there. Its own log may say what",
    502: "the proxy in front of it gets no answer from it",
    503: "it is not available now. Try again later",
    504: "the proxy in front of it gets no answer from it in time",
    507: "it has not enough space left",
}
