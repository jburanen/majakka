"""Whether entries are there: for workflows, which read a zone, look for an entry, or compare a
zone with a list. Entries are lines such as "www A 192.0.2.10", in lower case and without a dot at
the end, so that those of two servers can be compared. The plugin Namecheap DNS writes them the
same way."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

from .server import Zone, entry_name, entry_value, identity

Row = tuple[str, str, str]  # name, type and value
SAME, PRESENT, MISSING = "same", "present", "missing"  # outputs, for the conditions of a workflow


def _row(zone: str, name: str, type_: str, value: str) -> Row:
    _, name, type_, value = identity(zone, name, type_, value)
    if type_ in ("A", "AAAA"):
        try:
            value = str(ipaddress.ip_address(value))
        except ValueError:
            pass  # as the server says it
    return name, type_, value


def rows(zone: Zone) -> set[Row]:
    """Without SOA, which has a number that changes with every other entry."""
    return {_row(zone.name, e.name, e.type, e.value) for e in zone.entries if e.type != "SOA"}


def text(found: Iterable[Row]) -> str:
    return "\n".join(" ".join(r) for r in sorted(found))


def entered(zone: str, name: str, type_: str, value: str) -> Row:
    """Raises ValueError with a message for the user."""
    value = value.strip()
    if type_ == "TXT" and len(value) > 1 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return _row(zone, entry_name(name, zone), type_, entry_value(type_, value, zone)[0])


def listed(zone: str, lines: str) -> set[Row]:
    """A list that a user entered. Raises ValueError with a message for them."""
    found = set()
    for number, line in enumerate(lines.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith(("#", ";")):
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            raise ValueError(f"Line {number}: enter a name, a type and a value: www A 192.0.2.10.")
        try:
            found.add(entered(zone, parts[0], parts[1].upper(), parts[2]))
        except ValueError as exc:
            raise ValueError(f"Line {number}: {exc}") from exc
    if not found:
        raise ValueError("Enter at least one entry.")
    return found


def matching(found: set[Row], zone: str, name: str, type_: str, value: str) -> list[Row]:
    """Those with this name and type, and this value if there is one."""
    if value.strip():
        return sorted(found & {entered(zone, name, type_, value)})
    wanted = entry_name(name, zone).casefold()
    return sorted(r for r in found if r[:2] == (wanted, type_))


def differences(found: set[Row], wanted: set[Row], exact: bool) -> list[str]:
    """``exact``: also those that are not in the list, but not what every zone has."""
    lines = []
    for r in sorted(wanted - found):
        others = [x[2] for x in sorted(found) if x[:2] == r[:2]]
        note = f" (there is {', '.join(others)})" if others else ""
        lines.append(f"Missing: {' '.join(r)}{note}")
    if exact:
        lines += [
            f"Not in the list: {' '.join(r)}"
            for r in sorted(found - wanted)
            if r[:2] != ("@", "NS")
        ]
    return lines
