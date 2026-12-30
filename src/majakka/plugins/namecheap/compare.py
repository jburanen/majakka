"""Whether records are there: for workflows, which read a domain, look for a record, or compare a
domain with a list. Records are lines such as "www A 192.0.2.10", in lower case and without a dot at
the end. The plugin Windows DNS writes them the same way, so that both can be compared."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from .api import Host
from .records import CAA_TAGS, MX_PREF, TO_NAMES, TYPES, record_name, record_value

Row = tuple[str, str, str]  # name, type and value
SAME, PRESENT, MISSING = "same", "present", "missing"  # outputs, for the conditions of a workflow
_CAA = re.compile(r"(\d{1,3})\s+([a-z]+)\s+(.+)")


def _row(h: Host) -> Row:
    value = h.address.strip()
    if h.type in TO_NAMES:
        value = value.lower().removesuffix(".")
    if h.type == "MX":
        value = f"{h.mxpref} {value}"
    if h.type == "CAA":
        value = " ".join(value.split())
    return h.name.lower(), h.type, value


def rows(hosts: Sequence[Host]) -> set[Row]:
    return set(map(_row, hosts))


def text(found: Iterable[Row]) -> str:
    return "\n".join(" ".join(r) for r in sorted(found))


def entered(domain: str, name: str, type_: str, value: str) -> Row:
    """``value``: as in a line, so with the priority of an MX record, and the flag and tag of CAA.
    Raises ValueError with a message for the user."""
    value, pref, flag, tag = value.strip(), MX_PREF, None, ""
    if type_ == "MX":
        first, _, rest = value.partition(" ")
        if not (first.isascii() and first.isdecimal() and len(first) < 6 and rest.strip()):
            raise ValueError("Value: enter a priority and a server, such as 10 mail.example.com.")
        pref, value = int(first), rest
    elif type_ == "CAA":
        if not (parts := _CAA.fullmatch(value)) or parts[2] not in CAA_TAGS:
            raise ValueError("Value: enter a flag, a tag and a value: 0 issue letsencrypt.org.")
        flag, tag, value = int(parts[1]), parts[2], parts[3]
    elif type_ == "TXT" and len(value) > 1 and value[0] == value[-1] == '"':
        value = value[1:-1]
    address = record_value(type_, value, caa_flag=flag, caa_tag=tag)
    name = record_name(name, domain)
    return _row(Host(name=name, type=type_, address=address, mxpref=pref))


def listed(domain: str, lines: str) -> set[Row]:
    """A list that a user entered. Raises ValueError with a message for them."""
    found = set()
    for number, line in enumerate(lines.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith(("#", ";")):
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            raise ValueError(f"Line {number}: enter a name, a type and a value: www A 192.0.2.10.")
        if parts[1].upper() not in TYPES:
            raise ValueError(f"Line {number}: {parts[1][:20]} is not a type that Namecheap knows.")
        try:
            found.add(entered(domain, parts[0], parts[1].upper(), parts[2]))
        except ValueError as exc:
            raise ValueError(f"Line {number}: {exc}") from exc
    if not found:
        raise ValueError("Enter at least one record.")
    return found


def matching(found: set[Row], domain: str, name: str, type_: str, value: str) -> list[Row]:
    """Those with this name and type, and this value if there is one."""
    if value.strip():
        return sorted(found & {entered(domain, name, type_, value)})
    wanted = record_name(name, domain)
    return sorted(r for r in found if r[:2] == (wanted, type_))


def differences(found: set[Row], wanted: set[Row], exact: bool) -> list[str]:
    """``exact``: also those that are not in the list."""
    lines = []
    for r in sorted(wanted - found):
        others = [x[2] for x in sorted(found) if x[:2] == r[:2]]
        note = f" (there is {', '.join(others)})" if others else ""
        lines.append(f"Missing: {' '.join(r)}{note}")
    if exact:
        lines += [f"Not in the list: {' '.join(r)}" for r in sorted(found - wanted)]
    return lines
