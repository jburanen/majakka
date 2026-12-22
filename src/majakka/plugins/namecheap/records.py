"""The DNS records of a domain, and how they are changed safely.

``domains.dns.setHosts`` replaces ALL records of a domain: those that are not in the call are
deleted. So every change reads all records again, changes that list, writes all of it, and reads it
once more to check. It refuses to write if anything is not as expected: see change().
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from .api import ApiError, Host, HostList

TYPES = {
    "A": "A",
    "AAAA": "AAAA",
    "ALIAS": "ALIAS",
    "CAA": "CAA",
    "CNAME": "CNAME",
    "MX": "MX",
    "MXE": "MXE",
    "NS": "NS",
    "TXT": "TXT",
    "URL": "Redirect (302)",
    "URL301": "Redirect (301)",
    "FRAME": "Masked redirect",
}
REDIRECTS = ("URL", "URL301", "FRAME")
TO_NAMES = ("ALIAS", "CNAME", "MX", "NS")  # their value is a host name
EMAIL_TYPES = {
    "MX": "Custom MX records",
    "MXE": "A mail server by its address (MXE)",
    "FWD": "Namecheap email forwarding",
    "OX": "Namecheap Private Email",
    "NONE": "None",
}
CAA_TAGS = {"issue": "issue", "issuewild": "issuewild", "iodef": "iodef"}
MIN_TTL, MAX_TTL, TTL = 60, 60000, 1800
MAX_VALUE = 4000
MX_PREF = 10  # what getHosts shows for records that are not MX
_NAME = re.compile(r"^(@|\*|(\*\.)?[a-z0-9_]([a-z0-9_-]{0,62})(\.[a-z0-9_]([a-z0-9_-]{0,62}))*)$")
_TARGET = re.compile(r"^([a-z0-9_]([a-z0-9_-]{0,62})\.)*[a-z0-9_]([a-z0-9_-]{0,62})\.?$")


class Unsafe(Exception):
    """Writing would risk losing records, or the result was not what was written."""


# ------------------------------------------------------------------ what users enter
def record_name(text: str, domain: str) -> str:
    """As Namecheap names records: relative to the domain, and @ for the domain itself.
    Raises ValueError."""
    name = text.strip().lower().removesuffix(".")
    if name in ("", "@", domain):
        return "@"
    name = name.removesuffix(f".{domain}")
    if len(name) > 253 or not _NAME.match(name):
        raise ValueError(f"Name: not a name that a record can have: {text[:80]}")
    return name


def _target(text: str, what: str) -> str:
    value = text.strip().lower()
    if len(value) > 253 or not _TARGET.match(value) or not value.strip("."):
        raise ValueError(f"{what}: enter a host name, such as mail.example.com.")
    return value


def record_value(
    type_: str,
    text: str,
    *,
    caa_flag: int | None = None,
    caa_tag: str = "",
) -> str:
    """The Address of a record of this type, checked. Raises ValueError with a message."""
    value = text.strip()
    if type_ not in TYPES:
        raise ValueError(f"Not a type that Namecheap knows: {type_[:20]}")
    if not value:
        raise ValueError("Value: enter one.")
    if len(value) > MAX_VALUE or not value.isprintable():
        raise ValueError("Value: too long, or has characters that are not allowed.")
    if type_ in ("A", "MXE", "AAAA"):
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            address = None
        if address is None or (address.version == 6) != (type_ == "AAAA"):
            kind = "IPv6" if type_ == "AAAA" else "IPv4"
            raise ValueError(f"Value: enter an {kind} address.")
        return str(address)
    if type_ in TO_NAMES:
        return _target(value, "Value")
    if type_ in REDIRECTS:
        if not re.match(r"^https?://[^\s/]+", value, re.IGNORECASE):
            raise ValueError("Value: enter the address to go to, starting with https://.")
        return value
    if type_ == "CAA":
        if caa_tag not in CAA_TAGS:
            raise ValueError("Tag: choose issue, issuewild or iodef.")
        flag = 0 if caa_flag is None else caa_flag
        if not 0 <= flag <= 255:
            raise ValueError("Flag: a number from 0 to 255. Use 0.")
        inner = value.removeprefix('"').removesuffix('"')
        if '"' in inner or not inner:
            raise ValueError('Value: such as letsencrypt.org, without quotes (").')
        return f'{flag} {caa_tag} "{inner}"'
    return value  # TXT


def check_ttl(value: int | None) -> int:
    if value is None:
        return TTL
    if not MIN_TTL <= value <= MAX_TTL:
        raise ValueError(f"TTL: from {MIN_TTL} to {MAX_TTL} seconds.")
    return value


def check_mxpref(value: int | None) -> int:
    if value is None:
        raise ValueError("Priority: enter one, such as 10. Lower comes first.")
    if not 0 <= value <= 65535:
        raise ValueError("Priority: from 0 to 65535.")
    return value


def new_record(
    domain: str,
    *,
    name: str,
    type_: str,
    value: str,
    ttl: int | None = None,
    mxpref: int | None = None,
    caa_flag: int | None = None,
    caa_tag: str = "",
) -> Host:
    """Raises ValueError with a message for the user."""
    type_ = type_.strip().upper()
    address = record_value(type_, value, caa_flag=caa_flag, caa_tag=caa_tag)
    return Host(
        name=record_name(name, domain),
        type=type_,
        address=address,
        ttl=check_ttl(ttl),
        mxpref=check_mxpref(mxpref) if type_ == "MX" else MX_PREF,
    )


def caa_parts(address: str) -> tuple[int, str, str] | None:
    """Flag, tag and value of a CAA record, or None if it is in another form."""
    found = re.fullmatch(r'\s*(\d{1,3})\s+([a-z0-9]+)\s+"?([^"]*)"?\s*', address)
    return (int(found[1]), found[2], found[3]) if found else None


# ------------------------------------------------------------------ comparing
def key(h: Host) -> str:
    """Says which record it is, for the browser and for jobs: what setHosts writes."""
    return json.dumps([h.name.lower(), h.type, h.address, h.mxpref, h.ttl], ensure_ascii=False)


def _norm(h: Host) -> tuple[str, str, str, int, int]:
    """For comparing what was written with what is read back: Namecheap may write names and host
    names in other capitals, or with or without the dot at the end."""
    address = h.address.strip()
    if h.type in TO_NAMES:
        address = address.lower().removesuffix(".")
    return (h.name.lower(), h.type, address, h.mxpref if h.type == "MX" else 0, h.ttl)


def fingerprint(found: HostList) -> str:
    """Of all records and the mail setting, to see if anything changed since it was read."""
    text = json.dumps([sorted(key(h) for h in found.hosts), found.email_type or "", found.our_dns])
    return hashlib.sha256(text.encode()).hexdigest()[:20]


def as_text(hosts: Sequence[Host], email_type: str | None = None) -> str:
    """Like a zone file, for the output of a job: to see, or undo, what changed."""
    lines = [f"; EmailType {email_type}"] if email_type else []
    for h in hosts:
        pref = f" {h.mxpref}" if h.type == "MX" else ""
        lines.append(f"{h.name}\t{h.ttl}\t{h.type}{pref}\t{h.address}")
    return "\n".join(lines) or "; no records"


# ------------------------------------------------------------------ the mail setting
def email_type(
    found: HostList,
    after: Sequence[Host],
    chosen: str | None,
    *,
    switch_mail: bool = False,
) -> str | None:
    """EmailType for setHosts. getHosts is documented without it, and a wrong one could stop
    email forwarding or Private Email, so it is only guessed where it is clear. Raises
    ValueError if it is not known, or would change without the user saying so."""
    before_mx = any(h.type == "MX" for h in found.hosts)
    after_mx = any(h.type == "MX" for h in after)
    if after_mx and not before_mx and found.email_type != "MX" and not switch_mail:
        raise ValueError(
            "This is the first MX record of the domain. Mail would then go to the MX records, in "
            "place of Namecheap email forwarding or Private Email. Tick the box to agree."
        )
    if after_mx and not before_mx:
        return "MX"
    if found.email_type:
        return None if found.email_type == "NONE" else found.email_type
    if before_mx or after_mx:
        return "MX"
    if any(h.type == "MXE" for h in (*found.hosts, *after)):
        return "MXE"
    if chosen in EMAIL_TYPES:
        return None if chosen == "NONE" else chosen
    raise ValueError(
        "Majakka cannot tell how this domain receives mail. Choose it in the panel Mail first, "
        "as Namecheap shows it under Mail Settings."
    )


# ------------------------------------------------------------------ changing
@dataclass(frozen=True, slots=True)
class Edit:
    kind: Literal["add", "edit", "remove"]
    old: tuple[str, ...] = ()  # keys of the records to change or remove
    new: Host | None = None  # to add, or in place of the one in ``old``


def apply(hosts: Sequence[Host], edit: Edit) -> list[Host]:
    """The new list, with every record that is not changed as it was. Raises ValueError."""
    keys = [key(h) for h in hosts]
    for k in edit.old:
        if keys.count(k) != 1:
            raise ValueError("A record that you chose is no longer there. Reload the page.")
    if edit.kind != "remove":
        assert edit.new is not None
        others = [h for h in hosts if key(h) not in edit.old]
        if any(_norm(h)[:3] == _norm(edit.new)[:3] for h in others):
            raise ValueError("There is a record with this name, type and value already.")
    if edit.kind == "add":
        assert edit.new is not None
        return [*hosts, edit.new]
    if edit.kind == "remove":
        return [h for h in hosts if key(h) not in edit.old]
    assert edit.new is not None and len(edit.old) == 1
    return [edit.new if key(h) == edit.old[0] else h for h in hosts]


def _check_kept(before: Sequence[Host], after: Sequence[Host], edit: Edit) -> None:
    """Every record that the edit does not touch is still there, the same, in the same order."""
    kept_before = [key(h) for h in before if key(h) not in edit.old]
    new = key(edit.new) if edit.new else None
    kept_after = [k for k in map(key, after) if k != new]
    added = 1 if edit.kind == "add" else 0
    removed = len(edit.old) if edit.kind == "remove" else 0
    if kept_before != kept_after or len(after) != len(before) + added - removed:
        raise Unsafe("The new list of records is not what was expected, so nothing was written.")


class Api(Protocol):
    async def hosts(self, domain: str) -> HostList: ...

    async def set_hosts(self, domain: str, hosts: list[Host], email_type: str | None) -> None: ...


@dataclass(slots=True)
class Changed:
    before: HostList
    after: HostList  # as read back
    written: list[Host] = field(default_factory=list)
    email_type: str | None = None

    def output(self) -> str:
        return (
            f"Before:\n{as_text(self.before.hosts, self.before.email_type)}\n\n"
            f"After:\n{as_text(self.after.hosts, self.email_type)}"
        )


async def change(
    api: Api,
    domain: str,
    edit: Edit,
    *,
    expected: str = "",
    chosen_mail: str | None = None,
    switch_mail: bool = False,
) -> Changed:
    """Read all records, change them, write ALL of them, and read them again to check.

    ``expected``: the fingerprint of the records that the user saw, or empty to not check that.
    Raises ValueError for what the user can fix, Unsafe if writing would risk losing records or
    the result is not as written, and ApiError.
    """
    before = await api.hosts(domain)  # now, and not what was read for the page
    if not before.our_dns:
        raise ValueError(
            f"{domain} does not use Namecheap's DNS servers, so its records cannot be changed here."
        )
    if unknown := sorted({h.type for h in before.hosts} - TYPES.keys()):
        raise Unsafe(
            f"{domain} has records of a type that Majakka does not know ({', '.join(unknown)}), "
            "so it writes nothing."
        )
    if expected and fingerprint(before) != expected:
        raise ValueError("The records changed since the page was loaded. Reload it, and try again.")
    after = apply(before.hosts, edit)
    _check_kept(before.hosts, after, edit)
    mail = email_type(before, after, chosen_mail, switch_mail=switch_mail)
    # Only what setHosts takes: the attributes that are only read stay out.
    written = [h.model_copy(update={"host_id": "", "extra": {}}) for h in after]
    await api.set_hosts(domain, written, mail)
    try:
        read = await api.hosts(domain)
    except (ApiError, ConnectionError) as exc:
        raise Unsafe(
            f"The records were written, but reading them again to check did not work: {exc}"
        ) from exc
    result = Changed(before=before, after=read, written=written, email_type=mail)
    wanted = sorted(map(_norm, written))
    got = sorted(map(_norm, read.hosts))
    if wanted != got:
        missing = [as_text([h]) for h in written if _norm(h) not in got]
        extra = [as_text([h]) for h in read.hosts if _norm(h) not in wanted]
        raise Unsafe(
            "The records were written, but what Namecheap has now is not the same. "
            f"Missing: {'; '.join(missing) or 'none'}. Not expected: {'; '.join(extra) or 'none'}."
            f"\n\n{result.output()}"
        )
    return result
