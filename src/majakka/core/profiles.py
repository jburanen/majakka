"""What each user tells about themselves on their own settings pages: the name to show, an
email address and a picture. Their login method may tell a name and an email at sign-in: those
are used until the user enters their own, and kept only while the user wants them kept.

Everything that Majakka keeps about one user, here and in the other tables that belong to them,
is listed by ``stored()`` and can be deleted by the user with ``forget()``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select

from majakka.core.auth.models import Principal
from majakka.core.db import (
    Database,
    LayoutRecord,
    PreferenceRecord,
    ProfileRecord,
    SidebarRecord,
    TableColumnsRecord,
)
from majakka.core.logbook import AuditLog

MAX_NAME = 128
MAX_EMAIL = 254
MAX_AVATAR = 512_000  # bytes. majakka.js makes pictures 256 pixels square first.
# The first bytes of each kind of picture taken. Not SVG: it can carry scripts.
_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)
# Not perfect, as no check of an address is, but it catches typing mistakes.
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s.]+")
_EMAIL = EMAIL_PATTERN
LOOK = "look"  # in PreferenceRecord.values, see system.py
NOTIFY = "notifications"  # in PreferenceRecord.values, see notifications.py
TIME_FORMAT = "time_format"  # in PreferenceRecord.values, see system.py
NUMBER_FORMAT = "number_format"  # the same

# What forget() can delete, in the order the page lists it.
PROFILE, LEARNED, AVATAR = "profile", "learned", "avatar"
LOOK_ITEM, TIMES_ITEM, NOTIFY_ITEM, PREFERENCES, LAYOUTS, SIDEBAR, TABLES = (
    "look",
    "times",
    "notifications",
    "preferences",
    "layouts",
    "sidebar",
    "tables",
)
ITEMS = (
    PROFILE,
    LEARNED,
    AVATAR,
    LOOK_ITEM,
    TIMES_ITEM,
    NOTIFY_ITEM,
    PREFERENCES,
    LAYOUTS,
    SIDEBAR,
    TABLES,
)
_OWN_KEYS = (LOOK, TIME_FORMAT, NUMBER_FORMAT, NOTIFY)  # in PreferenceRecord.values: other items


@dataclass(frozen=True)
class Profile:
    """One user's profile, as their pages show it."""

    own_name: str  # what they entered: "" to use the one from sign-in
    own_email: str
    signed_in_name: str  # what the login method told at this sign-in
    signed_in_email: str
    keep_learned: bool
    avatar_version: str  # "": no picture

    @property
    def name(self) -> str:
        return self.own_name or self.signed_in_name

    @property
    def email(self) -> str:
        return self.own_email or self.signed_in_email

    @property
    def initial(self) -> str:
        return self.name[:1].upper()


@dataclass(frozen=True)
class Stored:
    """One kind of thing kept about a user, for the list on their data page."""

    item: str  # one of ITEMS
    label: str
    detail: str  # what it holds, in a few words


def check_name(value: str) -> str:
    """The name to show, or "" to use the one from sign-in. Raises ValueError."""
    value = " ".join(value.split())
    if len(value) > MAX_NAME or not value.isprintable():
        raise ValueError(f"Enter a name of up to {MAX_NAME} characters.")
    return value


def check_email(value: str) -> str:
    """The address, or "". Raises ValueError with a message for the user."""
    value = value.strip()
    if value and (len(value) > MAX_EMAIL or not _EMAIL.fullmatch(value)):
        raise ValueError("Enter an email address such as name@example.lan, or leave it empty.")
    return value


def check_avatar(data: bytes) -> str:
    """The media type of the picture. Raises ValueError with a message for the user."""
    if not data:
        raise ValueError("Choose a picture to upload.")
    if len(data) > MAX_AVATAR:
        raise ValueError(f"A picture has up to {MAX_AVATAR // 1000} kB.")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    for signature, media_type in _SIGNATURES:
        if data.startswith(signature):
            return media_type
    raise ValueError("Upload a PNG, JPEG, GIF or WebP picture.")


def _version(rec: ProfileRecord | None) -> str:
    if rec is None or not rec.avatar_type:
        return ""
    stamp = rec.updated_at.isoformat() if rec.updated_at else ""
    return hashlib.sha256(f"{rec.owner}{stamp}".encode()).hexdigest()[:10]


class Profiles:
    def __init__(self, db: Database, audit: AuditLog) -> None:
        self._db = db
        self._audit = audit

    async def _get(self, owner: str) -> ProfileRecord | None:
        async with self._db.session() as s:
            return await s.get(ProfileRecord, owner)

    async def of(self, principal: Principal) -> Profile:
        rec = await self._get(principal.key)
        return Profile(
            own_name=rec.display_name if rec else "",
            own_email=rec.email if rec else "",
            signed_in_name=principal.display_name or principal.username,
            signed_in_email=principal.email,
            keep_learned=rec.keep_learned if rec else True,
            avatar_version=_version(rec),
        )

    async def learned(self, owner: str) -> dict[str, Any]:
        """What was kept from the last sign-in: {"display_name", "email", "at"}, or {}."""
        rec = await self._get(owner)
        return dict(rec.learned) if rec else {}

    async def learn(self, principal: Principal) -> None:
        """At sign-in: keep what the login method told, unless the user said not to."""
        told = {"display_name": principal.display_name, "email": principal.email}
        if principal.display_name == principal.username:
            told["display_name"] = ""  # Principal has the username where none was told
        told = {k: v for k, v in told.items() if v}
        async with self._db.session() as s, s.begin():
            rec = await s.get(ProfileRecord, principal.key)
            if rec is not None and not rec.keep_learned:
                return
            if not told and rec is None:
                return  # nothing to keep, and no reason to start keeping something
            learned = {**told, "at": datetime.now(UTC).isoformat(timespec="seconds")}
            if rec is None:
                s.add(ProfileRecord(owner=principal.key, learned=learned))
            elif {k: v for k, v in rec.learned.items() if k != "at"} != told:
                rec.learned = learned if told else {}

    async def save(
        self, principal: Principal, display_name: str, email: str, keep_learned: bool
    ) -> None:
        """Raises ValueError with a message for the user. Turning keep_learned off forgets
        what was kept; turning it on keeps what this sign-in told, at once."""
        display_name, email = check_name(display_name), check_email(email)
        changed: list[str] = []
        async with self._db.session() as s, s.begin():
            rec = await s.get(ProfileRecord, principal.key)
            if rec is None:
                rec = ProfileRecord(owner=principal.key, learned={}, keep_learned=True)
                s.add(rec)
            for name, label, value in (
                ("display_name", "Name", display_name),
                ("email", "Email", email),
                ("keep_learned", "Keep what sign-in tells", keep_learned),
            ):
                if getattr(rec, name) != value:
                    setattr(rec, name, value)
                    changed.append(label)
            if not keep_learned:
                rec.learned = {}
        if keep_learned:
            await self.learn(principal)
        if changed:
            # Which fields, not their values: the audit log is no place for email addresses.
            await self._audit.record("account.edit", ", ".join(changed))

    async def set_avatar(self, owner: str, data: bytes) -> None:
        """Raises ValueError with a message for the user."""
        media_type = check_avatar(data)
        async with self._db.session() as s, s.begin():
            rec = await s.get(ProfileRecord, owner)
            if rec is None:
                rec = ProfileRecord(owner=owner, learned={}, keep_learned=True)
                s.add(rec)
            rec.avatar, rec.avatar_type = data, media_type
            rec.updated_at = datetime.now(UTC)
        await self._audit.record("account.edit", "Picture")

    async def avatar(self, owner: str) -> tuple[bytes, str] | None:
        """The picture and its media type."""
        async with self._db.session() as s:
            rec = await s.get(ProfileRecord, owner)
            if rec is None or not rec.avatar_type:
                return None
            data = await s.scalar(select(ProfileRecord.avatar).where(ProfileRecord.owner == owner))
        return (data, rec.avatar_type) if data else None

    async def stored(self, owner: str) -> list[Stored]:
        """Everything kept about this user, by kind. What is not kept is not listed."""
        found: list[Stored] = []
        async with self._db.session() as s:
            rec = await s.get(ProfileRecord, owner)
            prefs = await s.get(PreferenceRecord, owner)
            sidebar = await s.get(SidebarRecord, owner)
            layouts = await s.scalar(
                select(func.count())
                .select_from(LayoutRecord)
                .where(LayoutRecord.owner == owner, LayoutRecord.page != "_dashboards")
            )
            tables = await s.scalar(
                select(func.count())
                .select_from(TableColumnsRecord)
                .where(TableColumnsRecord.owner == owner)
            )
        if rec and (rec.display_name or rec.email):
            own = [f"name {rec.display_name}" if rec.display_name else "", rec.email]
            found.append(Stored(PROFILE, "Your profile", ", ".join(v for v in own if v)))
        if rec and rec.learned:
            told = [rec.learned.get("display_name", ""), rec.learned.get("email", "")]
            when = str(rec.learned.get("at", ""))[:10]
            detail = ", ".join(v for v in told if v) + (f" (at sign-in on {when})" if when else "")
            found.append(Stored(LEARNED, "From your sign-in", detail))
        if rec and rec.avatar_type:
            found.append(Stored(AVATAR, "Your picture", rec.avatar_type.removeprefix("image/")))
        values = dict(prefs.values) if prefs else {}
        if isinstance(values.pop(LOOK, None), dict):
            found.append(Stored(LOOK_ITEM, "Your look", "dark or light, and the theme colour"))
        formats = [values.pop(TIME_FORMAT, None), values.pop(NUMBER_FORMAT, None)]
        if any(formats):
            about = "how dates, times and numbers are written"
            found.append(Stored(TIMES_ITEM, "Your formats", about))
        if isinstance(values.pop(NOTIFY, None), dict):
            found.append(
                Stored(NOTIFY_ITEM, "Your notifications", "which events you are told of, and how")
            )
        if values:
            found.append(Stored(PREFERENCES, "Choices on pages", _count(len(values), "choice")))
        if layouts:
            found.append(Stored(LAYOUTS, "Panels and widgets", _count(layouts, "page")))
        if sidebar:
            found.append(
                Stored(SIDEBAR, "Your sidebar", "the order of the entries, and those hidden")
            )
        if tables:
            found.append(Stored(TABLES, "Table columns", _count(tables, "table")))
        return found

    async def forget(self, owner: str, items: tuple[str, ...] = ITEMS) -> None:
        """Delete these kinds of things kept about the user. A choice not to keep what sign-in
        tells is itself kept, or the next sign-in would keep it again."""
        if any(i not in ITEMS for i in items):
            raise ValueError("unknown item")
        async with self._db.session() as s, s.begin():
            rec = await s.get(ProfileRecord, owner)
            if rec is not None:
                if PROFILE in items:
                    rec.display_name, rec.email = "", ""
                if LEARNED in items:
                    rec.learned = {}
                if AVATAR in items and rec.avatar_type:
                    rec.avatar, rec.avatar_type = None, ""
                    rec.updated_at = datetime.now(UTC)
                if not (rec.display_name or rec.email or rec.learned or rec.avatar_type):
                    if rec.keep_learned:
                        await s.delete(rec)
            prefs = await s.get(PreferenceRecord, owner)
            if prefs is not None and {LOOK_ITEM, TIMES_ITEM, NOTIFY_ITEM, PREFERENCES} & set(items):
                values = dict(prefs.values)
                if LOOK_ITEM in items:
                    values.pop(LOOK, None)
                if TIMES_ITEM in items:
                    values.pop(TIME_FORMAT, None)
                    values.pop(NUMBER_FORMAT, None)
                if NOTIFY_ITEM in items:
                    values.pop(NOTIFY, None)
                if PREFERENCES in items:
                    values = {k: v for k, v in values.items() if k in _OWN_KEYS}
                if values:
                    prefs.values = values
                else:
                    await s.delete(prefs)
            if LAYOUTS in items:
                await s.execute(delete(LayoutRecord).where(LayoutRecord.owner == owner))
            if SIDEBAR in items:
                await s.execute(delete(SidebarRecord).where(SidebarRecord.owner == owner))
            if TABLES in items:
                await s.execute(delete(TableColumnsRecord).where(TableColumnsRecord.owner == owner))
        await self._audit.record(
            "account.forget", "everything" if items == ITEMS else ", ".join(items)
        )


def _count(n: int, thing: str) -> str:
    return f"{n} {thing}" + ("" if n == 1 else "s")
